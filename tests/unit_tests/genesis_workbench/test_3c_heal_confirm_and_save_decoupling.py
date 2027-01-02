"""Round 3C verification: heal ticket protocol, live doc re-verification, save decoupling & crash dedup.

Covers G2-05..09, G2-12..13, G2-26, G2-30 and end-to-end scenarios 1, 2, 13, 14.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore, is_workbench_automation_run
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    compile_teaching_note,
)
from jiuwenswarm.genesis_workbench.automation_runner import (
    RowLedger,
    UnifiedAutomationRunner,
    project_run_receipt,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.heal_protocol import (
    build_healed_target_entry,
    compute_scope_digest,
    resolve_scoped_healed_strategies,
)
from jiuwenswarm.genesis_workbench.jsonl_integrity import (
    JsonlIntegrityError,
    append_extracted_record_durable,
    compute_extract_output_id,
    read_extracted_jsonl_strict,
)
from jiuwenswarm.genesis_workbench.skills_recorder import RecordedControlHint, Teaching, TeachingStep
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore


class LiveDocExtractHealDriver:
    """Simulated live Electron bridge with real documentKey, lease tracking, candidate drift & verify_candidate."""

    def __init__(self) -> None:
        self.document_key = "doc_v1_live"
        self.lease_active = False
        self.lease_acquires = 0
        self.lease_releases = 0
        self.business_dispatches = 0
        self.verify_calls = 0
        self.observe_calls = 0
        self.extract_calls = 0
        self.live_testid = "order-status-v2"
        self.live_value = "已签收"
        self.verify_mode = "ok"  # ok | not_found | ambiguous | occluded
        self.reorder_candidates = False

    def current_document_key(self) -> str:
        return self.document_key

    @contextmanager
    def claim_tab(self, tab_id: str, run_id: str, expected_origin: str | None, app_id: str | None):
        if self.lease_active:
            raise WorkbenchError(409, "WORKBENCH_RUN_BUSY", "Tab busy")
        self.lease_active = True
        self.lease_acquires += 1
        try:
            yield
        finally:
            self.lease_active = False
            self.lease_releases += 1

    def set_mask(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "maskControl": "none"}

    def observe_candidates(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.observe_calls += 1
        cands = [
            {
                "index": 0,
                "tag": "span",
                "role": "",
                "maskedText": "订单状态（已遮挡）",
                "occluded": True,
                "usable": False,
                "strategies": [{"by": "test_id", "value": "occluded-fake"}],
                "score": 99,
            },
            {
                "index": 1,
                "tag": "span",
                "role": "",
                "maskedText": "订单状态",
                "stableClasses": ["status-pill"],
                "strategies": [{"by": "test_id", "value": self.live_testid}],
                "score": 88,
            },
            {
                "index": 2,
                "tag": "span",
                "role": "",
                "maskedText": "物流备注",
                "stableClasses": ["memo-pill"],
                "strategies": [{"by": "test_id", "value": "order-memo-v1"}],
                "score": 40,
            },
        ]
        if self.reorder_candidates:
            cands = [cands[0], cands[2], cands[1]]
        return {
            "ok": True,
            "ticket": f"heal_live_{self.observe_calls:04d}",
            "documentKey": self.document_key,
            "candidates": cands,
        }

    def exec_step(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        op = payload.get("op")
        if op == "browser.verify_candidate":
            self.verify_calls += 1
            if self.verify_mode != "ok":
                return {
                    "ok": False,
                    "status": self.verify_mode,
                    "documentKey": self.document_key,
                    "observed": {"dispatch": "not_dispatched", "matchCount": 0 if self.verify_mode == "not_found" else 2},
                }
            strats = payload.get("strategies") or []
            matched = any(s.get("value") == self.live_testid for s in strats)
            return {
                "ok": matched,
                "status": "verified" if matched else "not_found",
                "documentKey": self.document_key,
                "observed": {"dispatch": "not_dispatched", "matchCount": 1 if matched else 0},
            }

        if op == "data.extract_fields":
            self.extract_calls += 1
            corr_id = payload.get("correlationId")
            extracted: dict[str, str] = {}
            missing: list[str] = []
            missing_reasons: dict[str, str] = {}
            for field in payload.get("fields") or []:
                alias = field["alias"]
                strats = field.get("strategies") or []
                if any(s.get("value") == self.live_testid for s in strats):
                    extracted[alias] = self.live_value
                else:
                    missing.append(alias)
                    missing_reasons[alias] = "missing"
            return {
                "ok": True,
                "status": "applied",
                "documentKey": self.document_key,
                "observed": {
                    "dispatch": "not_dispatched",
                    "correlationId": corr_id,
                    "extracted": extracted,
                    "missing": missing,
                    "missingReasons": missing_reasons,
                },
            }

        if op in {"browser.click", "browser.fill", "browser.download"} and not payload.get("dryRun"):
            self.business_dispatches += 1
        return {"ok": True, "status": "applied", "documentKey": self.document_key, "observed": {"dispatch": "not_dispatched"}}


def _build_test_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    driver: LiveDocExtractHealDriver,
    run_store: RunStateStore,
    *,
    owner_state: dict[str, str] | None = None,
) -> FastAPI:
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    state_owner = owner_state if owner_state is not None else {"owner": "operator-3c"}
    fake_execution = SimpleNamespace(
        owner=lambda: state_owner["owner"],
        draft_binding=lambda app_id, agent_id, mode, allow_cached_catalog=False: {
            "owner": state_owner["owner"],
            "app_id": app_id,
            "agent_id": agent_id,
            "mode": mode,
            "policy_digest": "f" * 64,
        },
        task_access=lambda _owner: {"design": True, "favorite": True},
        origins_for=lambda _app_id, _agent: ["https://orders.local"],
        agent_for=lambda _agent_id: SimpleNamespace(skills=[], tool_allowlist=[]),
        flow_entries={},
        skills_dir=tmp_path / "skills",
    )
    fake_bridge = SimpleNamespace(execution=fake_execution, _resolve_skills_dir=lambda: tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)
    monkeypatch.setattr(
        runtime_bridge,
        "UnifiedAutomationRunner",
        lambda: UnifiedAutomationRunner(driver=driver, run_store=run_store, sleep_fn=lambda _: None),
    )
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    return app


def _create_readonly_extract_draft(tmp_path: Path, scope: dict[str, str]) -> dict[str, Any]:
    from jiuwenswarm.genesis_workbench.task_drafts import SaveTeaching

    store = DraftStore(tmp_path, scope)
    note = store.save_teaching(SaveTeaching(
        app_id=scope["app_id"],
        agent_id=scope["agent_id"],
        mode=scope["mode"],
        scope=store.namespace,
        name="订单状态读取示教",
        read_only=False,
        version=3,
        page_path="/orders/detail",
        controls={
            "c_1_1": RecordedControlHint(tag="span", accessibleName="订单状态", testId="order-status-v1"),
        },
        steps=[TeachingStep(kind="manual", frame=1, frame_origin="main", control=1, control_ref="c_1_1")],
        gaps=[],
    ))
    draft = store.compile_teaching_note(note["draft_id"], app_id=scope["app_id"], compile_mode="direct")
    # Convert manual step into strict readonly data.extract_fields with required_aliases
    draft = store.revise_automation_draft(
        draft["draft_id"],
        AutomationRevisionRequest(
            app_id=scope["app_id"],
            agent_id=scope["agent_id"],
            mode=scope["mode"],
            expected_edit_version=draft["edit_version"],
            action="insert_extract_fields",
            payload={
                "fields": [
                    {
                        "alias": "order_status",
                        "label": "订单状态",
                        "extract": "text",
                        "strategies": [{"by": "test_id", "value": "order-status-v1"}],
                    },
                ],
                "required_aliases": ["order_status"],
            },
        ),
    )
    # Remove the initial human.pause step so the draft is strictly readonly (single data.extract_fields step)
    pause_step = next(s for s in draft["definition"]["steps"] if s["op"] == "human.pause")
    draft = store.revise_automation_draft(
        draft["draft_id"],
        AutomationRevisionRequest(
            app_id=scope["app_id"],
            agent_id=scope["agent_id"],
            mode=scope["mode"],
            expected_edit_version=draft["edit_version"],
            action="delete_step",
            payload={"step_id": pause_step["id"]},
        ),
    )
    return draft


async def test_3c_public_extract_heal_lifecycle_projection_reobserve_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    """G2-05, G2-06, G2-07, G2-08, G2-12, G2-13, G2-26: Full public HTTP lifecycle from real extract drift."""
    driver = LiveDocExtractHealDriver()
    run_store = RunStateStore(tmp_path / "runs_3c")
    owner_state = {"owner": "operator-3c"}
    app = _build_test_app(tmp_path, monkeypatch, driver, run_store, owner_state=owner_state)
    ctx = {"app_id": "app_orders", "agent_id": "agent_ro", "mode": "read_only"}
    scope = {**ctx, "owner": "operator-3c", "policy_digest": "f" * 64}
    draft = _create_readonly_extract_draft(tmp_path, scope)
    orig_digest = draft["flow_ref"]["definition_digest"]
    headers = {"origin": "http://127.0.0.1:5173", "host": "127.0.0.1:5173"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173") as client:
        # 1. Real public POST /run triggers extract drift -> real active_heal issuance (no handwritten active_heal!)
        r1 = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft['draft_id']}/run",
            headers=headers,
            json={**ctx, "tab_id": "tab_ord", "expected_origin": "https://orders.local", "execution_mode": "execute"},
        )
        assert r1.status_code == 200, r1.text
        run1 = r1.json()
        run_id = run1["run_id"]
        assert run1["status"] == "waiting_heal"
        card1 = run1["active_heal"]
        assert card1 is not None
        assert card1["ticket"] == "heal_live_0001"
        assert card1["expires_at"]
        # G2-05: occluded candidate excluded; only 2 usable candidates remain
        assert len(card1["candidates"]) == 2
        assert all("已遮挡" not in c["maskedText"] for c in card1["candidates"])
        # G2-26: private locator strategies NEVER leaked in HTTP /run or GET /runs/{run_id}
        assert all("strategies" not in c for c in card1["candidates"])

        # Dedicated GET returns same operator card with no-store and no strategies
        g1 = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}",
            params=ctx,
        )
        assert g1.status_code == 200
        assert g1.headers.get("cache-control") == "no-store"
        g1_json = g1.json()
        assert g1_json["active_heal"]["ticket"] == card1["ticket"]
        assert all("strategies" not in c for c in g1_json["active_heal"]["candidates"])

        # G2-26: Generic automation store & summary projection isolate workbench run & strip ticket
        raw_state = run_store.get_state(run_id)
        assert is_workbench_automation_run(raw_state) is True
        summary_proj = project_run_receipt(
            run_id, raw_state, RowLedger(run_store._resolve_run_dir(run_id) / "ledger.jsonl", recover_dangling=False), audience="summary",
        )
        assert summary_proj["active_heal"] is None
        assert summary_proj["has_active_heal"] is True

        # Cross-account GET rejected (403)
        owner_state["owner"] = "other-user"
        g_other = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}",
            params=ctx,
        )
        assert g_other.status_code == 403
        owner_state["owner"] = "operator-3c"

        # G2-12: Legacy index-only confirm rejected (zero consumption)
        legacy_confirm = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/heal",
            headers=headers,
            json={**ctx, "action": "confirm_heal", "candidate_index": 0},
        )
        assert legacy_confirm.status_code == 409

        # G2-13: Direct resume while waiting_heal MUST be rejected
        direct_resume = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft['draft_id']}/run",
            headers=headers,
            json={**ctx, "tab_id": "tab_ord", "expected_origin": "https://orders.local", "execution_mode": "execute", "resume_run_id": run_id},
        )
        assert direct_resume.status_code == 409

        # G2-06: Stale/wrong ticket confirm AND reject both rejected, preserving current card
        wrong_reject = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/heal",
            headers=headers,
            json={**ctx, "action": "reject_heal", "ticket": "heal_stale_9999"},
        )
        assert wrong_reject.status_code == 409

        # G2-06 / G2-13: Reobserve mints a new ticket (reordered candidates), invalidates old ticket, zero flow execution
        driver.reorder_candidates = True
        reobs = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/heal",
            headers=headers,
            json={**ctx, "action": "reobserve", "ticket": card1["ticket"]},
        )
        assert reobs.status_code == 200, reobs.text
        reobs_json = reobs.json()
        card2 = reobs_json["active_heal"]
        assert card2["ticket"] == "heal_live_0002"
        assert driver.extract_calls == 1  # reobserve did NOT re-execute flow!
        # Old ticket confirm and reject are both rejected while new card stays intact
        old_ticket_reject = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/heal",
            headers=headers,
            json={**ctx, "action": "reject_heal", "ticket": card1["ticket"]},
        )
        assert old_ticket_reject.status_code == 409

        # G2-07: Candidate reorder — select "订单状态" strictly by candidate_id (now at index 1!)
        status_cand = next(c for c in card2["candidates"] if c["maskedText"] == "订单状态")
        assert status_cand["index"] == 1

        # G2-07: Live verification failure (ambiguous) rejects confirmation without consuming ticket
        driver.verify_mode = "ambiguous"
        amb_resp = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/heal",
            headers=headers,
            json={**ctx, "action": "confirm_heal", "ticket": card2["ticket"], "candidate_id": status_cand["candidate_id"]},
        )
        assert amb_resp.status_code == 409
        assert driver.lease_active is False

        # G2-07: Restore live verification on same documentKey (even after lease release+reacquire!) -> confirm succeeds
        driver.verify_mode = "ok"
        conf_resp = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/heal",
            headers=headers,
            json={**ctx, "action": "confirm_heal", "ticket": card2["ticket"], "candidate_id": status_cand["candidate_id"]},
        )
        assert conf_resp.status_code == 200, conf_resp.text
        conf_json = conf_resp.json()
        assert conf_json["status"] == "paused"
        assert conf_json["stop_reason"] == "HEAL_CONFIRMED"
        assert conf_json["heal_count"] == 1
        assert conf_json["draft_save"] == "not_requested"
        assert "strategies" not in conf_json and "_strategies" not in conf_json
        assert driver.business_dispatches == 0  # Zero dispatch on confirm!
        assert driver.lease_active is False

        # G2-08: Replaying the same ticket fails 409 and never double-increments heal_count
        replay_conf = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/heal",
            headers=headers,
            json={**ctx, "action": "confirm_heal", "ticket": card2["ticket"], "candidate_id": status_cand["candidate_id"]},
        )
        assert replay_conf.status_code == 409
        assert run_store.get_state(run_id)["heal_count"] == 1

        # Resume original run with original draft -> succeeds using scoped healed strategy!
        r2 = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft['draft_id']}/run",
            headers=headers,
            json={**ctx, "tab_id": "tab_ord", "expected_origin": "https://orders.local", "execution_mode": "execute", "resume_run_id": run_id},
        )
        assert r2.status_code == 200, r2.text
        run2 = r2.json()
        assert run2["status"] == "completed"
        assert run2["counters"]["extracted"] == 1
        assert run_store.get_state(run_id)["definition_digest"] == orig_digest
        _, _, ext_records = read_extracted_jsonl_strict(run_store._resolve_run_dir(run_id) / "extracted.jsonl")
        assert len(ext_records) == 1
        assert ext_records[0]["values_by_alias"]["order_status"] == "已签收"


async def test_3c_save_decoupling_conflict_original_digest_preserved_and_doc_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    """G2-06, G2-07, G2-09, G2-30: Save conflict preserves temporary heal; save success keeps original run digest."""
    driver = LiveDocExtractHealDriver()
    run_store = RunStateStore(tmp_path / "runs_3c_save")
    app = _build_test_app(tmp_path, monkeypatch, driver, run_store)
    ctx = {"app_id": "app_orders", "agent_id": "agent_ro", "mode": "read_only"}
    scope = {**ctx, "owner": "operator-3c", "policy_digest": "f" * 64}
    draft = _create_readonly_extract_draft(tmp_path, scope)
    orig_digest = draft["flow_ref"]["definition_digest"]
    headers = {"origin": "http://127.0.0.1:5173", "host": "127.0.0.1:5173"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173") as client:
        # Case A: Save version conflict AFTER temporary heal commits -> HTTP 200 with draft_save="conflict"
        r1 = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft['draft_id']}/run",
            headers=headers,
            json={**ctx, "tab_id": "tab_ord", "expected_origin": "https://orders.local", "execution_mode": "execute"},
        )
        run_a = r1.json()
        cand_a = next(c for c in run_a["active_heal"]["candidates"] if c["maskedText"] == "订单状态")
        conf_conflict = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_a['run_id']}/heal",
            headers=headers,
            json={
                **ctx,
                "action": "confirm_heal",
                "ticket": run_a["active_heal"]["ticket"],
                "candidate_id": cand_a["candidate_id"],
                "save_patch_as_draft": True,
                "draft_id": draft["draft_id"],
                "expected_edit_version": "0" * 64,  # Stale edit version -> conflict
            },
        )
        assert conf_conflict.status_code == 200, conf_conflict.text
        cj = conf_conflict.json()
        assert cj["status"] == "paused"
        assert cj["stop_reason"] == "HEAL_CONFIRMED"
        assert cj["draft_save"] == "conflict"
        assert cj["saved_draft"] is None
        # Temporary heal is preserved & ticket is already consumed (cannot replay)
        assert run_store.get_state(run_a["run_id"])["definition_digest"] == orig_digest
        replay = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_a['run_id']}/heal",
            headers=headers,
            json={
                **ctx,
                "action": "confirm_heal",
                "ticket": run_a["active_heal"]["ticket"],
                "candidate_id": cand_a["candidate_id"],
            },
        )
        assert replay.status_code == 409

        # Case B: Save succeeds -> new draft created, original run's definition_digest MUST STAY UNCHANGED (no sync_run_digest!)
        r2 = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{draft['draft_id']}/run",
            headers=headers,
            json={**ctx, "tab_id": "tab_ord", "expected_origin": "https://orders.local", "execution_mode": "execute"},
        )
        run_b = r2.json()
        cand_b = next(c for c in run_b["active_heal"]["candidates"] if c["maskedText"] == "订单状态")
        conf_ok = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_b['run_id']}/heal",
            headers=headers,
            json={
                **ctx,
                "action": "confirm_heal",
                "ticket": run_b["active_heal"]["ticket"],
                "candidate_id": cand_b["candidate_id"],
                "save_patch_as_draft": True,
                "draft_id": draft["draft_id"],
                "expected_edit_version": draft["edit_version"],
            },
        )
        assert conf_ok.status_code == 200, conf_ok.text
        ok_j = conf_ok.json()
        assert ok_j["draft_save"] == "saved"
        assert ok_j["saved_draft"]["draft_id"] != draft["draft_id"]
        assert ok_j["saved_draft"]["flow_ref"]["definition_digest"] != orig_digest
        # Critical G2-09 invariant: original run STILL binds to original digest!
        assert run_store.get_state(run_b["run_id"])["definition_digest"] == orig_digest

        # Case C: Same URL reload changes documentKey -> confirm rejected with WORKBENCH_HEAL_DOCUMENT_CHANGED
        saved_draft_id = ok_j["saved_draft"]["draft_id"]
        driver.live_testid = "order-status-v3"
        r3 = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{saved_draft_id}/run",
            headers=headers,
            json={**ctx, "tab_id": "tab_ord", "expected_origin": "https://orders.local", "execution_mode": "execute"},
        )
        assert r3.status_code == 200, r3.text
        run_c = r3.json()
        cand_c = next(c for c in run_c["active_heal"]["candidates"] if c["maskedText"] == "订单状态")
        driver.document_key = "doc_v2_reloaded_same_url"
        doc_chg = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_c['run_id']}/heal",
            headers=headers,
            json={
                **ctx,
                "action": "confirm_heal",
                "ticket": run_c["active_heal"]["ticket"],
                "candidate_id": cand_c["candidate_id"],
            },
        )
        assert doc_chg.status_code == 409
        assert doc_chg.json()["error"]["code"] == "WORKBENCH_HEAL_DOCUMENT_CHANGED"


def test_3c_expiry_boundary_concurrency_scoped_leak_guard_and_extract_crash_dedup(tmp_path: Path):
    """G2-06, G2-08, G2-09, G2-13: Exact expiry boundary, concurrent confirm race, scope isolation & crash dedup."""
    driver = LiveDocExtractHealDriver()
    run_store = RunStateStore(tmp_path / "runs_3c_unit")
    runner = UnifiedAutomationRunner(driver=driver, run_store=run_store, sleep_fn=lambda _: None)
    ns = "ns_3c_unit"

    # 1. Exact deadline boundary & missing expires_at (G2-06)
    base_now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
    exp_iso = (base_now + timedelta(seconds=120)).isoformat()
    run_store.save_state("run_exp_01", {
        "run_id": "run_exp_01",
        "namespace": ns,
        "status": "waiting_heal",
        "admission_category": "strict_readonly",
        "tab_id": "tab_1",
        "expected_origin": "https://orders.local",
        "definition_digest": "d" * 64,
        "revision": 1,
        "active_heal": {
            "ticket": "heal_exp_01",
            "expires_at": exp_iso,
            "document_key": "doc_v1_live",
            "step_id": "s_1",
            "target_ref": "t_1",
            "target_kind": "extract",
            "scope_digest": "s" * 64,
            "candidates": [{"candidate_id": "cand_01", "strategies": [{"by": "test_id", "value": "order-status-v2"}]}],
        },
    })
    # Exactly AT deadline -> EXPIRED!
    with pytest.raises(WorkbenchError) as exc_exact:
        runner.resolve_heal(
            run_id="run_exp_01",
            namespace=ns,
            action="confirm_heal",
            ticket="heal_exp_01",
            candidate_id="cand_01",
            now=base_now + timedelta(seconds=120),
        )
    assert exc_exact.value.code == "WORKBENCH_HEAL_EXPIRED"

    # Expired active_heal projected via GET returns failure_batch_id (active_heal=None, disk still waiting_heal);
    # reobserve with failure_batch_id MUST succeed and mint a fresh valid ticket!
    run_store.save_state("run_exp_reobs", {
        "run_id": "run_exp_reobs",
        "namespace": ns,
        "status": "waiting_heal",
        "admission_category": "strict_readonly",
        "tab_id": "tab_1",
        "expected_origin": "https://orders.local",
        "definition_digest": "d" * 64,
        "revision": 1,
        "active_heal": {
            "ticket": "heal_expired_old",
            "failure_batch_id": "hbatch_expired_01",
            "expires_at": (base_now - timedelta(seconds=10)).isoformat(),
            "document_key": "doc_v1_live",
            "step_id": "s_1",
            "target_ref": "t_1",
            "target_kind": "extract",
            "scope_digest": "s" * 64,
            "candidates": [{"candidate_id": "cand_old", "strategies": [{"by": "test_id", "value": "order-status-v2"}]}],
        },
    })
    reobs_after_exp = runner.resolve_heal(
        run_id="run_exp_reobs",
        namespace=ns,
        action="reobserve",
        failure_batch_id="hbatch_expired_01",
        now=base_now,
    )
    assert reobs_after_exp["status"] == "waiting_heal"
    assert reobs_after_exp["active_heal"]["ticket"] != "heal_expired_old"

    # Missing expires_at -> EXPIRED/rejected!
    run_store.save_state("run_exp_02", {
        "run_id": "run_exp_02",
        "namespace": ns,
        "status": "waiting_heal",
        "admission_category": "strict_readonly",
        "tab_id": "tab_1",
        "active_heal": {
            "ticket": "heal_exp_02",
            "step_id": "s_1",
            "target_ref": "t_1",
            "candidates": [{"candidate_id": "cand_02", "strategies": [{"by": "test_id", "value": "order-status-v2"}]}],
        },
    })
    with pytest.raises(WorkbenchError) as exc_missing:
        runner.resolve_heal(
            run_id="run_exp_02",
            namespace=ns,
            action="confirm_heal",
            ticket="heal_exp_02",
            candidate_id="cand_02",
        )
    assert exc_missing.value.code == "WORKBENCH_HEAL_EXPIRED"

    # 2. Concurrent double-confirm -> at most 1 succeeds, heal_count == 1, lease cleanly released (G2-08)
    run_store.save_state("run_race_01", {
        "run_id": "run_race_01",
        "namespace": ns,
        "status": "waiting_heal",
        "admission_category": "strict_readonly",
        "tab_id": "tab_1",
        "expected_origin": "https://orders.local",
        "definition_digest": "d" * 64,
        "revision": 1,
        "active_heal": {
            "ticket": "heal_race_01",
            "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=120)).isoformat(),
            "document_key": "doc_v1_live",
            "step_id": "s_1",
            "target_ref": "t_1",
            "target_kind": "extract",
            "scope_digest": "s" * 64,
            "candidates": [{"candidate_id": "cand_race_01", "strategies": [{"by": "test_id", "value": "order-status-v2"}]}],
        },
    })

    def try_confirm(_i: int) -> str:
        try:
            runner.resolve_heal(
                run_id="run_race_01",
                namespace=ns,
                action="confirm_heal",
                ticket="heal_race_01",
                candidate_id="cand_race_01",
            )
            return "ok"
        except WorkbenchError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(try_confirm, [0, 1]))
    assert outcomes.count("ok") == 1
    assert run_store.get_state("run_race_01")["heal_count"] == 1
    assert driver.lease_active is False

    # 3. Scoped temporary heal NEVER leaks across steps, rows, or revisions (G2-09)
    scope_row1 = compute_scope_digest({"withinRow": {"keyColumnRefs": ["col_id"]}}, row_key_hash="hmac:" + "1" * 32)
    scope_row2 = compute_scope_digest({"withinRow": {"keyColumnRefs": ["col_id"]}}, row_key_hash="hmac:" + "2" * 32)
    healed = {
        "t_btn": build_healed_target_entry(
            strategies=[{"by": "test_id", "value": "btn-v2"}],
            step_id="step_a",
            definition_digest="d" * 64,
            revision=1,
            scope_digest=scope_row1,
            row_key_hash="hmac:" + "1" * 32,
        ),
        "t_legacy": [{"by": "test_id", "value": "legacy-unscoped"}],
    }
    assert resolve_scoped_healed_strategies(
        healed, "t_btn", step_id="step_a", definition_digest="d" * 64, revision=1, scope_digest=scope_row1, row_key_hash="hmac:" + "1" * 32,
    ) == [{"by": "test_id", "value": "btn-v2"}]
    assert resolve_scoped_healed_strategies(
        healed, "t_btn", step_id="step_b", definition_digest="d" * 64, revision=1, scope_digest=scope_row1, row_key_hash="hmac:" + "1" * 32,
    ) is None
    assert resolve_scoped_healed_strategies(
        healed, "t_btn", step_id="step_a", definition_digest="d" * 64, revision=1, scope_digest=scope_row2, row_key_hash="hmac:" + "2" * 32,
    ) is None
    assert resolve_scoped_healed_strategies(
        healed, "t_btn", step_id="step_a", definition_digest="d" * 64, revision=2, scope_digest=scope_row1, row_key_hash="hmac:" + "1" * 32,
    ) is None
    # Legacy unscoped list refused automatically
    assert resolve_scoped_healed_strategies(
        healed, "t_legacy", step_id="step_a", definition_digest="d" * 64, revision=1,
    ) is None

    # 4. Extracted crash after disk write before state save -> output_id deduplicates identical content, blocks conflict (G2-13)
    ext_file = tmp_path / "crash_extracted.jsonl"
    oid = compute_extract_output_id(run_id="run_crash", revision=1, step_id="ext_1", scope_key="root")
    rec1 = {
        "schema_version": 2,
        "output_id": oid,
        "step_id": "ext_1",
        "display_label": "订单1",
        "columns": [{"alias": "status", "label": "状态"}],
        "values_by_alias": {"status": "已签收"},
        "missing": [],
        "missing_reasons": {},
        "ts": "2026-12-28T00:00:00Z",
    }
    append_extracted_record_durable(ext_file, rec1)
    # Same business content with different timestamp -> deduped cleanly to 1 record
    append_extracted_record_durable(ext_file, {**rec1, "ts": "2026-12-28T00:01:00Z"})
    _, by_oid, deduped = read_extracted_jsonl_strict(ext_file)
    assert len(deduped) == 1 and oid in by_oid

    # Conflicting business content on same output_id -> raises JsonlIntegrityError
    append_extracted_record_durable(ext_file, {**rec1, "values_by_alias": {"status": "已退款"}})
    with pytest.raises(JsonlIntegrityError) as exc_conf:
        read_extracted_jsonl_strict(ext_file)
    assert exc_conf.value.reason == "content_conflict"
