"""Round 1A acceptance & regression tests: G5-01, G5-05..07, G5-09..11 (scenarios 10 & 11)."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.automation_dataset import (
    AutomationDatasetStore,
    parse_tabular_bytes,
)
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    FlowError,
    apply_automation_revision,
)
from jiuwenswarm.genesis_workbench.automation_runner import (
    UnifiedAutomationRunner,
    build_readonly_write_contract,
)
from jiuwenswarm.genesis_workbench.automation_safety import ConfirmationTokenStore
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.skills_recorder import (
    RecordedControlHint,
    SaveTeaching,
    TeachingStep,
)
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore


def _binding(owner: str = "operator-1a", app_id: str = "app_orders") -> dict[str, Any]:
    return {
        "owner": owner,
        "app_id": app_id,
        "agent_id": "default-general",
        "mode": "guided_auto",
        "policy_digest": "a" * 64,
    }


def _three_step_controls() -> dict[str, RecordedControlHint]:
    return {
        "c_1_1": RecordedControlHint(
            tag="input",
            role="textbox",
            labelText="订单编号",
            testId="input-order-no",
        ),
        "c_1_2": RecordedControlHint(
            tag="input",
            role="textbox",
            labelText="备注",
            testId="input-remark",
        ),
        "c_1_3": RecordedControlHint(
            tag="input",
            role="textbox",
            labelText="金额",
            testId="input-amount",
        ),
        "c_1_4": RecordedControlHint(
            tag="button",
            role="button",
            accessibleName="提交",
            textExact="提交",
            testId="btn-submit",
        ),
    }


def _save_three_step_teaching(store: DraftStore, *, name: str = "批量录入订单", with_submit: bool = False) -> dict[str, Any]:
    steps = [
        TeachingStep(kind="input", frame=1, frame_origin="main", control=1, control_ref="c_1_1"),
        TeachingStep(kind="input", frame=1, frame_origin="main", control=2, control_ref="c_1_2"),
        TeachingStep(kind="input", frame=1, frame_origin="main", control=3, control_ref="c_1_3"),
    ]
    if with_submit:
        steps.append(TeachingStep(kind="click", frame=1, frame_origin="main", control=4, control_ref="c_1_4"))
    req = SaveTeaching(
        scope=store.namespace,
        name=name,
        app_id="app_orders",
        agent_id="default-general",
        mode="guided_auto",
        read_only=False,
        version=3,
        page_path="/orders/new",
        controls=_three_step_controls(),
        steps=steps,
        gaps=[],
    )
    return store.save_teaching(req)


def _make_xlsx_bytes(headers: list[Any], rows: list[list[Any]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# G5-01 & G5-11: Teaching note preservation & same-name recompile protection
# ---------------------------------------------------------------------------

def test_g5_01_and_g5_11_teaching_preserved_and_recompile_conflict_protection(tmp_path: Path):
    store = DraftStore(tmp_path, _binding())
    saved_note = _save_three_step_teaching(store, name="录入订单")
    note_id = saved_note["draft_id"]
    note_path = store.root / f"{note_id}.note"
    original_note_bytes = note_path.read_bytes()

    # 1. Initial compile produces r1 with 3 steps and source_teaching_id
    r1 = store.compile_teaching_note(note_id, app_id="app_orders", compile_mode="direct")
    assert r1["flow_ref"]["revision"] == 1
    assert len(r1["definition"]["steps"]) == 3
    assert r1["catalog"]["source_teaching_id"] == note_id
    assert len(r1["summary"]["teaching"]["steps"]) == 3

    # 2. Idempotent repeat compile BEFORE any edit returns existing r1 without creating a new version
    r1_repeat = store.compile_teaching_note(note_id, app_id="app_orders", compile_mode="direct")
    assert r1_repeat["draft_id"] == r1["draft_id"]
    assert r1_repeat["edit_version"] == r1["edit_version"]

    # 3. Remove step 2 (备注) -> produces r2; original teaching note & r1 remain intact
    step_ids_r1 = [s["id"] for s in r1["definition"]["steps"]]
    r2 = store.revise_automation_draft(
        r1["draft_id"],
        AutomationRevisionRequest(
            app_id="app_orders",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version=r1["edit_version"],
            action="delete_step",
            payload={"step_id": step_ids_r1[1]},
        ),
    )
    assert r2["flow_ref"]["revision"] == 2
    assert [s["id"] for s in r2["definition"]["steps"]] == [step_ids_r1[0], step_ids_r1[2]]
    assert r2["catalog"]["source_teaching_id"] == note_id
    assert len(r2["summary"]["teaching"]["steps"]) == 3
    assert note_path.read_bytes() == original_note_bytes
    # r1 document file still preserved on disk
    assert (store.root / f"{r1['draft_id']}.json").is_file()

    # 4. Same-name recompile of the same teaching note MUST NOT roll head.current back to r1!
    with pytest.raises(WorkbenchError) as exc_conflict:
        store.compile_teaching_note(note_id, app_id="app_orders", name="录入订单", compile_mode="direct")
    assert exc_conflict.value.status == 409
    assert exc_conflict.value.code == "WORKBENCH_COMPILE_NAME_CONFLICT"

    # Head still points to r2
    head_after = store.head(r2["flow_ref"]["task_id"])
    assert head_after["current"] == r2["draft_id"]
    assert note_path.read_bytes() == original_note_bytes

    # 5. Compiling under a distinct new name succeeds as a separate task without touching r2
    r_new = store.compile_teaching_note(note_id, app_id="app_orders", name="录入订单-副本", compile_mode="direct")
    assert r_new["flow_ref"]["task_id"] != r2["flow_ref"]["task_id"]
    assert r_new["flow_ref"]["revision"] == 1
    assert len(r_new["definition"]["steps"]) == 3
    assert store.head(r2["flow_ref"]["task_id"])["current"] == r2["draft_id"]


# ---------------------------------------------------------------------------
# G5-05 & G5-06: CSV/XLSX lossless duplicate headers & minimal column identity
# ---------------------------------------------------------------------------

def test_g5_05_and_g5_06_csv_xlsx_duplicate_headers_lossless_and_column_identity(tmp_path: Path):
    ns = "1" * 64
    store = AutomationDatasetStore(tmp_path, ns)

    # 1. CSV: amount, amount, amount_2 -> 10, 20, 30 must ALL survive save + reload
    csv_bytes = "amount,amount,amount_2\n10,20,30\n".encode("utf-8")
    csv_meta = store.save_bytes(filename="dup.csv", raw_bytes=csv_bytes)
    assert len(csv_meta["headers"]) == 3
    assert len(set(csv_meta["headers"])) == 3
    csv_rows = [row for _, row in store.iter_rows(csv_meta["dataset_id"])]
    assert len(csv_rows) == 1
    assert [csv_rows[0][h] for h in csv_meta["headers"]] == ["10", "20", "30"]
    assert len(csv_meta["columns"]) == 3
    assert [c["source_index"] for c in csv_meta["columns"]] == [1, 2, 3]
    assert [c["col_letter"] for c in csv_meta["columns"]] == ["A", "B", "C"]
    assert csv_meta["columns"][0]["duplicate_header"] is True
    assert csv_meta["columns"][1]["duplicate_header"] is True
    assert csv_meta["columns"][2]["duplicate_header"] is False
    assert csv_meta["columns_digest"]
    assert csv_meta["rows_sha256"]

    # 2. XLSX: amount, amount, amount_2 -> 10, 20, 30 must ALL survive save + reload
    xlsx_bytes = _make_xlsx_bytes(["amount", "amount", "amount_2"], [[10, 20, 30]])
    xlsx_meta = store.save_bytes(filename="dup.xlsx", raw_bytes=xlsx_bytes)
    assert len(xlsx_meta["headers"]) == 3
    assert len(set(xlsx_meta["headers"])) == 3
    xlsx_rows = [row for _, row in store.iter_rows(xlsx_meta["dataset_id"])]
    assert [xlsx_rows[0][h] for h in xlsx_meta["headers"]] == ["10", "20", "30"]
    assert [c["col_letter"] for c in xlsx_meta["columns"]] == ["A", "B", "C"]

    # 3. Empty headers & 64-char truncation collision remain unique & <= 64 chars
    long_base = "A" * 64
    trunc_csv = f"{long_base},{long_base},,{long_base[:62]}_2\nv1,v2,v3,v4\n".encode("utf-8")
    h_trunc, r_trunc, _ = parse_tabular_bytes(filename="trunc.csv", raw_bytes=trunc_csv)
    assert len(h_trunc) == 4
    assert len(set(h_trunc)) == 4
    assert all(1 <= len(h) <= 64 for h in h_trunc)
    assert [r_trunc[0][h] for h in h_trunc] == ["v1", "v2", "v3", "v4"]

    # 4. Wide data row with non-empty cell beyond header width is rejected (no silent column drop)
    wide_csv = "a,b\n1,2,EXTRA_NON_EMPTY\n".encode("utf-8")
    with pytest.raises(WorkbenchError) as exc_wide:
        parse_tabular_bytes(filename="wide.csv", raw_bytes=wide_csv)
    assert exc_wide.value.code == "WORKBENCH_DATASET_TOO_WIDE"

    # 5. Exceeding MAX_DATASET_COLUMNS (80) with non-empty columns is rejected
    over_80 = ",".join(f"c{i}" for i in range(81)) + "\n" + ",".join("1" for _ in range(81)) + "\n"
    with pytest.raises(WorkbenchError) as exc_cols:
        parse_tabular_bytes(filename="over80.csv", raw_bytes=over_80.encode("utf-8"))
    assert exc_cols.value.code == "WORKBENCH_DATASET_TOO_WIDE"

    # 6. Legacy corrupted meta with duplicate headers is rejected on read
    legacy_id = csv_meta["dataset_id"]
    meta_path = store._meta_path(legacy_id)
    tampered = json.loads(meta_path.read_text(encoding="utf-8"))
    tampered["headers"] = ["amount", "amount_2", "amount_2"]
    meta_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(WorkbenchError) as exc_legacy:
        store.get_meta(legacy_id)
    assert exc_legacy.value.code == "WORKBENCH_DATASET_INVALID"


# ---------------------------------------------------------------------------
# G5-07: Server refuses missing/blank/duplicate business keys (0 formal writes)
# ---------------------------------------------------------------------------

def test_g5_07_server_rejects_missing_or_duplicate_business_key_zero_writes(tmp_path: Path):
    binding = _binding()
    store = DraftStore(tmp_path, binding)
    ds_store = AutomationDatasetStore(tmp_path, store.namespace)

    # Dataset with duplicate business key -> _batch_rows must reject with 0 writes
    dup_key_csv = "order_no,amount\nPO-1,10\nPO-1,20\n".encode("utf-8")
    ds_meta = ds_store.save_bytes(filename="dup_key.csv", raw_bytes=dup_key_csv)

    saved_note = _save_three_step_teaching(store, name="键校验测试", with_submit=True)
    r1 = store.compile_teaching_note(saved_note["draft_id"], app_id="app_orders")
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
                "field_mapping": {"step_1": "order_no", "step_3": "amount"},
                "key_header": "order_no",
            },
        ),
    )
    doc, _, _ = store.load_automation_document(r2["draft_id"])
    dispatched: list[dict[str, Any]] = []

    class _NoopDriver:
        def exec_step(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            dispatched.append(payload)
            return {"ok": True}

    runner = UnifiedAutomationRunner(
        driver=_NoopDriver(),
        run_store=RunStateStore(tmp_path / "runs"),
        dataset_store=ds_store,
    )
    runner.application_binding = binding
    runner.token_store = ConfirmationTokenStore(tmp_path / "tokens", store.namespace)
    def_digest = doc["revision"]["flow_ref"]["definition_digest"]
    loop = doc["revision"]["definition"]["steps"][0]
    for s in loop["body"]:
        if s["op"] == "browser.fill":
            runner.field_rules[(store.namespace, "https://erp.example.local", def_digest, s["id"])] = {"effect": "local"}
    runner.write_contracts[(binding["owner"], binding["app_id"], "https://erp.example.local", def_digest)] = (
        build_readonly_write_contract(
            action="submit_order",
            query_record=lambda req: {"business_id": (req.get("row") or {}).get("key"), "state": "READY", "version": "1", "proof": "p1"},
            ready_states=frozenset({"READY"}),
            target_states=frozenset({"SUBMITTED"}),
        )
    )
    with pytest.raises(WorkbenchError) as exc_key:
        runner.preflight(
            document=doc,
            namespace=store.namespace,
            tab_id="tab_1",
            expected_origin="https://erp.example.local",
            execution_mode="execute",
            sample_limit=3,
            dataset_id=ds_meta["dataset_id"],
            inputs={"arg_2": "fixed_note"},
        )
    assert exc_key.value.code == "WORKBENCH_DRAFT_INVALID"
    assert dispatched == []


# ---------------------------------------------------------------------------
# G5-09 & G5-10: Contiguous grouping validation, preview_only, and write boundary
# ---------------------------------------------------------------------------

def test_g5_09_and_g5_10_contiguous_grouping_preview_and_partial_loop_write_gate(tmp_path: Path):
    binding = _binding()
    store = DraftStore(tmp_path, binding)
    ds_store = AutomationDatasetStore(tmp_path, store.namespace)
    ds_meta = ds_store.save_bytes(
        filename="orders.csv",
        raw_bytes="order_no,note,amount\nPO-1,n1,100\n".encode("utf-8"),
    )

    saved_note = _save_three_step_teaching(store, name="编组测试", with_submit=True)
    r1 = store.compile_teaching_note(saved_note["draft_id"], app_id="app_orders")
    doc_r1, _, _ = store.load_automation_document(r1["draft_id"])
    s1, s2, s3, s4 = [s["id"] for s in r1["definition"]["steps"]]

    for action, extra_payload in [
        ("upgrade_batch", {"key_header": "单号", "pagination_mode": "current_page"}),
        (
            "upgrade_dataset_batch",
            {
                "dataset_id": ds_meta["dataset_id"],
                "dataset_filename": "orders.csv",
                "field_mapping": {s2: "note", s3: "amount"},
                "key_header": "order_no",
            },
        ),
    ]:
        # Non-contiguous [s1, s3] MUST reject without pulling s2 in
        with pytest.raises(FlowError) as exc_nc:
            apply_automation_revision(
                doc_r1,
                AutomationRevisionRequest(
                    app_id="app_orders",
                    agent_id="default-general",
                    mode="guided_auto",
                    expected_edit_version=r1["edit_version"],
                    action=action,
                    payload={**extra_payload, "step_ids": [s1, s3]},
                ),
                store.namespace,
            )
        assert exc_nc.value.reason == "non_contiguous_step_selection"

        # Explicit empty [] MUST NOT fall back to select-all
        with pytest.raises(FlowError) as exc_empty:
            apply_automation_revision(
                doc_r1,
                AutomationRevisionRequest(
                    app_id="app_orders",
                    agent_id="default-general",
                    mode="guided_auto",
                    expected_edit_version=r1["edit_version"],
                    action=action,
                    payload={**extra_payload, "step_ids": []},
                ),
                store.namespace,
            )
        assert exc_empty.value.reason == "empty_step_selection"

        # Duplicate IDs rejected
        with pytest.raises(FlowError) as exc_dup:
            apply_automation_revision(
                doc_r1,
                AutomationRevisionRequest(
                    app_id="app_orders",
                    agent_id="default-general",
                    mode="guided_auto",
                    expected_edit_version=r1["edit_version"],
                    action=action,
                    payload={**extra_payload, "step_ids": [s1, s1]},
                ),
                store.namespace,
            )
        assert exc_dup.value.reason == "duplicate_step_selection"

        # Unknown step ID rejected
        with pytest.raises(FlowError) as exc_unk:
            apply_automation_revision(
                doc_r1,
                AutomationRevisionRequest(
                    app_id="app_orders",
                    agent_id="default-general",
                    mode="guided_auto",
                    expected_edit_version=r1["edit_version"],
                    action=action,
                    payload={**extra_payload, "step_ids": [s1, "step_unknown"]},
                ),
                store.namespace,
            )
        assert exc_unk.value.reason == "invalid_step_selection"

    # Head still untouched after all rejected attempts
    assert store.head(r1["flow_ref"]["task_id"])["current"] == r1["draft_id"]

    # G5-10: preview_only=True with contiguous partial range [s2, s3] does NOT persist to disk
    preview = store.revise_automation_draft(
        r1["draft_id"],
        AutomationRevisionRequest(
            app_id="app_orders",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version=r1["edit_version"],
            action="upgrade_dataset_batch",
            preview_only=True,
            payload={
                "step_ids": [s2, s3],
                "dataset_id": ds_meta["dataset_id"],
                "dataset_filename": "orders.csv",
                "field_mapping": {s2: "note", s3: "amount"},
                "key_header": "order_no",
            },
        ),
    )
    assert preview["preview_only"] is True
    assert preview["loop_step_ids"] == [s2, s3]
    assert preview["outside_step_ids"] == [s1, s4]
    assert preview["formal_write_eligible"] is False
    # Draft on disk did NOT change
    assert store.head(r1["flow_ref"]["task_id"])["current"] == r1["draft_id"]

    # Saving legal partial loop [s2, s3] succeeds, keeps s1 and s4 outside, and formal write preflight still refuses!
    saved_partial = store.revise_automation_draft(
        r1["draft_id"],
        AutomationRevisionRequest(
            app_id="app_orders",
            agent_id="default-general",
            mode="guided_auto",
            expected_edit_version=r1["edit_version"],
            action="upgrade_dataset_batch",
            payload={
                "step_ids": [s2, s3],
                "dataset_id": ds_meta["dataset_id"],
                "dataset_filename": "orders.csv",
                "field_mapping": {s2: "note", s3: "amount"},
                "key_header": "order_no",
            },
        ),
    )
    top_ops = [s["op"] for s in saved_partial["definition"]["steps"]]
    assert top_ops == ["browser.fill", "dataset.for_each", "browser.click"]
    loop_body_ids = [s["id"] for s in saved_partial["definition"]["steps"][1]["body"]]
    assert loop_body_ids == [s2, s3]

    # Preview using stale expected_edit_version (r1) now rejects with 409
    with pytest.raises(WorkbenchError) as exc_stale:
        store.revise_automation_draft(
            r1["draft_id"],
            AutomationRevisionRequest(
                app_id="app_orders",
                agent_id="default-general",
                mode="guided_auto",
                expected_edit_version=r1["edit_version"],
                action="upgrade_dataset_batch",
                payload={"step_ids": [s2, s3], "dataset_id": ds_meta["dataset_id"], "key_header": "order_no"},
            ),
        )
    assert exc_stale.value.status == 409

    # Formal write preflight rejects partial loop (outside steps present) with 0 dispatches
    partial_doc, _, _ = store.load_automation_document(saved_partial["draft_id"])
    dispatched: list[Any] = []
    runner = UnifiedAutomationRunner(
        driver=type("_D", (), {"exec_step": lambda self, tid, p: dispatched.append(p) or {"ok": True}})(),
        run_store=RunStateStore(tmp_path / "runs_partial"),
        dataset_store=ds_store,
    )
    runner.application_binding = binding
    runner.token_store = ConfirmationTokenStore(tmp_path / "tokens_partial", store.namespace)
    p_digest = partial_doc["revision"]["flow_ref"]["definition_digest"]
    runner.write_contracts[(binding["owner"], binding["app_id"], "https://erp.example.local", p_digest)] = (
        build_readonly_write_contract(
            action="submit_order",
            query_record=lambda req: {"business_id": "PO-1", "state": "READY", "version": "1", "proof": "p1"},
            ready_states=frozenset({"READY"}),
            target_states=frozenset({"SUBMITTED"}),
        )
    )
    with pytest.raises(WorkbenchError) as exc_gate:
        runner.preflight(
            document=partial_doc,
            namespace=store.namespace,
            tab_id="tab_1",
            expected_origin="https://erp.example.local",
            execution_mode="execute",
            sample_limit=3,
            dataset_id=ds_meta["dataset_id"],
            inputs={"arg_1": "PO-1"},
        )
    assert exc_gate.value.code == "WORKBENCH_DRAFT_INVALID"
    assert dispatched == []


# ---------------------------------------------------------------------------
# Public FastAPI HTTP entrypoints: compile 409 conflict, dataset upload columns, preview_only
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_1a_public_http_routes_compile_conflict_dataset_columns_and_revise_preview(tmp_path: Path, monkeypatch):
    import base64
    from fastapi import FastAPI
    import httpx
    from jiuwenswarm.genesis_workbench import runtime_bridge

    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "operator-http-1a")
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {"app_orders": ["https://erp.example.local"]})

    bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", bridge)
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)

    headers = {"Origin": "http://127.0.0.1:5173"}
    ctx = {"app_id": "app_orders", "agent_id": "default-general", "mode": "guided_auto"}
    api = "/api/v1/genesis/workbench"

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:5173") as client:
        # 1. Fetch scope from task-drafts directory
        dir_resp = await client.get(f"{api}/task-drafts", params=ctx, headers=headers)
        assert dir_resp.status_code == 200, dir_resp.text
        scope = dir_resp.json()["scope"]

        # 2. Save 3-step teaching via HTTP
        save_resp = await client.post(
            f"{api}/task-drafts/teaching",
            headers=headers,
            json={
                **ctx,
                "scope": scope,
                "name": "HTTP录入订单",
                "read_only": False,
                "version": 3,
                "page_path": "/orders/new",
                "controls": {k: v.model_dump() for k, v in _three_step_controls().items()},
                "steps": [
                    {"kind": "input", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"},
                    {"kind": "input", "frame": 1, "frame_origin": "main", "control": 2, "control_ref": "c_1_2"},
                    {"kind": "input", "frame": 1, "frame_origin": "main", "control": 3, "control_ref": "c_1_3"},
                ],
                "gaps": [],
            },
        )
        assert save_resp.status_code == 200, save_resp.text
        note_id = save_resp.json()["draft_id"]

        # 3. Compile -> r1, delete step 2 -> r2, same-name recompile -> 409 WORKBENCH_COMPILE_NAME_CONFLICT
        comp1 = await client.post(
            f"{api}/task-drafts/teaching/{note_id}/compile",
            headers=headers,
            json={**ctx, "compile_mode": "direct", "name": "HTTP录入订单"},
        )
        assert comp1.status_code == 200, comp1.text
        r1 = comp1.json()
        s1, s2, s3 = [s["id"] for s in r1["definition"]["steps"]]

        rev_del = await client.post(
            f"{api}/task-drafts/automation/{r1['draft_id']}/revise",
            headers=headers,
            json={
                **ctx,
                "expected_edit_version": r1["edit_version"],
                "action": "delete_step",
                "payload": {"step_id": s2},
            },
        )
        assert rev_del.status_code == 200, rev_del.text
        r2 = rev_del.json()
        assert [s["id"] for s in r2["definition"]["steps"]] == [s1, s3]

        comp_conflict = await client.post(
            f"{api}/task-drafts/teaching/{note_id}/compile",
            headers=headers,
            json={**ctx, "compile_mode": "direct", "name": "HTTP录入订单"},
        )
        assert comp_conflict.status_code == 409
        err_obj = comp_conflict.json()["error"]
        assert err_obj["code"] == "WORKBENCH_COMPILE_NAME_CONFLICT"
        assert err_obj["detail_key"] == "workbenchTeaching.compileNameConflict"

        # 4. Upload duplicate-header CSV via HTTP -> preserves all 3 values & column metadata
        b64 = base64.b64encode("amount,amount,amount_2\n10,20,30\n".encode("utf-8")).decode("ascii")
        up_resp = await client.post(
            f"{api}/task-drafts/automation/datasets/upload",
            headers=headers,
            json={**ctx, "filename": "dup.csv", "content_base64": b64, "max_rows": 100},
        )
        assert up_resp.status_code == 200, up_resp.text
        up_meta = up_resp.json()
        assert len(up_meta["headers"]) == 3 and len(set(up_meta["headers"])) == 3
        assert [c["col_letter"] for c in up_meta["columns"]] == ["A", "B", "C"]
        assert up_meta["columns"][0]["duplicate_header"] is True
        assert up_meta["columns"][1]["duplicate_header"] is True

        # 5. Revise with preview_only=True via HTTP -> returns preview without changing draft
        # First compile under new name so we have 3 steps [s1, s2, s3]
        comp_new = await client.post(
            f"{api}/task-drafts/teaching/{note_id}/compile",
            headers=headers,
            json={**ctx, "compile_mode": "direct", "name": "HTTP录入订单-新"},
        )
        assert comp_new.status_code == 200
        d3 = comp_new.json()
        ds1, ds2, ds3 = [s["id"] for s in d3["definition"]["steps"]]

        # Non-contiguous [ds1, ds3] rejected with 409
        bad_grp = await client.post(
            f"{api}/task-drafts/automation/{d3['draft_id']}/revise",
            headers=headers,
            json={
                **ctx,
                "expected_edit_version": d3["edit_version"],
                "action": "upgrade_batch",
                "payload": {"step_ids": [ds1, ds3], "key_header": "订单编号", "pagination_mode": "current_page"},
            },
        )
        assert bad_grp.status_code == 409

        # Contiguous preview_only=True succeeds without mutating persisted draft
        prev_resp = await client.post(
            f"{api}/task-drafts/automation/{d3['draft_id']}/revise",
            headers=headers,
            json={
                **ctx,
                "expected_edit_version": d3["edit_version"],
                "action": "upgrade_batch",
                "preview_only": True,
                "payload": {"step_ids": [ds2, ds3], "key_header": "订单编号", "pagination_mode": "current_page"},
            },
        )
        assert prev_resp.status_code == 200, prev_resp.text
        prev_body = prev_resp.json()
        assert prev_body["preview_only"] is True
        assert prev_body["loop_step_ids"] == [ds2, ds3]
        assert prev_body["outside_step_ids"] == [ds1]
        assert prev_body["formal_write_eligible"] is False

