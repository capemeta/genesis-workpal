"""Round 2A acceptance & regression tests: G5-17, G2-26 (isolation), §2.4 revision/trial/token binding."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from typing import Any

from urllib.parse import urlparse

from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_automation import router as automation_router
from jiuwenswarm.genesis_automation.run_state import RunStateStore, is_workbench_automation_run
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_dataset import AutomationDatasetStore
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    _build_lock,
    digest,
    fingerprint,
)
from jiuwenswarm.genesis_workbench.automation_runner import (
    RowLedger,
    UnifiedAutomationRunner,
    build_readonly_write_contract,
    project_run_receipt,
)
from jiuwenswarm.genesis_workbench.automation_safety import (
    ConfirmationTokenStore,
    TrialEvidenceStore,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.skills_recorder import (
    RecordedControlHint,
    SaveTeaching,
    TeachingStep,
)
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore


def _binding(owner: str = "operator-2a", app_id: str = "app_orders") -> dict[str, Any]:
    return {
        "owner": owner,
        "app_id": app_id,
        "agent_id": "default-general",
        "mode": "guided_auto",
        "policy_digest": "a" * 64,
    }


def _make_readonly_wait_doc(namespace: str) -> dict[str, Any]:
    definition = {
        "schema_version": 2,
        "kind": "workbench_automation_flow",
        "purpose": "automation",
        "recording_contract": 2,
        "app_ref": "app_orders",
        "inputs": {},
        "policy": {"risk_tier": "readonly", "max_pages": 1, "max_rows": 10},
        "steps": [
            {
                "id": "wait_ready",
                "op": "browser.wait_for",
                "target_ref": "t_box",
                "until": "visible",
                "timeout_ms": 300,
            },
        ],
    }
    catalog = {
        "app_id": "app_orders",
        "entry_page": {"path_prefix": "/orders"},
        "input_meta": {},
        "step_labels": {"wait_ready": "等待列表加载"},
        "columns": {},
        "targets": {
            "t_box": {
                "label": "列表容器",
                "cardinality": "one",
                "frame_chain": [],
                "strategies": [{"by": "id", "value": "orders-table"}],
            },
        },
        "review_items": [],
    }
    lock = _build_lock(definition, catalog)
    return {
        "revision": {
            "flow_ref": {
                "namespace": namespace,
                "task_id": "task_ro_wait",
                "revision": 1,
                "definition_digest": fingerprint(definition, lock),
            },
            "definition": definition,
            "lock": lock,
        },
        "catalog": catalog,
        "name": "严格只读等待流程",
    }


def _make_write_dataset_doc(store: DraftStore, ds_meta: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    controls = {
        "c_1_1": RecordedControlHint(tag="input", role="textbox", labelText="订单号", testId="in-order"),
        "c_1_2": RecordedControlHint(tag="button", role="button", accessibleName="提交", textExact="提交", testId="btn-sub"),
    }
    saved = store.save_teaching(
        SaveTeaching(
            scope=store.namespace,
            name="订单提交",
            app_id="app_orders",
            agent_id="default-general",
            mode="guided_auto",
            read_only=False,
            version=3,
            page_path="/orders",
            controls=controls,
            steps=[
                TeachingStep(kind="input", frame=1, frame_origin="main", control=1, control_ref="c_1_1"),
                TeachingStep(kind="click", frame=1, frame_origin="main", control=2, control_ref="c_1_2"),
            ],
            gaps=[],
        ),
    )
    r1 = store.compile_teaching_note(saved["draft_id"], app_id="app_orders")
    r2 = store.revise_automation_draft(
        r1["draft_id"],
        AutomationRevisionRequest(
            app_id="app_orders",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version=r1["edit_version"],
            action="upgrade_dataset_batch",
            payload={
                "dataset_id": ds_meta["dataset_id"],
                "dataset_filename": ds_meta["filename"],
                "field_mapping": {"step_1": "order_no"},
                "key_header": "order_no",
            },
        ),
    )
    doc, _, _ = store.load_automation_document(r2["draft_id"])
    return r2, doc


class _FakeDriver:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def set_mask(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    def exec_step(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(payload)
        if payload.get("op") == "browser.wait_for":
            return {"ok": True, "observed": {"state": "visible", "matchCount": 1}}
        return {"ok": True, "observed": {"dispatch": "dispatched"}}


def _wire_write_runner(
    tmp_path: Path,
    binding: dict[str, Any],
    namespace: str,
    doc: dict[str, Any],
    ds_store: AutomationDatasetStore,
    driver: _FakeDriver,
) -> UnifiedAutomationRunner:
    runner = UnifiedAutomationRunner(
        driver=driver,
        run_store=RunStateStore(tmp_path / "runs"),
        evidence_store=TrialEvidenceStore(tmp_path, namespace),
        dataset_store=ds_store,
    )
    runner.application_binding = binding
    runner.token_store = ConfirmationTokenStore(tmp_path, namespace)
    def_digest = doc["revision"]["flow_ref"]["definition_digest"]
    loop = doc["revision"]["definition"]["steps"][0]
    for s in loop["body"]:
        if s["op"] == "browser.fill":
            runner.field_rules[(namespace, "https://erp.example.local", def_digest, s["id"])] = {"effect": "local"}
    runner.write_contracts[(binding["owner"], binding["app_id"], "https://erp.example.local", def_digest)] = (
        build_readonly_write_contract(
            action="submit_order",
            query_record=lambda req: {
                "business_id": (req.get("row") or {}).get("key"),
                "state": "SUBMITTED" if req.get("phase") == "after" else "READY",
                "version": "v2" if req.get("phase") == "after" else "v1",
                "proof": "proof_ok",
            },
            ready_states=frozenset({"READY"}),
            target_states=frozenset({"SUBMITTED"}),
        )
    )
    return runner


# ---------------------------------------------------------------------------
# §2.4: Same definition_digest with different draft_id / revision MUST NOT share trial evidence or confirmation tokens
# ---------------------------------------------------------------------------

def test_2a_same_digest_different_revision_cannot_share_trial_or_token_while_dedup_persists(tmp_path: Path):
    binding = _binding()
    store = DraftStore(tmp_path, binding)
    ds_store = AutomationDatasetStore(tmp_path, store.namespace)
    ds_meta = ds_store.save_bytes(filename="orders.csv", raw_bytes=b"order_no\nPO-1\n")
    r2_view, doc_r6 = _make_write_dataset_doc(store, ds_meta)

    # Simulate r6 and r9 having IDENTICAL definition_digest but distinct revision & draft_id
    doc_r6["revision"]["flow_ref"]["revision"] = 6
    draft_r6 = "wbd_" + "6" * 64
    doc_r9 = json.loads(json.dumps(doc_r6))
    doc_r9["revision"]["flow_ref"]["revision"] = 9
    draft_r9 = "wbd_" + "9" * 64
    assert doc_r6["revision"]["flow_ref"]["definition_digest"] == doc_r9["revision"]["flow_ref"]["definition_digest"]

    driver = _FakeDriver()
    runner = _wire_write_runner(tmp_path, binding, store.namespace, doc_r6, ds_store, driver)

    # 1. Record dry_run trial evidence ONLY for r6
    dry_res = runner.execute(
        document=doc_r6,
        namespace=store.namespace,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        execution_mode="dry_run",
        dataset_id=ds_meta["dataset_id"],
        draft_id=draft_r6,
    )
    assert dry_res["status"] == "completed"

    # 2. Preflighting r9 (same digest, different draft_id/revision) MUST fail with WORKBENCH_TRIAL_EVIDENCE_REQUIRED!
    with pytest.raises(WorkbenchError) as exc_trial:
        runner.preflight(
            document=doc_r9,
            namespace=store.namespace,
            tab_id="tab_1",
            expected_origin="https://erp.example.local",
            execution_mode="execute",
            sample_limit=3,
            dataset_id=ds_meta["dataset_id"],
            draft_id=draft_r9,
        )
    assert exc_trial.value.code == "WORKBENCH_TRIAL_EVIDENCE_REQUIRED"

    # 3. Preflighting r6 succeeds and issues a token bound to r6
    pf_r6 = runner.preflight(
        document=doc_r6,
        namespace=store.namespace,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        execution_mode="execute",
        sample_limit=3,
        dataset_id=ds_meta["dataset_id"],
        draft_id=draft_r6,
    )
    token_r6 = pf_r6["confirmation_token"]

    # Attempting to execute r9 with r6's confirmation token MUST be rejected!
    with pytest.raises(WorkbenchError) as exc_tok:
        runner.execute(
            document=doc_r9,
            namespace=store.namespace,
            tab_id="tab_1",
            expected_origin="https://erp.example.local",
            execution_mode="execute",
            sample_limit=3,
            dataset_id=ds_meta["dataset_id"],
            confirmation_token=token_r6,
            request_id="req_cross_rev_1",
            draft_id=draft_r9,
        )
    assert exc_tok.value.status == 403

    # 4. Record independent trial for r9; meanwhile inject an unresolved unknown_outcome from r6 -> r9 preflight STILL blocked!
    runner.execute(
        document=doc_r9,
        namespace=store.namespace,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        execution_mode="dry_run",
        dataset_id=ds_meta["dataset_id"],
        draft_id=draft_r9,
    )
    # Create an unresolved write run from r6 for PO-1
    ident_hash = digest([binding["owner"], binding["app_id"]])
    runner.run_store.create_run(
        skill_slug=doc_r6["revision"]["flow_ref"]["task_id"],
        run_id="run_r6_pending01",
        execution_context={
            "run_kind": "workbench_automation",
            "namespace": store.namespace,
            "identity": ident_hash,
            "execution_mode": "execute",
            "revision": 6,
            "draft_id": draft_r6,
            "definition_digest": doc_r6["revision"]["flow_ref"]["definition_digest"],
            "write_manifest": {
                "identity": ident_hash,
                "step_id": doc_r6["revision"]["definition"]["steps"][0]["id"],
                "action": "submit_order",
                "approved": [pf_r6["approved_keys"][0]],
                "keys": {pf_r6["approved_keys"][0]: {"object": "obj_po1", "value": "val_po1"}},
                "prior": {},
            },
        },
    )
    ledger = RowLedger(runner.run_store._resolve_run_dir("run_r6_pending01") / "ledger.jsonl")
    ledger.append({
        "step_id": doc_r6["revision"]["definition"]["steps"][0]["id"],
        "row_key_hash": pf_r6["approved_keys"][0],
        "phase": "final",
        "outcome": "unknown_outcome",
    })
    with pytest.raises(WorkbenchError) as exc_dedup:
        runner.preflight(
            document=doc_r9,
            namespace=store.namespace,
            tab_id="tab_1",
            expected_origin="https://erp.example.local",
            execution_mode="execute",
            sample_limit=3,
            dataset_id=ds_meta["dataset_id"],
            draft_id=draft_r9,
        )
    assert exc_dedup.value.code == "WORKBENCH_RESUME_MISMATCH"


# ---------------------------------------------------------------------------
# G5-17: Strict readonly execute does NOT block subsequent write preflight; legacy interactive without manifest STILL blocks
# ---------------------------------------------------------------------------

def test_g5_17_strict_readonly_history_excluded_while_legacy_missing_manifest_blocks(tmp_path: Path):
    binding = _binding()
    store = DraftStore(tmp_path, binding)
    ds_store = AutomationDatasetStore(tmp_path, store.namespace)
    ds_meta = ds_store.save_bytes(filename="orders.csv", raw_bytes=b"order_no\nPO-1\n")
    r2_view, write_doc = _make_write_dataset_doc(store, ds_meta)
    ro_doc = _make_readonly_wait_doc(store.namespace)

    driver = _FakeDriver()
    runner = _wire_write_runner(tmp_path, binding, store.namespace, write_doc, ds_store, driver)

    # 1. Execute strict readonly flow in execute mode (no write_manifest)
    ro_res = runner.execute(
        document=ro_doc,
        namespace=store.namespace,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        execution_mode="execute",
    )
    assert ro_res["status"] == "completed"
    ro_state = runner.run_store.get_state(ro_res["run_id"])
    assert ro_state["admission_category"] == "strict_readonly"
    assert ro_state["run_kind"] == "workbench_automation"

    # 2. Record dry_run trial for write_doc, then preflight write_doc -> MUST SUCCEED despite prior strict_readonly execute!
    runner.execute(
        document=write_doc,
        namespace=store.namespace,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        execution_mode="dry_run",
        dataset_id=ds_meta["dataset_id"],
        draft_id=r2_view["draft_id"],
    )
    pf_ok = runner.preflight(
        document=write_doc,
        namespace=store.namespace,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        execution_mode="execute",
        sample_limit=3,
        dataset_id=ds_meta["dataset_id"],
        draft_id=r2_view["draft_id"],
    )
    assert pf_ok["confirmation_token"].startswith("wbc_")

    # 3. Control: legacy interactive run without write_manifest and without strict_readonly MUST STILL BLOCK!
    runner.run_store.create_run(
        skill_slug="legacy_interactive",
        run_id="run_legacy_nomf",
        execution_context={
            "namespace": store.namespace,
            "execution_mode": "execute",
            "status": "completed",
        },
    )
    with pytest.raises(WorkbenchError) as exc_legacy:
        runner.preflight(
            document=write_doc,
            namespace=store.namespace,
            tab_id="tab_1",
            expected_origin="https://erp.example.local",
            execution_mode="execute",
            sample_limit=3,
            dataset_id=ds_meta["dataset_id"],
            draft_id=r2_view["draft_id"],
        )
    assert exc_legacy.value.code == "WORKBENCH_RESUME_MISMATCH"


# ---------------------------------------------------------------------------
# G2-26 (Isolation): Generic automation router excludes Workbench runs; projections separate operator card vs summary
# ---------------------------------------------------------------------------

def test_g2_26_private_run_isolation_generic_router_and_projections(tmp_path: Path, monkeypatch):
    run_store = RunStateStore(tmp_path / "runs")
    ns = "c" * 64

    # 1. Normal non-workbench skill run
    run_store.create_run(skill_slug="regular_skill", run_id="run_regular001")

    # 2. New Workbench run (with run_kind + private active_heal strategies + write_manifest + healed_targets)
    wb_state = run_store.create_run(
        skill_slug="task_wb_1",
        run_id="run_wbnew00001",
        execution_context={
            "run_kind": "workbench_automation",
            "namespace": ns,
            "execution_mode": "execute",
            "status": "waiting_heal",
            "stop_reason": "HEAL_SUGGESTED",
            "healed_targets": {"t_btn": [{"by": "id", "value": "secret-sel"}]},
            "write_manifest": {"approved": ["k1"], "prior": {}, "keys": {"k1": {"object": "o", "value": "v"}}},
            "active_heal": {
                "ticket": "heal_tok_secret_123",
                "target_ref": "t_btn",
                "target_label": "提交按钮",
                "expires_at": "2099-01-01T00:00:00+00:00",
                "candidates": [
                    {
                        "candidate_id": "cand_1",
                        "label": "确认提交",
                        "role": "button",
                        "strategies": [{"by": "test_id", "value": "private-btn-v2"}],
                    },
                ],
            },
        },
    )

    # 3. Legacy Workbench run (no run_kind, but has namespace + definition_digest)
    legacy_wb_state = run_store.create_run(
        skill_slug="task_wb_old",
        run_id="run_wbold00001",
        execution_context={
            "namespace": ns,
            "definition_digest": "d" * 64,
            "execution_mode": "dry_run",
        },
    )

    assert is_workbench_automation_run(wb_state) is True
    assert is_workbench_automation_run(legacy_wb_state) is True
    assert is_workbench_automation_run(run_store.get_state("run_regular001")) is False

    # Generic router list MUST exclude both new and legacy Workbench runs; detail MUST refuse with 403
    monkeypatch.setattr(automation_router, "_default_run_store", lambda: run_store, raising=False)
    responses: list[tuple[int, dict[str, Any]]] = []
    monkeypatch.setattr(automation_router, "_write_json", lambda _h, status, payload: responses.append((status, payload)))

    class _FakeHandler:
        command = "GET"
        headers = {}

    handled = automation_router.dispatch_genesis_automation_request(
        _FakeHandler(), urlparse("/api/genesis/automation/runs"), skills_dir=tmp_path, run_store=run_store,
    )
    assert handled is True
    status_list, body_list = responses[-1]
    assert status_list == 200
    listed_ids = [r["run_id"] for r in body_list["runs"]]
    assert "run_regular001" in listed_ids
    assert "run_wbnew00001" not in listed_ids
    assert "run_wbold00001" not in listed_ids

    # Generic detail for new and legacy Workbench runs MUST refuse (403 WORKBENCH_RUNTIME_REQUIRED)
    for blocked_id in ("run_wbnew00001", "run_wbold00001"):
        handled_det = automation_router.dispatch_genesis_automation_request(
            _FakeHandler(),
            urlparse(f"/api/genesis/automation/runs/{blocked_id}"),
            skills_dir=tmp_path,
            run_store=run_store,
        )
        assert handled_det is True
        st_det, body_det = responses[-1]
        assert st_det == 403
        assert body_det["error"]["code"] == "WORKBENCH_RUNTIME_REQUIRED"
        assert "strategies" not in json.dumps(body_det)
        assert "heal_tok_secret_123" not in json.dumps(body_det)

    # Projections: operator_card strips private strategies; summary strips both strategies and ticket
    ledger = RowLedger(run_store._resolve_run_dir("run_wbnew00001") / "ledger.jsonl", recover_dangling=False)
    op_view = project_run_receipt("run_wbnew00001", wb_state, ledger, audience="operator_card")
    assert op_view["active_heal"]["ticket"] == "heal_tok_secret_123"
    assert "strategies" not in op_view["active_heal"]["candidates"][0]
    assert "write_manifest" not in op_view
    assert "healed_targets" not in op_view

    sum_view = project_run_receipt("run_wbnew00001", wb_state, ledger, audience="summary")
    assert sum_view["active_heal"] is None
    assert sum_view["has_active_heal"] is True
    assert "heal_tok_secret_123" not in json.dumps(sum_view)
    assert "private-btn-v2" not in json.dumps(sum_view)


@pytest.mark.asyncio
async def test_g2_26_dedicated_workbench_run_detail_get_route_and_cross_account_block(tmp_path: Path, monkeypatch):
    owner_box = {"owner": "owner-alpha"}
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: owner_box["owner"])
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {"app_orders": ["https://erp.example.local"]})

    from jiuwenswarm.genesis_auth import dev_server

    assert dev_server._RUNTIME_ROUTES["GET"].fullmatch("task-drafts/automation/runs/run_httpwb001")
    run_store = RunStateStore(tmp_path / "runs_http")
    monkeypatch.setattr(runtime_bridge, "UnifiedAutomationRunner", lambda *a, **k: UnifiedAutomationRunner(run_store=run_store))
    bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", bridge)
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)

    ctx = {"app_id": "app_orders", "agent_id": "default-general", "mode": "guided_auto"}
    api = "/api/v1/genesis/workbench"
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:5173") as client:
        dir_resp = await client.get(f"{api}/task-drafts", params=ctx)
        assert dir_resp.status_code == 200
        ns = dir_resp.json()["scope"]

        run_store.create_run(
            skill_slug="task_http_wb",
            run_id="run_httpwb001",
            execution_context={
                "run_kind": "workbench_automation",
                "namespace": ns,
                "execution_mode": "execute",
                "status": "waiting_heal",
                "active_heal": {
                    "ticket": "heal_http_tok_1",
                    "expires_at": "2099-01-01T00:00:00+00:00",
                    "target_ref": "t_btn",
                    "target_label": "保存按钮",
                    "candidates": [
                        {"candidate_id": "c1", "label": "保存", "role": "button", "strategies": [{"by": "id", "value": "secret_id"}]},
                    ],
                },
            },
        )

        # Same owner gets sanitized operator_card (no private strategies, Cache-Control: no-store)
        ok_resp = await client.get(f"{api}/task-drafts/automation/runs/run_httpwb001", params=ctx)
        assert ok_resp.status_code == 200, ok_resp.text
        assert ok_resp.headers.get("cache-control") == "no-store"
        body = ok_resp.json()
        assert body["active_heal"]["ticket"] == "heal_http_tok_1"
        assert "strategies" not in body["active_heal"]["candidates"][0]
        assert "secret_id" not in ok_resp.text

        # Different owner is rejected with 403
        owner_box["owner"] = "owner-beta"
        denied = await client.get(f"{api}/task-drafts/automation/runs/run_httpwb001", params=ctx)
        assert denied.status_code == 403
