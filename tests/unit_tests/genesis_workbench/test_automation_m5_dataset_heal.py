"""M5 cross-source dataset.for_each batch entry, detail extraction, download, and Midscene-style localized self-healing tests."""

from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import openpyxl
import pytest

from jiuwenswarm.genesis_auth import dev_server
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_dataset import (
    AutomationDatasetStore,
    export_extracted_xlsx,
    parse_tabular_bytes,
)
from jiuwenswarm.genesis_workbench.automation_runner import UnifiedAutomationRunner


def _make_xlsx_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_tabular_xlsx_csv_truncation_masking_and_formula_escape(tmp_path: Path):
    xlsx_raw = _make_xlsx_bytes(
        ["申请编号", "申请人", "身份证号"],
        [
            ["APP-001", "张三", "360724199002034112"],
            ["APP-002", "李四", "13631360815"],
            ["APP-003", "王五", "360724198801015566"],
        ],
    )
    headers, rows, truncated = parse_tabular_bytes(filename="batch.xlsx", raw_bytes=xlsx_raw, max_rows=2)
    assert headers == ["申请编号", "申请人", "身份证号"]
    assert len(rows) == 2
    assert truncated is True

    csv_gbk = "编号,姓名\nC-1,测试甲\nC-2,测试乙\n".encode("gb18030")
    h2, r2, t2 = parse_tabular_bytes(filename="batch.csv", raw_bytes=csv_gbk, max_rows=10)
    assert h2 == ["编号", "姓名"] and len(r2) == 2 and t2 is False

    # Store enforces namespace isolation & masks sensitive numbers in preview
    ns_a = "a" * 64
    ns_b = "b" * 64
    store_a = AutomationDatasetStore(tmp_path, ns_a)
    meta = store_a.save_bytes(filename="batch.xlsx", raw_bytes=xlsx_raw)
    assert meta["row_count"] == 3
    assert meta["preview_rows"][0]["身份证号"] == "360****4112"
    assert meta["preview_rows"][1]["身份证号"] == "136****0815"

    store_b = AutomationDatasetStore(tmp_path, ns_b)
    with pytest.raises(Exception) as exc_info:
        store_b.get_meta(meta["dataset_id"])
    assert getattr(exc_info.value, "code", "") in {"WORKBENCH_DATASET_NOT_FOUND", "WORKBENCH_PERMISSION_CHANGED"}

    # Exported extracted Excel escapes formula prefixes
    exported = export_extracted_xlsx(
        run_id="run_ext_01",
        records=[
            {"step_id": "extract_1", "display_label": "=BAD", "fields": {"受理号": "+SUM(A1:A2)"}, "ts": "2026-12-22T00:00:00Z"},
        ],
    )
    wb = openpyxl.load_workbook(BytesIO(exported))
    ws = wb["详情抽取结果"]
    assert ws["C2"].value == "'=BAD"
    assert ws["E2"].value == "'+SUM(A1:A2)"


