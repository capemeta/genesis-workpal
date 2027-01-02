"""M4 enterprise write-safety, single-use confirmation token, execution mask, human handoff, row resolution & Excel export tests."""

from __future__ import annotations

import copy
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import openpyxl
import pytest

from automation_interpreter_fixture import run_interpreter
from jiuwenswarm.genesis_auth import dev_server
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    apply_automation_revision,
    compile_teaching_note,
)
from jiuwenswarm.genesis_workbench.automation_runner import UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.automation_safety import ConfirmationTokenStore, TrialEvidenceStore
from jiuwenswarm.genesis_workbench.skills_recorder import RecordedControlHint, Teaching, TeachingStep


def _make_batch_doc(ns: str = "b" * 64, *, with_human_pause: bool = False) -> dict[str, Any]:
    teaching = Teaching(
        version=3,
        page_path="/staging/proofApply",
        controls={
            "c_1_1": RecordedControlHint(
                tag="button",
                role="button",
                accessibleName="提交",
                testId="btn-submit",
                textExact="提交",
            ),
        },
        steps=[TeachingStep(kind="click", frame=1, frame_origin="main", control=1, control_ref="c_1_1")],
        gaps=[],
    )
    _, doc = compile_teaching_note(
        name="M4安全批处理",
        teaching=teaching,
        source_draft_id="wbd_" + "9" * 64,
        namespace=ns,
        app_id="app_cert",
    )
    doc = apply_automation_revision(
        doc,
        AutomationRevisionRequest(
            app_id="app_cert",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version="0" * 64,
            action="upgrade_batch",
            payload={
                "filter_header": "状态",
                "filter_comparator": "eq",
                "filter_value": "待提交",
                "key_header": "申请编号",
                "pagination_mode": "next_button",
                "handle_confirm_dialog": False,
            },
        ),
        ns,
    )
    doc["revision"]["definition"]["steps"][0]["post_assert"] = {
        "op": "cell_compare", "column_ref": "col_filter", "comparator": "neq",
        "value": {"source": "constant", "value": "待提交"},
    }
    from jiuwenswarm.genesis_workbench.automation_flow import _seal_automation_revision
    ref = doc["revision"]["flow_ref"]
    doc = _seal_automation_revision(doc, namespace=ns, task_id=ref["task_id"], next_revision=ref["revision"])
    if with_human_pause:
        doc = apply_automation_revision(
            doc,
            AutomationRevisionRequest(
                app_id="app_cert",
                agent_id="default-general",
                mode="guided_auto",
                expected_edit_version="0" * 64,
                action="insert_human_pause",
                payload={"instruction": "请先完成 UKey 签章验证"},
            ),
            ns,
        )
    return doc


class MaskAwareDriver:
    def __init__(
        self,
        records: list[dict[str, Any]],
        *,
        abort_on_scan_n: int | None = None,
        human_on_scan_n: int | None = None,
        crash_on_submit_n: int | None = None,
    ) -> None:
        self.records = records
        self.abort_on_scan_n = abort_on_scan_n
        self.human_on_scan_n = human_on_scan_n
        self.crash_on_submit_n = crash_on_submit_n
        self.scan_calls = 0
        self.submitted: list[str] = []
        self.mask_events: list[str] = []

    def set_mask(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.mask_events.append(str(payload.get("mode") or "off"))
        return {"ok": True, "maskControl": "none"}

    def scan_table(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("highlightPlan"):
            return {"ok": True, "rows": [], "duplicateKeysDetected": False, "nextButtonState": "disabled"}
        self.scan_calls += 1
        if self.abort_on_scan_n is not None and self.scan_calls == self.abort_on_scan_n:
            return {"ok": False, "status": "mask_interrupted", "maskControl": "abort_requested"}
        if self.human_on_scan_n is not None and self.scan_calls == self.human_on_scan_n:
            return {"ok": False, "status": "mask_interrupted", "maskControl": "human_requested"}
        rows = []
        for i, rec in enumerate(self.records):
            cells = {}
            for col_ref, col_spec in (payload.get("columns") or {}).items():
                if col_spec.get("header") == "申请编号":
                    cells[col_ref] = rec["id"]
                elif col_spec.get("header") == "状态":
                    cells[col_ref] = rec["status"]
            rows.append({"domIndex": i, "rawKey": rec["id"], "cells": cells, "cellMissing": [],
                         "tableInstance": "cert", "recordVersion": rec["status"]})
        return {
            "ok": True,
            "pageUrl": "https://cert.local/list", "tableInstance": "cert",
            "rowCount": len(rows),
            "rows": rows,
            "duplicateKeysDetected": False,
            "nextButtonState": "disabled",
        }

    def exec_step(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("op") == "browser.click" and "withinRow" in payload:
            idx = payload["withinRow"]["domIndex"]
            rec = self.records[idx]
            if self.crash_on_submit_n is not None and len(self.submitted) >= self.crash_on_submit_n:
                raise RuntimeError("network drop during submit")
            rec["status"] = "待审核"
            self.submitted.append(rec["id"])
            return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}
        return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}


def test_execution_mask_lifecycle_abort_and_human_pause_resume(tmp_path: Path):
    ns = "b" * 64
    run_store = RunStateStore(tmp_path / "runs")

    # 1. Mask abort immediately halts and ALWAYS turns mask off
    doc = _make_batch_doc(ns, with_human_pause=False)
    drv_abort = MaskAwareDriver(
        [{"id": "A-1", "status": "待提交"}, {"id": "A-2", "status": "待提交"}],
        abort_on_scan_n=3,
    )
    res_abort = run_interpreter(UnifiedAutomationRunner(driver=drv_abort, run_store=run_store, sleep_fn=lambda _: None),
        document=doc, namespace=ns, tab_id="tab_1", execution_mode="execute",
    )
    assert res_abort["status"] == "aborted"
    assert res_abort["stop_reason"] == "MASK_ABORTED"
    assert drv_abort.mask_events[0] == "active"
    assert drv_abort.mask_events[-1] == "off"

    # 2. human.pause step pauses with paused_human mask, then the matching checkpoint completes all rows and turns mask off
    doc_hp = _make_batch_doc(ns, with_human_pause=True)
    drv_hp = MaskAwareDriver([{"id": "H-1", "status": "待提交"}, {"id": "H-2", "status": "待提交"}])
    runner_hp = UnifiedAutomationRunner(driver=drv_hp, run_store=run_store, sleep_fn=lambda _: None)

    paused = run_interpreter(runner_hp, document=doc_hp, namespace=ns, tab_id="tab_1", execution_mode="execute")
    assert paused["status"] == "waiting_human"
    assert "UKey" in (paused["human_instruction"] or "")
    assert drv_hp.mask_events[-1] == "paused_human"
    assert drv_hp.submitted == []

    resumed = run_interpreter(runner_hp,
        document=doc_hp,
        namespace=ns,
        tab_id="tab_1",
        execution_mode="execute",
        resume_run_id=paused["run_id"],
        checkpoint_id=paused["checkpoint_id"],
    )
    assert resumed["status"] == "completed"
    assert drv_hp.submitted == ["H-1", "H-2"]
    assert drv_hp.mask_events[-1] == "off"


async def test_m4_http_preflight_single_use_token_resolve_row_and_xlsx_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)

    owner_state = {"owner": "operator-a", "design": True}
    fake_execution = SimpleNamespace(
        owner=lambda: owner_state["owner"],
        draft_binding=lambda app_id, agent_id, mode, allow_cached_catalog=False: {
            "owner": owner_state["owner"],
            "app_id": app_id,
            "agent_id": agent_id,
            "mode": mode,
            "policy_digest": "a" * 64,
        },
        task_access=lambda _owner: {"design": owner_state["design"], "favorite": True},
        flow_entries={},
        agent_for=lambda _agent_id: SimpleNamespace(skills=[], tool_allowlist=[]),
        skills_dir=tmp_path / "skills",
    )
    fake_bridge = SimpleNamespace(execution=fake_execution, _resolve_skills_dir=lambda: tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)

    run_store = RunStateStore(tmp_path / "runs")
    shared_records = [
        {"id": "360724199002034112", "status": "待提交"},
        {"id": "13631360815", "status": "待提交"},
        {"id": "APPLY-0003", "status": "已回执"},
    ]
    driver_box: dict[str, Any] = {"driver": MaskAwareDriver(copy.deepcopy(shared_records))}
    monkeypatch.setattr(
        runtime_bridge,
        "UnifiedAutomationRunner",
        lambda: UnifiedAutomationRunner(
            driver=driver_box["driver"],
            run_store=run_store,
            sleep_fn=lambda _: None,
        ),
    )

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)

    ctx = {"app_id": "app_cert", "agent_id": "default-general", "mode": "guided_auto"}
    headers = {"Origin": "http://127.0.0.1:5173", "Host": "127.0.0.1:5173"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:5173",
    ) as client:
        scope_hash = (await client.get("/api/v1/genesis/workbench/task-drafts", params=ctx)).json()["scope"]
        note = (
            await client.post(
                "/api/v1/genesis/workbench/task-drafts/teaching",
                headers=headers,
                json={
                    **ctx,
                    "scope": scope_hash,
                    "name": "M4端到端安全测试",
                    "read_only": False,
                    "version": 3,
                    "controls": {"c_1_1": {"tag": "button", "role": "button", "accessibleName": "提交", "testId": "btn-submit"}},
                    "steps": [{"kind": "click", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"}],
                    "gaps": [],
                },
            )
        ).json()
        draft = (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/teaching/{note['draft_id']}/compile",
                headers=headers,
                json={**ctx, "compile_mode": "direct"},
            )
        ).json()
        batch_draft = (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/automation/{draft['draft_id']}/revise",
                headers=headers,
                json={
                    **ctx,
                    "expected_edit_version": draft["edit_version"],
                    "action": "upgrade_batch",
                    "payload": {
                        "filter_header": "状态",
                        "filter_comparator": "eq",
                        "filter_value": "待提交",
                        "key_header": "申请编号",
                        "pagination_mode": "current_page",
                        "handle_confirm_dialog": False,
                    },
                },
            )
        ).json()
        draft_id = batch_draft["draft_id"]
        from jiuwenswarm.genesis_workbench.automation_runner import WriteContract
        from jiuwenswarm.genesis_workbench.task_drafts import DraftStore

        store = DraftStore(tmp_path, fake_execution.draft_binding(**ctx))
        _, ref, _ = store.load_automation_document(draft_id)

        def verify(request):
            phase = request["phase"]
            status = {"before": "ready", "after": "confirmed", "prior": "confirmed", "resolve": "rejected"}[phase]
            return {**request, "status": status, "proof": "receipt", "version": "v1"}

        fake_execution.automation_write_contracts = {
            ("operator-a", "app_cert", "https://cert.local", ref["definition_digest"]): WriteContract("submit", verify)
        }

        # 1. Preflight WITHOUT prior dry_run/sample_trial MUST be blocked with 403 WORKBENCH_TRIAL_EVIDENCE_REQUIRED
        pre_denied = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/preflight",
            headers=headers,
            json={**ctx, "tab_id": "tab_cert", "expected_origin": "https://cert.local"},
        )
        assert pre_denied.status_code == 403
        assert pre_denied.json()["error"]["code"] == "WORKBENCH_TRIAL_EVIDENCE_REQUIRED"

        # 2. Run dry_run -> records trial evidence
        dry = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run",
            headers=headers,
            json={**ctx, "tab_id": "tab_cert", "expected_origin": "https://cert.local", "execution_mode": "dry_run"},
        )
        assert dry.status_code == 200 and dry.json()["counters"]["matched"] == 2
        dry_run_id = dry.json()["run_id"]

        # 2b. Attempting to bypass confirmation_token by passing dry_run_id as resume_run_id MUST fail with 403
        bypass_attempt = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run",
            headers=headers,
            json={
                **ctx,
                "tab_id": "tab_cert",
                "expected_origin": "https://cert.local",
                "execution_mode": "execute",
                "resume_run_id": dry_run_id,
            },
        )
        assert bypass_attempt.status_code == 403
        assert bypass_attempt.json()["error"]["code"] == "WORKBENCH_WRITE_CONFIRMATION_REQUIRED"

        # 3. Preflight now succeeds and issues a single-use confirmation_token
        pre_ok = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/preflight",
            headers=headers,
            json={**ctx, "tab_id": "tab_cert", "expected_origin": "https://cert.local"},
        )
        assert pre_ok.status_code == 200, pre_ok.text
        token = pre_ok.json()["confirmation_token"]
        assert token.startswith("wbc_")
        assert pre_ok.json()["trial_evidence"]["dry_run_count"] == 1

        # 4. Context mismatch (different origin) with same token -> 403
        wrong_origin = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run",
            headers=headers,
            json={
                **ctx,
                "tab_id": "tab_cert",
                "expected_origin": "https://other.local",
                "execution_mode": "execute",
                "confirm_write_batch": True, "confirmation_token": token,
                "request_id": "req_wrong_origin_01",
            },
        )
        assert wrong_origin.status_code == 403

        # 5. Execute with valid token (crash on 2nd row to produce 1 succeeded + 1 unknown_outcome)
        driver_box["driver"] = MaskAwareDriver(copy.deepcopy(shared_records), crash_on_submit_n=1)
        exec_res = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run",
            headers=headers,
            json={
                **ctx,
                "tab_id": "tab_cert",
                "expected_origin": "https://cert.local",
                "execution_mode": "execute",
                "confirm_write_batch": True, "confirmation_token": token,
                "request_id": "req_exec_once_001",
            },
        )
        assert exec_res.status_code == 200, exec_res.text
        run_data = exec_res.json()
        run_id = run_data["run_id"]
        assert run_data["status"] == "paused"
        assert run_data["counters"]["succeeded"] == 1
        assert run_data["counters"]["unknown_outcome"] == 1

        # 6. Idempotent retry with SAME request_id returns cached snapshot (replayed=True, 0 re-execution)
        replay_same = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run",
            headers=headers,
            json={
                **ctx,
                "tab_id": "tab_cert",
                "expected_origin": "https://cert.local",
                "execution_mode": "execute",
                "confirm_write_batch": True, "confirmation_token": token,
                "request_id": "req_exec_once_001",
            },
        )
        assert replay_same.status_code == 200
        assert replay_same.json()["replayed"] is True
        assert replay_same.json()["run_id"] == run_id

        # 7. Replaying token with DIFFERENT request_id MUST return 409 WORKBENCH_CONFIRMATION_CONSUMED
        replay_diff = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run",
            headers=headers,
            json={
                **ctx,
                "tab_id": "tab_cert",
                "expected_origin": "https://cert.local",
                "execution_mode": "execute",
                "confirm_write_batch": True, "confirmation_token": token,
                "request_id": "req_exec_diff_002",
            },
        )
        assert replay_diff.status_code == 409
        assert replay_diff.json()["error"]["code"] == "WORKBENCH_CONFIRMATION_CONSUMED"

        # 8. Resolve unknown_outcome row -> cross-owner blocked (403), owner retry_once succeeds
        unknown_row = next(r for r in run_data["ledger_preview"] if r["outcome"] == "unknown_outcome")
        row_key_hash = unknown_row["row_key_hash"]
        row_seq = unknown_row["seq"]

        owner_state["owner"] = "operator-b"
        assert (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/resolve-row",
                headers=headers,
                json={**ctx, "row_key_hash": row_key_hash, "expected_seq": row_seq, "resolution": "retry_once", "evidence_ref": "ref-001"},
            )
        ).status_code == 403
        assert (
            await client.get(
                f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/ledger/export",
                params=ctx,
            )
        ).status_code == 403
        owner_state["owner"] = "operator-a"

        resolved = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/resolve-row",
            headers=headers,
            json={**ctx, "row_key_hash": row_key_hash, "expected_seq": row_seq, "resolution": "retry_once", "evidence_ref": "ref-001"},
        )
        assert resolved.status_code == 200 and resolved.json()["outcome"] == "failed"

        # 9. Resume now retries ONLY the 2nd row (1st row skipped idempotently)
        driver_box["driver"] = MaskAwareDriver(copy.deepcopy(shared_records))
        driver_box["driver"].submitted.clear()
        retry = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/preflight", headers=headers,
            json={**ctx, "tab_id": "tab_cert", "expected_origin": "https://cert.local", "resume_run_id": run_id},
        )
        assert retry.status_code == 200, retry.text
        resumed = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run",
            headers=headers,
            json={
                **ctx,
                "tab_id": "tab_cert",
                "expected_origin": "https://cert.local",
                "execution_mode": "execute",
                "resume_run_id": run_id, "confirm_write_batch": True,
                "confirmation_token": retry.json()["confirmation_token"], "request_id": "req_retry_001",
            },
        )
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "completed"
        assert driver_box["driver"].submitted == ["13631360815"]

        # 10. Export sanitized Excel ledger & verify raw ID/phone numbers are masked
        exp = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/ledger/export",
            params=ctx,
        )
        assert exp.status_code == 200
        assert "spreadsheetml" in exp.headers["content-type"]
        wb = openpyxl.load_workbook(BytesIO(exp.content))
        assert wb.sheetnames == ["运行摘要", "逐行执行账本"]
        all_text = "\n".join(
            str(cell)
            for ws in wb.worksheets
            for row in ws.iter_rows(values_only=True)
            for cell in row
            if cell is not None
        )
        assert "360724199002034112" not in all_text
        assert "13631360815" not in all_text
        assert "360****4112" in all_text
        assert "136****0815" in all_text