class FormAndHealDriver:
    """Simulates a form page supporting dataset batch entry, detail extraction, download, and drifted button heal."""

    def __init__(self, *, crash_on_submit_n: int | None = None, drift_submit_locator: bool = False) -> None:
        self.crash_on_submit_n = crash_on_submit_n
        self.drift_submit_locator = drift_submit_locator
        self.current_form: dict[str, str] = {}
        self.submitted_forms: list[dict[str, str]] = []
        self.downloads: int = 0
        self.mask_events: list[str] = []

    def set_mask(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.mask_events.append(str(payload.get("mode") or "off"))
        return {"ok": True, "maskControl": "none"}

    def scan_table(self, _tab_id: str, _payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "rows": [], "duplicateKeysDetected": False, "nextButtonState": "disabled"}

    def observe_candidates(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "ticket": "heal_m5_ticket_01",
            "candidates": [
                {
                    "index": 0,
                    "tag": "button",
                    "role": "button",
                    "maskedText": "提交申请",
                    "stableClasses": ["btn-submit-v2"],
                    "strategies": [{"by": "test_id", "value": "btn-submit-v2"}],
                    "score": 85,
                },
            ],
        }

    def exec_step(self, _tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        op = payload.get("op")
        strats = payload.get("strategies") or []
        dry_run = bool(payload.get("dryRun"))

        if op == "browser.fill":
            if payload.get("preflight"):
                return {"ok": True, "status": "field_ready", "observed": {"dispatch": "not_dispatched"}}
            if dry_run:
                return {"ok": True, "status": "dry_run_matched", "observed": {"matchCount": 1}}
            key = strats[0].get("value", "field") if strats else "field"
            value = str(payload.get("value") or "")
            if payload.get("verifyOnly"):
                if self.current_form.get(key) != value:
                    return {"ok": False, "status": "field_unverified"}
                dispatch = "not_dispatched"
            else:
                self.current_form[key] = value
                dispatch = "dispatched"
            return {"ok": True, "status": "applied", "observed": {"verification": "confirmed", "dispatch": dispatch}}

        if op == "browser.click":
            has_old_locator = any(s.get("value") == "btn-submit-v1" for s in strats)
            has_new_locator = any(s.get("value") == "btn-submit-v2" for s in strats)
            if self.drift_submit_locator and has_old_locator and not has_new_locator:
                return {"ok": False, "status": "not_found", "observed": {"matchCount": 0, "dispatch": "not_dispatched"}}
            if dry_run:
                return {"ok": True, "status": "dry_run_matched", "observed": {"matchCount": 1}}
            if self.crash_on_submit_n is not None and len(self.submitted_forms) >= self.crash_on_submit_n:
                raise RuntimeError("network disconnect during form submit")
            self.submitted_forms.append(dict(self.current_form))
            self.current_form = {}
            return {"ok": True, "status": "applied", "observed": {"matchCount": 1, "fieldsVerified": True}}

        if op == "data.extract_fields":
            rec_no = len(self.submitted_forms)
            extracted = {f["alias"]: f"RECEIPT-{rec_no:03d}" for f in (payload.get("fields") or [])}
            return {"ok": True, "status": "applied", "observed": {"extracted": extracted, "missing": []}}

        if op == "browser.download":
            if not dry_run:
                self.downloads += 1
            return {"ok": True, "status": "applied", "observed": {"matchCount": 1, "downloadTriggered": True}}

        return {"ok": True, "status": "applied", "observed": {"matchCount": 1}}


async def test_m5_http_dataset_batch_extract_download_and_localized_heal_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)

    owner_state = {"owner": "operator-m5", "design": True}
    fake_execution = SimpleNamespace(
        owner=lambda: owner_state["owner"],
        draft_binding=lambda app_id, agent_id, mode, allow_cached_catalog=False: {
            "owner": owner_state["owner"],
            "app_id": app_id,
            "agent_id": agent_id,
            "mode": mode,
            "policy_digest": "e" * 64,
        },
        task_access=lambda _owner: {"design": owner_state["design"], "favorite": True},
        flow_entries={},
        agent_for=lambda _agent_id: SimpleNamespace(skills=[], tool_allowlist=[]),
        skills_dir=tmp_path / "skills",
    )
    fake_bridge = SimpleNamespace(execution=fake_execution, _resolve_skills_dir=lambda: tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)

    run_store = RunStateStore(tmp_path / "runs")
    class LocalFormRules(dict):
        def get(self, key, default=None):
            return {"effect": "local"} if key[1] == "https://cert.local" else default

    driver_box: dict[str, Any] = {"driver": FormAndHealDriver()}
    monkeypatch.setattr(
        runtime_bridge,
        "UnifiedAutomationRunner",
        lambda: UnifiedAutomationRunner(
            driver=driver_box["driver"],
            field_rules=LocalFormRules(),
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

        # 1. Create teaching note for a 2-field form + Submit button, then compile
        note = (
            await client.post(
                "/api/v1/genesis/workbench/task-drafts/teaching",
                headers=headers,
                json={
                    **ctx,
                    "scope": scope_hash,
                    "name": "Excel批量新建证明申请",
                    "read_only": False,
                    "version": 3,
                    "controls": {
                        "c_1_1": {"tag": "input", "role": "textbox", "labelText": "申请人姓名", "testId": "input-name"},
                        "c_1_2": {"tag": "input", "role": "textbox", "labelText": "事项名称", "testId": "input-item"},
                        "c_1_3": {"tag": "button", "role": "button", "accessibleName": "提交申请", "testId": "btn-submit-v1"},
                    },
                    "steps": [
                        {"kind": "input", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"},
                        {"kind": "input", "frame": 1, "frame_origin": "main", "control": 2, "control_ref": "c_1_2"},
                        {"kind": "click", "frame": 1, "frame_origin": "main", "control": 3, "control_ref": "c_1_3"},
                    ],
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

        # 2. Upload Excel dataset with 4 rows
        xlsx_raw = _make_xlsx_bytes(
            ["申请编号", "姓名", "事项"],
            [
                ["B-01", "张三", "无房证明"],
                ["B-02", "李四", "完税证明"],
                ["B-03", "王五", "社保证明"],
                ["B-04", "赵六", "户口证明"],
            ],
        )
        up = await client.post(
            "/api/v1/genesis/workbench/task-drafts/automation/datasets/upload",
            headers=headers,
            json={
                **ctx,
                "filename": "apply_list.xlsx",
                "content_base64": base64.b64encode(xlsx_raw).decode("ascii"),
                "max_rows": 5000,
            },
        )
        assert up.status_code == 200, up.text
        ds_meta = up.json()
        assert ds_meta["row_count"] == 4
        assert ds_meta["headers"] == ["申请编号", "姓名", "事项"]

        # 3. Upgrade to dataset.for_each + append data.extract_fields + browser.download inside the loop
        ds_draft = (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/automation/{draft['draft_id']}/revise",
                headers=headers,
                json={
                    **ctx,
                    "expected_edit_version": draft["edit_version"],
                    "action": "upgrade_dataset_batch",
                    "payload": {
                        "dataset_id": ds_meta["dataset_id"],
                        "dataset_filename": ds_meta["filename"],
                        "field_mapping": {"step_1": "姓名", "step_2": "事项"},
                        "key_header": "申请编号",
                        "max_rows": 5000,
                    },
                },
            )
        ).json()
        loop_id = ds_draft["definition"]["steps"][0]["id"]
        assert ds_draft["definition"]["steps"][0]["op"] == "dataset.for_each"

        ext_draft = (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/automation/{ds_draft['draft_id']}/revise",
                headers=headers,
                json={
                    **ctx,
                    "expected_edit_version": ds_draft["edit_version"],
                    "action": "insert_extract_fields",
                    "payload": {
                        "parent_loop_id": loop_id,
                        "fields": [{"label": "回执编号", "selector": ".receipt-no", "extract": "text"}],
                    },
                },
            )
        ).json()

        full_draft = (
            await client.post(
                f"/api/v1/genesis/workbench/task-drafts/automation/{ext_draft['draft_id']}/revise",
                headers=headers,
                json={
                    **ctx,
                    "expected_edit_version": ext_draft["edit_version"],
                    "action": "insert_download",
                    "payload": {"parent_loop_id": loop_id, "label": "下载回执"},
                },
            )
        ).json()
        draft_id = full_draft["draft_id"]

        # 4. Dry-run verifies form targets with 0 mutations & records trial evidence
        dry = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run",
            headers=headers,
            json={**ctx, "tab_id": "tab_cert", "expected_origin": "https://cert.local", "execution_mode": "dry_run"},
        )
        assert dry.status_code == 200, dry.text
        assert dry.json()["counters"]["matched"] == 4
        assert driver_box["driver"].submitted_forms == []

        # Extract/download plus submission cannot be approved as one effect.
        pre = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/preflight",
            headers=headers,
            json={**ctx, "tab_id": "tab_cert", "expected_origin": "https://cert.local"},
        )
        assert pre.status_code == 403
        for execution_mode in ("sample_trial", "execute"):
            blocked = await client.post(
                f"/api/v1/genesis/workbench/task-drafts/automation/{draft_id}/run",
                headers=headers,
                json={**ctx, "tab_id": "tab_cert", "expected_origin": "https://cert.local",
                      "execution_mode": execution_mode, "confirm_write_batch": True},
            )
            assert blocked.status_code == 403
        assert driver_box["driver"].submitted_forms == []


def test_dev_server_proxy_allows_m5_dataset_heal_and_extracted_export():
    run_id = "run_m5abc123456"
    assert dev_server._RUNTIME_ROUTES["POST"].fullmatch("task-drafts/automation/datasets/upload")
    assert dev_server._RUNTIME_ROUTES["POST"].fullmatch(f"task-drafts/automation/runs/{run_id}/heal")
    assert dev_server._RUNTIME_ROUTES["GET"].fullmatch(f"task-drafts/automation/runs/{run_id}/extracted/export")


def test_convert_pause_to_click_and_single_step_execution(tmp_path: Path):
    from jiuwenswarm.genesis_workbench.automation_flow import (
        AutomationRevisionRequest,
        apply_automation_revision,
        compile_teaching_note,
    )
    from jiuwenswarm.genesis_workbench.skills_recorder import RecordedControlHint, Teaching, TeachingStep

    ns = "c" * 64
    teaching = Teaching(
        version=3,
        page_path="/staging/proofApply",
        controls={
            "c_1_1": RecordedControlHint(tag="li", accessibleName="证明申请", stableClasses=["el-menu-item"]),
            "c_1_2": RecordedControlHint(tag="button", role="button", accessibleName="提交", testId="btn-submit-v2"),
        },
        steps=[
            TeachingStep(kind="manual", frame=1, frame_origin="main", control=1, control_ref="c_1_1"),
            TeachingStep(kind="manual", frame=1, frame_origin="main", control=2, control_ref="c_1_2"),
        ],
        gaps=[],
    )
    _, doc = compile_teaching_note(
        name="旧示教转点击与单步测试",
        teaching=teaching,
        source_draft_id="wbd_" + "8" * 64,
        namespace=ns,
        app_id="app_cert",
    )
    assert [s["op"] for s in doc["revision"]["definition"]["steps"]] == ["human.pause", "human.pause"]
    assert len([r for r in doc["catalog"]["review_items"] if r["code"] == "MANUAL_STEP"]) == 2

    # Batch convert all manual human.pause steps with targets to browser.click
    converted = apply_automation_revision(
        doc,
        AutomationRevisionRequest(
            app_id="app_cert",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version="0" * 64,
            action="convert_pause_to_click",
            payload={"convert_all": True},
        ),
        ns,
    )
    steps = converted["revision"]["definition"]["steps"]
    assert [s["op"] for s in steps] == ["browser.click", "browser.click"]
    assert steps[0]["mutating"] is False
    assert steps[1]["mutating"] is True  # "提交" auto-detected as mutating
    assert [r for r in converted["catalog"]["review_items"] if r["code"] == "MANUAL_STEP"] == []

    # Execute ONLY step_1 via Step-Over (single_step_id)
    drv = FormAndHealDriver()
    runner = UnifiedAutomationRunner(driver=drv, run_store=RunStateStore(tmp_path / "runs_step"), sleep_fn=lambda _: None)
    step_res = runner.execute_single_step(
        document=converted,
        namespace=ns,
        tab_id="tab_cert",
        step_id="step_1",
        expected_origin="https://cert.local",
    )
    assert step_res["status"] == "failed"
    assert step_res["single_step_id"] == "step_1"
    assert step_res["counters"]["succeeded"] == 0
    assert len(drv.submitted_forms) == 0

    # Single-step MUST reject $current_row targets instead of clicking an ambiguous whole-page button
    batched = apply_automation_revision(
        converted,
        AutomationRevisionRequest(
            app_id="app_cert",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version="0" * 64,
            action="upgrade_batch",
            payload={"filter_header": "状态", "filter_comparator": "eq", "filter_value": "待提交"},
        ),
        ns,
    )
    with pytest.raises(Exception) as row_exc:
        runner.execute_single_step(
            document=batched,
            namespace=ns,
            tab_id="tab_cert",
            step_id="step_1",
            expected_origin="https://cert.local",
        )
    assert getattr(row_exc.value, "code", "") == "WORKBENCH_SINGLE_STEP_UNSUPPORTED"


def test_custom_dropdown_pairing_insert_picked_click_delete_step_and_mask_cleanup(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_workbench.automation_flow import (
        AutomationRevisionRequest,
        apply_automation_revision,
        compile_teaching_note,
    )
    from jiuwenswarm.genesis_workbench.automation_runner import UnifiedAutomationRunner
    from jiuwenswarm.genesis_workbench.skills_recorder import Teaching

    ns = "ns_dropdown_pair"
    teaching = Teaching.model_validate({
        "version": 3,
        "page_path": "/staging/proofApply",
        "steps": [
            {"kind": "click", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"},
            {"kind": "click", "frame": 1, "frame_origin": "main", "control": 2, "control_ref": "c_1_2"},
            {"kind": "click", "frame": 1, "frame_origin": "main", "control": 3, "control_ref": "c_1_3"},
        ],
        "controls": {
            "c_1_1": {
                "tag": "input",
                "role": "textbox",
                "accessibleName": "事项名称",
                "labelText": "事项名称",
                "stableClasses": ["el-input__inner"],
                "dataAttrs": {"type": "text", "placeholder": "请选择事项名称"},
                "pathDirs": [
                    {"tag": "div", "classes": ["el-select"], "nth": 1},
                    {"tag": "input", "classes": ["el-input__inner"], "nth": 1},
                ],
            },
            "c_1_2": {
                "tag": "li",
                "accessibleName": "公共场所卫生许可",
                "textExact": "公共场所卫生许可",
                "stableClasses": ["el-select-dropdown__item"],
            },
            "c_1_3": {
                "tag": "button",
                "role": "button",
                "accessibleName": "保存",
                "textExact": "保存",
            },
        },
        "gaps": [],
    })
    _, doc = compile_teaching_note(
        name="下拉合并测试",
        teaching=teaching,
        source_draft_id="wbd_src_dd",
        namespace=ns,
        app_id="app_cert",
    )
    steps = doc["revision"]["definition"]["steps"]
    # Neighboring observations are insufficient to prove ownership or selection.
    assert [step["op"] for step in steps] == ["human.pause", "human.pause", "browser.click"]
    assert [item["code"] for item in doc["catalog"]["review_items"] if item["code"].startswith("recording_")] == [
        "recording_option_review", "recording_option_review",
    ]
    assert "公共场所卫生许可" not in str(doc["catalog"])

    # insert_picked_click before step_1 inserts a fresh browser.click at index 0
    inserted = apply_automation_revision(
        doc,
        AutomationRevisionRequest(
            app_id="app_cert",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version="0" * 64,
            action="insert_picked_click",
            payload={
                "before_step_id": steps[0]["id"],
                "label": "新建申请",
                "strategies": [{"by": "role", "role": "button", "name": "新建申请", "exact": True}],
            },
        ),
        ns,
    )
    ins_steps = inserted["revision"]["definition"]["steps"]
    assert len(ins_steps) == 4
    assert ins_steps[0]["op"] == "browser.click"
    assert ins_steps[1]["op"] == "human.pause"

    # delete_step removes the newly inserted step cleanly; deleting down to 0 is rejected
    after_del = apply_automation_revision(
        inserted,
        AutomationRevisionRequest(
            app_id="app_cert",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version="0" * 64,
            action="delete_step",
            payload={"step_id": ins_steps[0]["id"]},
        ),
        ns,
    )
    assert len(after_del["revision"]["definition"]["steps"]) == 3
    after_del = apply_automation_revision(
        after_del,
        AutomationRevisionRequest(
            app_id="app_cert", agent_id="default-general", mode="guided_auto",
            expected_edit_version="0" * 64, action="delete_step", payload={"step_id": "step_1"},
        ),
        ns,
    )
    after_del2 = apply_automation_revision(
        after_del,
        AutomationRevisionRequest(
            app_id="app_cert",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version="0" * 64,
            action="delete_step",
            payload={"step_id": after_del["revision"]["definition"]["steps"][1]["id"]},
        ),
        ns,
    )
    assert len(after_del2["revision"]["definition"]["steps"]) == 1
    with pytest.raises(Exception) as last_exc:
        apply_automation_revision(
            after_del2,
            AutomationRevisionRequest(
                app_id="app_cert",
                agent_id="default-general",
                mode="guided_auto",
                expected_edit_version="0" * 64,
                action="delete_step",
                payload={"step_id": after_del2["revision"]["definition"]["steps"][0]["id"]},
            ),
            ns,
        )
    assert "cannot_delete_last_step" in str(last_exc.value)

    from jiuwenswarm.genesis_workbench.flow_contract import FlowError

    # Unresolved selections cannot be bypassed by stepping into a leaf.
    drv = FormAndHealDriver()
    runner = UnifiedAutomationRunner(driver=drv, run_store=RunStateStore(tmp_path / "runs_mask"), sleep_fn=lambda _: None)
    with pytest.raises(FlowError, match="recording_review_required"):
        runner.execute_single_step(
            document=after_del2,
            namespace=ns,
            tab_id="tab_cert",
            step_id=after_del2["revision"]["definition"]["steps"][0]["id"],
            expected_origin="https://cert.local",
        )
    assert drv.mask_events == []


async def test_m5_http_independent_readonly_extract_export_and_localized_heal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    """Independent coverage for M5 extracted Excel export, localized heal + draft revision, and ledger export."""
    from automation_interpreter_fixture import run_interpreter

    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    fake_execution = SimpleNamespace(
        owner=lambda: "operator-m5-ind",
        draft_binding=lambda app_id, agent_id, mode, allow_cached_catalog=False: {
            "owner": "operator-m5-ind", "app_id": app_id, "agent_id": agent_id,
            "mode": mode, "policy_digest": "d" * 64,
        },
        task_access=lambda _owner: {"design": True, "favorite": True},
        origins_for=lambda _app_id, _agent: ["https://cert.local"],
        agent_for=lambda _agent_id: SimpleNamespace(skills=[], tool_allowlist=[]),
        flow_entries={},
        skills_dir=tmp_path / "skills",
    )
    fake_bridge = SimpleNamespace(execution=fake_execution, _resolve_skills_dir=lambda: tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)

    run_store = RunStateStore(tmp_path / "runs_ind")
    drv = FormAndHealDriver(drift_submit_locator=True)
    monkeypatch.setattr(
        runtime_bridge,
        "UnifiedAutomationRunner",
        lambda: UnifiedAutomationRunner(driver=drv, run_store=run_store, sleep_fn=lambda _: None),
    )

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    ctx = {"app_id": "app_cert", "agent_id": "default-general", "mode": "guided_auto"}
    headers = {"Origin": "http://127.0.0.1:5173", "Host": "127.0.0.1:5173"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173") as client:
        scope_hash = (await client.get("/api/v1/genesis/workbench/task-drafts", params=ctx)).json()["scope"]

        # 1. Independent read-only extraction -> HTTP run -> extracted/export Excel
        note = (await client.post(
            "/api/v1/genesis/workbench/task-drafts/teaching", headers=headers,
            json={
                **ctx, "scope": scope_hash, "name": "独立详情抽取", "read_only": False, "version": 3,
                "controls": {"c_1_1": {"tag": "span", "accessibleName": "回执号", "testId": "rcpt"}},
                "steps": [{"kind": "manual", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"}],
                "gaps": [],
            },
        )).json()
        compiled = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/teaching/{note['draft_id']}/compile", headers=headers,
            json={**ctx, "compile_mode": "direct"},
        )).json()
        with_ext = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{compiled['draft_id']}/revise", headers=headers,
            json={
                **ctx, "expected_edit_version": compiled["edit_version"], "action": "insert_extract_fields",
                "payload": {"fields": [{"label": "回执编号", "selector": ".receipt-no", "extract": "text"}]},
            },
        )).json()
        ro_draft = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{with_ext['draft_id']}/revise", headers=headers,
            json={
                **ctx, "expected_edit_version": with_ext["edit_version"], "action": "delete_step",
                "payload": {"step_id": "step_1"},
            },
        )).json()

        run_ext = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{ro_draft['draft_id']}/run", headers=headers,
            json={**ctx, "tab_id": "tab_cert", "expected_origin": "https://cert.local", "execution_mode": "execute"},
        )
        assert run_ext.status_code == 200 and run_ext.json()["status"] == "completed"
        assert run_ext.json()["counters"]["extracted"] == 1

        exp = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_ext.json()['run_id']}/extracted/export",
            params=ctx,
        )
        assert exp.status_code == 200
        assert "spreadsheetml" in exp.headers["content-type"]
        wb = openpyxl.load_workbook(BytesIO(exp.content))
        ws = wb["详情抽取结果"]
        assert ws.max_row == 2 and ws["E1"].value == "回执编号"

        # 2. Independent localized heal confirmation + save new draft revision (no auto-resume)
        heal_note = (await client.post(
            "/api/v1/genesis/workbench/task-drafts/teaching", headers=headers,
            json={
                **ctx, "scope": scope_hash, "name": "自愈定位流程", "read_only": False, "version": 3,
                "controls": {"c_1_1": {"tag": "button", "role": "button", "accessibleName": "提交申请", "testId": "btn-submit-v1"}},
                "steps": [{"kind": "click", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"}],
                "gaps": [],
            },
        )).json()
        heal_draft = (await client.post(
            f"/api/v1/genesis/workbench/task-drafts/teaching/{heal_note['draft_id']}/compile", headers=headers,
            json={**ctx, "compile_mode": "direct"},
        )).json()
        # Trigger waiting_heal via interpreter fixture to test HTTP /heal endpoint independently
        from jiuwenswarm.genesis_workbench.task_drafts import DraftStore
        doc_heal, _, _ = DraftStore(tmp_path, fake_execution.draft_binding(**ctx)).load_automation_document(heal_draft["draft_id"])
        healed_run = run_interpreter(
            UnifiedAutomationRunner(driver=drv, run_store=run_store, sleep_fn=lambda _: None),
            document=doc_heal, namespace=scope_hash, tab_id="tab_cert",
            expected_origin="https://cert.local", execution_mode="execute",
        )
        assert healed_run["status"] == "waiting_heal"
        assert "strategies" not in healed_run["active_heal"]["candidates"][0]
        private_card = run_store.get_state(healed_run["run_id"])["active_heal"]
        assert private_card["candidates"][0]["strategies"] == [{"by": "test_id", "value": "btn-submit-v2"}]
        heal_ticket = healed_run["active_heal"]["ticket"]
        heal_cand_id = healed_run["active_heal"]["candidates"][0]["candidate_id"]
        assert heal_ticket and heal_cand_id

        heal_resp = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{healed_run['run_id']}/heal", headers=headers,
            json={
                **ctx,
                "action": "confirm_heal",
                "ticket": heal_ticket,
                "candidate_id": heal_cand_id,
                "save_patch_as_draft": True,
                "draft_id": heal_draft["draft_id"],
                "expected_edit_version": heal_draft["edit_version"],
            },
        )
        assert heal_resp.status_code == 200, heal_resp.text
        heal_json = heal_resp.json()
        assert heal_json["status"] == "paused"
        assert heal_json["draft_save"] == "saved"
        assert "strategies" not in heal_json and "_strategies" not in heal_json
        assert heal_json["saved_draft"]["draft_id"] != heal_draft["draft_id"]
        assert drv.submitted_forms == []  # Confirming heal never auto-dispatches!

        # 3. Independent ledger/export Excel download
        ledger_exp = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{healed_run['run_id']}/ledger/export",
            params=ctx,
        )
        assert ledger_exp.status_code == 200
        assert "spreadsheetml" in ledger_exp.headers["content-type"]

    # 4. Independent download step coverage via interpreter fixture
    dl_drv = FormAndHealDriver()
    from jiuwenswarm.genesis_workbench.automation_flow import (
        AutomationRevisionRequest,
        apply_automation_revision,
        compile_teaching_note,
    )
    from jiuwenswarm.genesis_workbench.skills_recorder import RecordedControlHint, Teaching, TeachingStep
    ns_dl = "f" * 64
    _, base_dl = compile_teaching_note(
        name="独立下载测试",
        teaching=Teaching(
            version=3, page_path="/dl",
            controls={"c_1_1": RecordedControlHint(tag="span", accessibleName="占位", testId="p")},
            steps=[TeachingStep(kind="manual", frame=1, frame_origin="main", control=1, control_ref="c_1_1")],
            gaps=[],
        ),
        source_draft_id="wbd_" + "9" * 64, namespace=ns_dl, app_id="app_cert",
    )
    with_dl = apply_automation_revision(
        base_dl,
        AutomationRevisionRequest(
            app_id="app_cert", agent_id="default-general", mode="guided_auto",
            expected_edit_version="0" * 64, action="insert_download",
            payload={"label": "下载回执"},
        ),
        ns_dl,
    )
    only_dl = apply_automation_revision(
        with_dl,
        AutomationRevisionRequest(
            app_id="app_cert", agent_id="default-general", mode="guided_auto",
            expected_edit_version="0" * 64, action="delete_step",
            payload={"step_id": "step_1"},
        ),
        ns_dl,
    )
    dl_res = run_interpreter(
        UnifiedAutomationRunner(driver=dl_drv, run_store=RunStateStore(tmp_path / "runs_dl"), sleep_fn=lambda _: None),
        document=only_dl, namespace=ns_dl, tab_id="tab_cert",
        expected_origin="https://cert.local", execution_mode="execute",
    )
    assert dl_res["stop_reason"] == "EXPORT_NOT_AUTHORIZED"
    assert dl_drv.downloads == 0


def test_dataset_unicode_separators_preserve_one_business_row(tmp_path: Path):
    store = AutomationDatasetStore(tmp_path, "a" * 64)
    value = "A\u2028B\u2029C"
    meta = store.save_bytes(filename="batch.csv", raw_bytes=f"key,text\n01,{value}\n".encode())
    assert list(store.iter_rows(meta["dataset_id"])) == [(1, {"key": "01", "text": value})]