def test_dev_server_proxy_allows_m4_preflight_resolve_and_ledger_export():
    wbd = "wbd_" + "c" * 64
    run_id = "run_abc123456789"
    assert dev_server._RUNTIME_ROUTES["POST"].fullmatch(f"task-drafts/automation/{wbd}/preflight")
    assert dev_server._RUNTIME_ROUTES["POST"].fullmatch(f"task-drafts/automation/runs/{run_id}/resolve-row")
    assert dev_server._RUNTIME_ROUTES["GET"].fullmatch(f"task-drafts/automation/runs/{run_id}/ledger/export")


def test_review_regressions_excel_formula_escape_readonly_ledger_and_predispatch_mask(tmp_path: Path):
    from jiuwenswarm.genesis_workbench.automation_runner import RowLedger
    from jiuwenswarm.genesis_workbench.automation_safety import export_ledger_xlsx

    # 1. Excel export escapes leading formula triggers (=, +, -, @)
    xlsx_bytes = export_ledger_xlsx(
        run_id="run_formula_01",
        state={"execution_mode": "execute", "status": "completed", "counters": {"succeeded": 1}},
        ledger_rows=[
            {
                "seq": 1,
                "page_index": 1,
                "display_label": "=HYPERLINK(\"http://evil.local\",\"click\")",
                "row_key_hash": "hmac:" + "a" * 32,
                "filter_result": "true",
                "outcome": "succeeded",
                "post_assert": "passed",
                "error_code": "+CMD",
                "duration_ms": 12,
                "ts": "2026-12-22T00:00:00Z",
            },
        ],
    )
    wb = openpyxl.load_workbook(BytesIO(xlsx_bytes))
    ws_rows = wb["逐行执行账本"]
    assert ws_rows["C2"].value == "'=HYPERLINK(\"http://evil.local\",\"click\")"
    assert ws_rows["H2"].value == "'+CMD"

    # 2. Read-only RowLedger inspection MUST NOT mutate a live dispatching record
    ledger_file = tmp_path / "live_ledger.jsonl"
    writer = RowLedger(ledger_file, recover_dangling=True)
    writer.append({
        "step_id": "loop_1",
        "page_index": 1,
        "row_key_hash": "hmac:" + "f" * 32,
        "display_label": "LIVE-01",
        "phase": "dispatching",
        "outcome": None,
        "mutated": True,
    })
    before_text = ledger_file.read_text(encoding="utf-8")
    readonly_view = RowLedger(ledger_file, recover_dangling=False)
    assert len(readonly_view.entries) == 1
    assert ledger_file.read_text(encoding="utf-8") == before_text

    # 3. Pre-dispatch mask_interrupted (human_requested) during exec_step must NOT mark untouched row unknown_outcome
    ns = "b" * 64
    run_store = RunStateStore(tmp_path / "runs_mask")
    doc = _make_batch_doc(ns, with_human_pause=False)

    class PreDispatchHumanDriver(MaskAwareDriver):
        def exec_step(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            if payload.get("op") == "browser.click" and "withinRow" in payload:
                return {"ok": False, "status": "mask_interrupted", "maskControl": "human_requested"}
            return super().exec_step(_tab_id, payload)

    drv = PreDispatchHumanDriver([{"id": "M-1", "status": "待提交"}])
    res = run_interpreter(UnifiedAutomationRunner(driver=drv, run_store=run_store, sleep_fn=lambda _: None),
        document=doc, namespace=ns, tab_id="tab_1", execution_mode="execute",
    )
    assert res["status"] == "waiting_human"
    assert res["counters"]["unknown_outcome"] == 0
    assert res["counters"]["failed"] == 1
    assert drv.mask_events[-1] == "paused_human"
