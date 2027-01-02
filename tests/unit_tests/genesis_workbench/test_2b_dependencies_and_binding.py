"""Round 2B acceptance tests: parameter dependency analysis & dynamic dataset binding.

Covers: G5-02, G5-03, G5-04, G5-08, G5-14, G5-15, G5-18 (scenarios 10 & 11).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.genesis_workbench.automation_dataset import AutomationDatasetStore
from jiuwenswarm.genesis_workbench.automation_dependencies import analyze_automation_dependencies
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    _seal_automation_revision,
    describe_automation_draft,
)
from jiuwenswarm.genesis_workbench.automation_runner import (
    DatasetBindingSpec,
    UnifiedAutomationRunner,
    WriteContract,
)
from jiuwenswarm.genesis_workbench.automation_safety import ConfirmationTokenStore, TrialEvidenceStore
from jiuwenswarm.genesis_workbench.callable_flows import (
    CallableFlowEntry,
    CallableFlowInput,
    _extract_automation_inputs_and_loop,
    _required_input_refs_from_doc,
    build_proposal_from_dataset,
    evaluate_proposal_preview,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.flow_contract import FlowError
from jiuwenswarm.genesis_workbench.skills_recorder import SaveTeaching
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore
from jiuwenswarm.genesis_workbench.task_planning import digest
from test_automation_a2 import FieldDriver, NAMESPACE, ORIGIN


def _scope(owner: str = "owner-2b", app_id: str = "app_erp") -> dict[str, Any]:
    return {"owner": owner, "app_id": app_id, "agent_id": "default-general", "mode": "guided_auto", "policy_digest": "p-2b"}


def _save_and_compile_three_input_flow(store: DraftStore, *, name: str = "录入订单") -> tuple[dict[str, Any], Path]:
    teaching_req = SaveTeaching.model_validate({
        "app_id": "app_erp",
        "agent_id": "default-general",
        "mode": "guided_auto",
        "scope": store.namespace,
        "name": name,
        "read_only": False,
        "version": 3,
        "page_path": "/orders/new",
        "controls": {
            "c_1_1": {"tag": "input", "accessibleName": "订单编号", "testId": "order-no"},
            "c_1_2": {"tag": "input", "accessibleName": "备注", "testId": "order-remark"},
            "c_1_3": {"tag": "input", "accessibleName": "金额", "testId": "order-amount"},
            "c_1_4": {"tag": "button", "accessibleName": "提交", "textExact": "提交", "testId": "submit-btn"},
        },
        "steps": [
            {"kind": "input", "frame": 1, "frame_origin": "main", "control": 1, "control_ref": "c_1_1"},
            {"kind": "input", "frame": 1, "frame_origin": "main", "control": 2, "control_ref": "c_1_2"},
            {"kind": "input", "frame": 1, "frame_origin": "main", "control": 3, "control_ref": "c_1_3"},
            {"kind": "click", "frame": 1, "frame_origin": "main", "control": 4, "control_ref": "c_1_4"},
        ],
        "gaps": [],
    })
    saved_teaching = store.save_teaching(teaching_req)
    teaching_path = next(store.root.glob(f"{saved_teaching['draft_id']}*"))
    compiled = store.compile_teaching_note(saved_teaching["draft_id"], app_id="app_erp", name=name)
    return compiled, teaching_path


def _rev_req(edit_version: str, action: str, payload: dict[str, Any], *, preview_only: bool = False) -> AutomationRevisionRequest:
    return AutomationRevisionRequest(
        app_id="app_erp",
        agent_id="default-general",
        mode="guided_auto",
        expected_edit_version=edit_version,
        action=action,
        payload=payload,
        preview_only=preview_only,
    )


def test_g5_02_compiler_generated_prune_vs_user_declared_and_legacy_unknown(tmp_path: Path):
    store = DraftStore(tmp_path, _scope())
    compiled, teaching_path = _save_and_compile_three_input_flow(store)
    original_teaching_bytes = teaching_path.read_bytes()
    draft_id = compiled["draft_id"]

    # Compiled inputs have compiler_generated provenance
    assert set(compiled["definition"]["inputs"].keys()) == {"arg_1", "arg_2", "arg_3"}
    assert compiled["catalog"]["input_meta"]["arg_2"]["origin"] == "compiler_generated"

    # Preview deleting step_2 (备注): reports arg_2 removed, arg_1/arg_3 still required, NO persistence
    preview = store.revise_automation_draft(
        draft_id,
        _rev_req(compiled["edit_version"], "delete_step", {"step_id": "step_2"}, preview_only=True),
    )
    assert preview["preview_only"] is True
    assert [x["ref"] for x in preview["removed_inputs"]] == ["arg_2"]
    assert [x["ref"] for x in preview["still_required_inputs"]] == ["arg_1", "arg_3"]
    # Head unchanged after preview
    doc_still, _, head_still = store.load_automation_document(draft_id)
    assert head_still["current"] == draft_id
    assert "arg_2" in doc_still["revision"]["definition"]["inputs"]

    # Commit deleting step_2: arg_2 pruned from BOTH definition.inputs and catalog.input_meta
    revised = store.revise_automation_draft(
        draft_id,
        _rev_req(compiled["edit_version"], "delete_step", {"step_id": "step_2"}),
    )
    assert set(revised["definition"]["inputs"].keys()) == {"arg_1", "arg_3"}
    assert "arg_2" not in revised["catalog"]["input_meta"]
    assert [x["ref"] for x in revised["catalog"]["effective_inputs"]] == ["arg_1", "arg_3"]
    # Original teaching bytes remain completely unchanged
    assert teaching_path.read_bytes() == original_teaching_bytes

    # Control A & B: user_declared input with arg_9 prefix AND legacy unknown-origin input arg_8 MUST be preserved
    doc_v2, ref_v2, head_v2 = store.load_automation_document(revised["draft_id"])
    doc_custom = copy.deepcopy(doc_v2)
    doc_custom["revision"]["definition"]["inputs"]["arg_9"] = {"type": "string"}
    doc_custom["catalog"]["input_meta"]["arg_9"] = {"label": "人工声明参数", "required": True, "origin": "user_declared"}
    doc_custom["revision"]["definition"]["inputs"]["arg_8"] = {"type": "string"}
    doc_custom["catalog"]["input_meta"]["arg_8"] = {"label": "旧版未知来源参数", "required": True}
    _seal_automation_revision(
        doc_custom,
        namespace=store.namespace,
        task_id=ref_v2["task_id"],
        next_revision=int(ref_v2["revision"]) + 1,
    )
    custom_key = store._store(doc_custom)
    store.commit_head(ref_v2["task_id"], {**head_v2, "current": custom_key})
    custom_view = store._describe(custom_key)[0]

    # Even if a client tries to pass origin="compiler_generated" in payload (G5-15), server trusts pre-revision doc only
    after_edit = store.revise_automation_draft(
        custom_key,
        _rev_req(
            custom_view["edit_version"],
            "update_step",
            {"step_id": "step_1", "label": "填写编号", "origin": "compiler_generated"},
        ),
    )
    assert "arg_9" in after_edit["definition"]["inputs"]
    assert "arg_8" in after_edit["definition"]["inputs"]
    preview_warn = store.revise_automation_draft(
        after_edit["draft_id"],
        _rev_req(after_edit["edit_version"], "update_step", {"step_id": "step_1", "label": "编号"}, preview_only=True),
    )
    preserved_refs = {x["ref"] for x in preview_warn["preserved_unused_inputs"]}
    assert preserved_refs == {"arg_8", "arg_9"}
    assert len(preview_warn["warnings"]) == 2


def test_g5_03_shared_input_condition_ref_and_dangling_producer_block(tmp_path: Path):
    store = DraftStore(tmp_path, _scope())
    compiled, _ = _save_and_compile_three_input_flow(store, name="条件与变量流程")
    doc, ref, head = store.load_automation_document(compiled["draft_id"])

    # Add an extract_fields step producing `status_var` and a flow.if referencing BOTH `status_var` and `arg_2`
    doc_mod = copy.deepcopy(doc)
    doc_mod["catalog"]["targets"]["t_status"] = {
        "label": "状态标签",
        "cardinality": "one",
        "frame_chain": [],
        "strategies": [{"by": "test_id", "value": "order-status"}],
    }
    doc_mod["revision"]["definition"]["steps"].extend([
        {
            "id": "extract_status",
            "op": "data.extract_fields",
            "fields": [{"alias": "status_var", "target_ref": "t_status", "extract": "text"}],
        },
        {
            "id": "if_check",
            "op": "flow.if",
            "when": {
                "op": "all",
                "items": [
                    {"op": "var_compare", "var_ref": "status_var", "comparator": "eq", "value": {"source": "input", "ref": "arg_2"}},
                ],
            },
            "on_unknown": "pause_human",
            "then": [{"id": "step_then", "op": "browser.click", "target_ref": "t_4", "mutating": False}],
        },
    ])
    _seal_automation_revision(doc_mod, namespace=store.namespace, task_id=ref["task_id"], next_revision=2)
    v2_key = store._store(doc_mod)
    store.commit_head(ref["task_id"], {**head, "current": v2_key})
    v2_view = store._describe(v2_key)[0]

    # 1. Delete step_2 (fills arg_2), but if_check.when STILL references arg_2 -> arg_2 MUST NOT be removed!
    v3 = store.revise_automation_draft(
        v2_key,
        _rev_req(v2_view["edit_version"], "delete_step", {"step_id": "step_2"}),
    )
    assert "arg_2" in v3["definition"]["inputs"]
    eff_arg2 = next(x for x in v3["catalog"]["effective_inputs"] if x["ref"] == "arg_2")
    assert eff_arg2["referenced"] is True
    assert any(r["step_id"] == "if_check" and r["usage"] == "when" for r in eff_arg2["references"])

    # 2. Preview deleting `extract_status` (producer of `status_var`) -> reports blocking_reasons with `if_check`
    prev_block = store.revise_automation_draft(
        v3["draft_id"],
        _rev_req(v3["edit_version"], "delete_step", {"step_id": "extract_status"}, preview_only=True),
    )
    assert prev_block["blocking_reasons"]
    assert prev_block["blocking_reasons"][0]["kind"] == "dangling_var"
    assert prev_block["blocking_reasons"][0]["step_id"] == "if_check"
    assert prev_block["blocking_reasons"][0]["ref"] == "status_var"

    # 3. Commit deleting `extract_status` MUST fail with FlowError and leave head untouched!
    with pytest.raises(FlowError) as exc_info:
        store.revise_automation_draft(
            v3["draft_id"],
            _rev_req(v3["edit_version"], "delete_step", {"step_id": "extract_status"}),
        )
    assert exc_info.value.reason == "dangling_reference"
    assert store.head(ref["task_id"])["current"] == v3["draft_id"]


def test_g5_04_all_moved_to_row_field_vs_outside_loop_input_across_all_consumers(tmp_path: Path):
    store = DraftStore(tmp_path, _scope())
    ds_store = AutomationDatasetStore(tmp_path, store.namespace)
    ds_meta = ds_store.save_bytes(
        filename="orders.csv",
        raw_bytes="订单编号,备注,金额\nORD-1,首批,100\nORD-2,二批,200\n".encode("utf-8"),
    )

    # Case A: All 3 inputs moved to row_field inside dataset.for_each -> 0 runtime inputs everywhere!
    compiled_a, _ = _save_and_compile_three_input_flow(store, name="全量转列流程")
    preview_a = store.revise_automation_draft(
        compiled_a["draft_id"],
        _rev_req(
            compiled_a["edit_version"],
            "upgrade_dataset_batch",
            {
                "dataset_id": ds_meta["dataset_id"],
                "field_mapping": {"step_1": "订单编号", "step_2": "备注", "step_3": "金额"},
                "key_header": "订单编号",
            },
            preview_only=True,
        ),
    )
    assert preview_a["still_required_inputs"] == []
    assert {x["ref"] for x in preview_a["moved_to_row_fields"]} == {"arg_1", "arg_2", "arg_3"}
    assert {x["ref"] for x in preview_a["removed_inputs"]} == {"arg_1", "arg_2", "arg_3"}

    revised_a = store.revise_automation_draft(
        compiled_a["draft_id"],
        _rev_req(
            compiled_a["edit_version"],
            "upgrade_dataset_batch",
            {
                "dataset_id": ds_meta["dataset_id"],
                "field_mapping": {"step_1": "订单编号", "step_2": "备注", "step_3": "金额"},
                "key_header": "订单编号",
            },
        ),
    )
    doc_a, _, _ = store.load_automation_document(revised_a["draft_id"])
    assert revised_a["definition"]["inputs"] == {}
    assert revised_a["catalog"]["effective_inputs"] == []
    assert revised_a["summary"]["parameters"] == []
    cf_inputs_a, has_loop_a = _extract_automation_inputs_and_loop(revised_a)
    assert cf_inputs_a == [] and has_loop_a is True
    assert _required_input_refs_from_doc(doc_a) == []

    # Case B: Keep step_1 outside loop (still runtime input `arg_1`), move step_2 & step_3 into dataset loop -> exactly 1 runtime input!
    compiled_b, _ = _save_and_compile_three_input_flow(store, name="混合输入流程")
    revised_b = store.revise_automation_draft(
        compiled_b["draft_id"],
        _rev_req(
            compiled_b["edit_version"],
            "upgrade_dataset_batch",
            {
                "step_ids": ["step_2", "step_3", "step_4"],
                "dataset_id": ds_meta["dataset_id"],
                "field_mapping": {"step_2": "备注", "step_3": "金额"},
                "key_header": "备注",
            },
        ),
    )
    doc_b, _, _ = store.load_automation_document(revised_b["draft_id"])
    assert list(revised_b["definition"]["inputs"].keys()) == ["arg_1"]
    assert [x["ref"] for x in revised_b["catalog"]["effective_inputs"]] == ["arg_1"]
    cf_inputs_b, has_loop_b = _extract_automation_inputs_and_loop(revised_b)
    assert [x.ref for x in cf_inputs_b] == ["arg_1"] and has_loop_b is True
    assert _required_input_refs_from_doc(doc_b) == ["arg_1"]


@pytest.mark.parametrize("invalid_rows", [0, 1, 21])
def test_proposal_checks_all_rows_outside_trial_without_returning_raw_values(tmp_path: Path, invalid_rows: int):
    from jiuwenswarm.genesis_workbench.datasets import save_dataset

    store = DraftStore(tmp_path, _scope())
    compiled, _ = _save_and_compile_three_input_flow(store)
    doc, ref, _ = store.load_automation_document(compiled["draft_id"])
    entry = CallableFlowEntry(
        flow_id="flow:app_erp:" + compiled["draft_id"], kind="automation_flow", app_id="app_erp", app_name="ERP",
        tab_id="tab_1", ref_id=compiled["draft_id"], task_id=ref["task_id"], name="录入订单", risk_tier="write_batch",
        inputs=tuple(_extract_automation_inputs_and_loop(compiled)[0]),
        definition_digest=ref["definition_digest"], revision=ref["revision"],
    )
    records = [{"code": "private-value", "memo": False, "qty": 0 if i < 3 else "  "} for i in range(3 + invalid_rows)]
    meta, _, _ = save_dataset(
        tmp_path, json.dumps(records), name="orders", source_app_id="app_crm",
        source_url="https://crm.example.org/orders", pages_fetched=1,
    )
    proposal = build_proposal_from_dataset(
        session_dir=tmp_path, owner_key="owner-2b", entry=entry, source_dataset_id=meta["dataset_id"],
        field_mapping={"arg_1": "code", "arg_2": "memo", "arg_3": "qty"}, inputs=None,
    )
    for intent in ("dry_run", "sample_trial", "execute"):
        preview = evaluate_proposal_preview(
            session_dir=tmp_path, proposal=proposal, doc=doc, execution_mode=intent, sample_limit=3,
        )
        assert preview["mapping_checked_rows"] == len(records)
        assert preview["proposed_trial_rows"] == 3 and preview["dispatched_rows"] == 0
        assert preview["mapping_failed_rows"] == invalid_rows
        assert preview["mapping_valid"] == (invalid_rows == 0)
        assert preview["mapping_failed_indices"] == list(range(4, 4 + min(20, invalid_rows)))
        assert preview["mapping_indices_truncated"] == (invalid_rows > 20)
        assert preview["missing_required_refs"] == (["arg_3"] if invalid_rows else [])
        assert "private-value" not in json.dumps(preview)
    proposal["source_records_sha256"] = "0" * 64
    with pytest.raises(WorkbenchError) as changed:
        evaluate_proposal_preview(
            session_dir=tmp_path, proposal=proposal, doc=doc, execution_mode="dry_run", sample_limit=3,
        )
    assert changed.value.code == "WORKBENCH_PROPOSAL_STALE"


def test_g5_15_stale_proposal_blocked_after_revision(tmp_path: Path):
    store = DraftStore(tmp_path, _scope())
    compiled, _ = _save_and_compile_three_input_flow(store, name="提案失效测试")
    doc_v1, ref_v1, _ = store.load_automation_document(compiled["draft_id"])

    entry = CallableFlowEntry(
        flow_id=f"flow:app_erp:{compiled['draft_id']}",
        kind="automation_flow",
        app_id="app_erp",
        app_name="ERP",
        tab_id="tab_1",
        ref_id=compiled["draft_id"],
        task_id=ref_v1["task_id"],
        name="提案失效测试",
        risk_tier="write_batch",
        inputs=tuple(_extract_automation_inputs_and_loop(compiled)[0]),
        has_batch_loop=False,
        definition_digest=ref_v1["definition_digest"],
        revision=int(ref_v1["revision"]),
    )
    proposal = build_proposal_from_dataset(
        session_dir=tmp_path,
        owner_key="owner-2b",
        entry=entry,
        source_dataset_id=None,
        field_mapping=None,
        inputs={"arg_1": "O-1", "arg_2": "备注", "arg_3": "100"},
    )
    # Valid against v1
    prev_ok = evaluate_proposal_preview(
        session_dir=tmp_path,
        proposal=proposal,
        doc=doc_v1,
        execution_mode="sample_trial",
        sample_limit=3,
    )
    assert prev_ok["outcome_summary"]["failed"] == 0
    assert prev_ok["mapping_checked_rows"] == 1 and prev_ok["dispatched_rows"] == 0
    assert prev_ok["mapping_valid"] and prev_ok["execution_blocker"] == "preview_only"

    # Revise draft to v2 (delete remark step) -> old proposal MUST be rejected as WORKBENCH_PROPOSAL_STALE!
    v2 = store.revise_automation_draft(
        compiled["draft_id"],
        _rev_req(compiled["edit_version"], "delete_step", {"step_id": "step_2"}),
    )
    doc_v2, _, _ = store.load_automation_document(v2["draft_id"])
    with pytest.raises(WorkbenchError) as exc_info:
        evaluate_proposal_preview(
            session_dir=tmp_path,
            proposal=proposal,
            doc=doc_v2,
            execution_mode="sample_trial",
            sample_limit=3,
        )
    assert exc_info.value.code == "WORKBENCH_PROPOSAL_STALE"


def _make_dataset_runner(
    tmp_path: Path,
    *,
    dataset_ref: str,
    dataset_columns: dict[str, dict[str, str]],
    key_col_ref: str = "ds_col_1",
) -> tuple[UnifiedAutomationRunner, FieldDriver, dict[str, Any], list[dict[str, Any]]]:
    driver = FieldDriver()
    captured_fills: list[dict[str, Any]] = []
    orig_exec = driver.exec_step

    def spy_exec(tab: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("op") == "browser.fill":
            captured_fills.append({
                "dryRun": bool(payload.get("dryRun")),
                "preflight": bool(payload.get("preflight")),
                "verifyOnly": bool(payload.get("verifyOnly")),
                "value": payload.get("value"),
            })
        return orig_exec(tab, payload)

    driver.exec_step = spy_exec
    store = DraftStore(tmp_path, _scope())
    ds_store = AutomationDatasetStore(tmp_path, store.namespace)
    token_store = ConfirmationTokenStore(tmp_path, store.namespace)
    evidence_store = TrialEvidenceStore(tmp_path, store.namespace)

    body = {
        "schema_version": 2,
        "app_ref": "local_app",
        "purpose": "automation",
        "recording_contract": 2,
        "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
        "inputs": {},
        "policy": {
            "risk_tier": "write_batch",
            "require_dry_run_preview": True,
            "sample_trial_count": 3,
            "max_pages": 10,
            "max_rows": 100,
            "max_step_attempts": 1,
            "max_heals_per_run": 0,
            "enable_execution_mask": False,
        },
        "steps": [
            {
                "id": "rows",
                "op": "dataset.for_each",
                "dataset_ref": dataset_ref,
                "key_column_ref": key_col_ref,
                "max_rows": 100,
                "on_row_error": "skip_and_record",
                "body": [
                    {
                        "id": "fill_amt",
                        "op": "browser.fill",
                        "target_ref": "t_amt",
                        "value_binding": {"source": "row_field", "ref": "ds_col_2"},
                        "clear_first": True,
                    },
                    {"id": "submit", "op": "browser.click", "target_ref": "t_sub", "mutating": True},
                ],
            },
        ],
        "require": {"outputs": ["rows"], "checks": ["origin_lock", "row_ledger"]},
    }
    catalog = {
        "app_id": "app_erp",
        "entry_page": {"path_prefix": "/orders"},
        "input_meta": {},
        "step_labels": {"rows": "批量录入", "fill_amt": "填写金额", "submit": "提交"},
        "columns": {},
        "dataset_columns": dataset_columns,
        "targets": {
            "t_amt": {"label": "金额", "cardinality": "one", "frame_chain": [], "strategies": [{"by": "id", "value": "amt"}]},
            "t_sub": {"label": "提交", "cardinality": "one", "frame_chain": [], "strategies": [{"by": "id", "value": "sub"}]},
        },
        "review_items": [],
    }
    doc = {
        "revision": {"flow_ref": {"namespace": store.namespace, "task_id": "task_ds_2b", "revision": 1, "definition_digest": ""}, "definition": body, "lock": []},
        "catalog": catalog,
        "name": "动态数据绑定测试",
    }
    _seal_automation_revision(doc, namespace=store.namespace, task_id="task_ds_2b", next_revision=1)
    store.root.mkdir(parents=True, exist_ok=True)
    draft_id = store._store(doc)
    store.commit_head("task_ds_2b", {"current": draft_id, "active": None, "activation_id": None, "pending": None, "changes": []})

    def_digest = doc["revision"]["flow_ref"]["definition_digest"]
    field_rules = {(store.namespace, ORIGIN, def_digest, "fill_amt"): {"effect": "local"}}
    runner = UnifiedAutomationRunner(
        driver=driver,
        field_rules=field_rules,
        dataset_store=ds_store,
        evidence_store=evidence_store,
    )
    runner.application_binding = {"owner": "owner-2b", "app_id": "app_erp"}
    runner.token_store = token_store
    runner.write_contracts[("owner-2b", "app_erp", ORIGIN, def_digest)] = WriteContract(
        "submit-order",
        lambda req: {**req, "status": "ready" if req["phase"] == "before" else "confirmed", "proof": "ok-proof", "version": "v1"},
    )
    return runner, driver, {"doc": doc, "draft_id": draft_id, "namespace": store.namespace}, captured_fills


def test_g5_14_dataset_publish_integrity_and_fixed_source_no_swap_or_fake_keys(tmp_path: Path):
    store = DraftStore(tmp_path, _scope())
    ds_store = AutomationDatasetStore(tmp_path, store.namespace)

    # 1. Only rows file exists without .meta.json -> MUST NOT load!
    orphan_id = "ds_" + "a" * 24
    ds_store.root.mkdir(parents=True, exist_ok=True)
    (ds_store.root / f"{orphan_id}.jsonl").write_text('{"order":"O1","amount":"10"}\n', encoding="utf-8")
    with pytest.raises(WorkbenchError) as exc_orphan:
        ds_store.get_meta(orphan_id)
    assert exc_orphan.value.code == "WORKBENCH_DATASET_NOT_FOUND"

    # 2. Save valid fixed dataset & alternate dataset
    ds_fixed = ds_store.save_bytes(filename="fixed.csv", raw_bytes=b"order,amount\nO-1,100\nO-2,200\n")
    ds_other = ds_store.save_bytes(filename="other.csv", raw_bytes=b"order,amount\nO-9,999\n")

    runner, _, ctx, fills = _make_dataset_runner(
        tmp_path,
        dataset_ref=ds_fixed["dataset_id"],
        dataset_columns={"ds_col_1": {"header": "order"}, "ds_col_2": {"header": "amount"}},
    )

    # 3. Fixed source MUST reject replacement dataset_id in dry_run (zero dispatches)
    with pytest.raises(WorkbenchError) as exc_swap:
        runner.execute(
            document=ctx["doc"],
            namespace=ctx["namespace"],
            tab_id="tab_1",
            execution_mode="dry_run",
            expected_origin=ORIGIN,
            dataset_id=ds_other["dataset_id"],
            draft_id=ctx["draft_id"],
        )
    assert exc_swap.value.code == "WORKBENCH_DATASET_BINDING_MISMATCH"
    assert fills == []

    # 4. Fixed source MUST reject dynamic dataset_binding override (G5-18)
    with pytest.raises(WorkbenchError) as exc_dyn:
        runner.execute(
            document=ctx["doc"],
            namespace=ctx["namespace"],
            tab_id="tab_1",
            execution_mode="dry_run",
            expected_origin=ORIGIN,
            dataset_binding=DatasetBindingSpec(
                dataset_id=ds_fixed["dataset_id"],
                columns_digest=ds_fixed["columns_digest"],
                draft_id=ctx["draft_id"],
                column_indices={"ds_col_1": 1, "ds_col_2": 2},
                key_column_index=1,
            ),
            draft_id=ctx["draft_id"],
        )
    assert exc_dyn.value.code == "WORKBENCH_DATASET_BINDING_MISMATCH"

    # 5. Tampered rows file (rows_sha256 mismatch) MUST reject
    rows_path = ds_store._rows_path(ds_fixed["dataset_id"])
    rows_path.write_bytes(rows_path.read_bytes() + b'{"order":"O-3","amount":"300"}\n')
    with pytest.raises(WorkbenchError) as exc_sha:
        runner.execute(
            document=ctx["doc"],
            namespace=ctx["namespace"],
            tab_id="tab_1",
            execution_mode="dry_run",
            expected_origin=ORIGIN,
            draft_id=ctx["draft_id"],
        )
    assert exc_sha.value.code == "WORKBENCH_DATASET_INVALID"

    # 6. Blank business key in fixed source MUST reject in dry_run (never fabricates fake `ds:...` key!)
    ds_blank = ds_store.save_bytes(filename="blank_key.csv", raw_bytes=b"order,amount\n,100\n")
    runner_b, _, ctx_b, fills_b = _make_dataset_runner(
        tmp_path,
        dataset_ref=ds_blank["dataset_id"],
        dataset_columns={"ds_col_1": {"header": "order"}, "ds_col_2": {"header": "amount"}},
    )
    with pytest.raises(WorkbenchError) as exc_blank:
        runner_b.execute(
            document=ctx_b["doc"],
            namespace=ctx_b["namespace"],
            tab_id="tab_1",
            execution_mode="dry_run",
            expected_origin=ORIGIN,
            draft_id=ctx_b["draft_id"],
        )
    assert exc_blank.value.code == "WORKBENCH_DRAFT_INVALID"
    assert fills_b == []


def test_g5_08_g5_18_dynamic_binding_confirm_tamper_swap_and_preflight_mismatch(tmp_path: Path):
    runner, _, ctx, fills = _make_dataset_runner(
        tmp_path,
        dataset_ref="runtime_upload",
        dataset_columns={"ds_col_1": {"header": "order"}, "ds_col_2": {"header": "amount"}},
    )
    ds_store = runner.dataset_store
    assert ds_store is not None

    # Upload file with duplicate headers `amount, amount` so col 2 = 10 and col 3 = 20!
    ds1 = ds_store.save_bytes(filename="batch1.csv", raw_bytes=b"order,amount,amount\nO-1,10,20\nO-2,30,40\n")
    # Same headers, DIFFERENT file (swapped file)
    ds2 = ds_store.save_bytes(filename="batch1.csv", raw_bytes=b"order,amount,amount\nO-1,99,88\nO-2,77,66\n")
    # Reordered columns
    ds3 = ds_store.save_bytes(filename="reordered.csv", raw_bytes=b"amount,order,amount\n10,O-1,20\n")

    # 1. Missing dataset_binding on runtime_upload (old client or unconfirmed upload) -> REJECTED!
    with pytest.raises(WorkbenchError) as exc_req:
        runner.execute(
            document=ctx["doc"],
            namespace=ctx["namespace"],
            tab_id="tab_1",
            execution_mode="dry_run",
            expected_origin=ORIGIN,
            dataset_id=ds1["dataset_id"],
            draft_id=ctx["draft_id"],
        )
    assert exc_req.value.code == "WORKBENCH_DATASET_BINDING_REQUIRED"

    # 2. Tampered column_indices (out of bounds / wrong columns_digest / swapped file) -> REJECTED!
    bad_bindings = [
        DatasetBindingSpec(
            dataset_id=ds1["dataset_id"], columns_digest=ds1["columns_digest"], draft_id=ctx["draft_id"],
            column_indices={"ds_col_1": 1, "ds_col_2": 9}, key_column_index=1,
        ),
        DatasetBindingSpec(
            dataset_id=ds1["dataset_id"], columns_digest=ds3["columns_digest"], draft_id=ctx["draft_id"],
            column_indices={"ds_col_1": 1, "ds_col_2": 2}, key_column_index=1,
        ),
        DatasetBindingSpec(
            dataset_id=ds2["dataset_id"], columns_digest=ds1["columns_digest"], draft_id=ctx["draft_id"],
            column_indices={"ds_col_1": 1, "ds_col_2": 2}, key_column_index=1,
        ),
    ]
    for bad_b in bad_bindings:
        with pytest.raises(WorkbenchError) as exc_bad:
            runner.execute(
                document=ctx["doc"],
                namespace=ctx["namespace"],
                tab_id="tab_1",
                execution_mode="dry_run",
                expected_origin=ORIGIN,
                dataset_id=ds1["dataset_id"],
                dataset_binding=bad_b,
                draft_id=ctx["draft_id"],
            )
        assert exc_bad.value.code == "WORKBENCH_DATASET_BINDING_MISMATCH"

    # 3. Valid binding pointing `ds_col_2` to 3rd column (20, 40) succeeds in dry_run -> preflight -> execute
    binding_col3 = DatasetBindingSpec(
        dataset_id=ds1["dataset_id"],
        columns_digest=ds1["columns_digest"],
        draft_id=ctx["draft_id"],
        column_indices={"ds_col_1": 1, "ds_col_2": 3},
        key_column_index=1,
    )
    dry = runner.execute(
        document=ctx["doc"],
        namespace=ctx["namespace"],
        tab_id="tab_1",
        execution_mode="dry_run",
        expected_origin=ORIGIN,
        dataset_id=ds1["dataset_id"],
        dataset_binding=binding_col3,
        draft_id=ctx["draft_id"],
    )
    assert dry["status"] == "completed"
    assert len([f for f in fills if f["dryRun"]]) == 2

    pre = runner.preflight(
        document=ctx["doc"],
        namespace=ctx["namespace"],
        tab_id="tab_1",
        expected_origin=ORIGIN,
        execution_mode="execute",
        dataset_id=ds1["dataset_id"],
        dataset_binding=binding_col3,
        draft_id=ctx["draft_id"],
    )
    assert pre["confirmation_token"]

    # 4. Swapping binding to col 2 AFTER preflight MUST be rejected (token bound to server binding_digest!)
    binding_col2 = DatasetBindingSpec(
        dataset_id=ds1["dataset_id"],
        columns_digest=ds1["columns_digest"],
        draft_id=ctx["draft_id"],
        column_indices={"ds_col_1": 1, "ds_col_2": 2},
        key_column_index=1,
    )
    with pytest.raises(WorkbenchError):
        runner.execute(
            document=ctx["doc"],
            namespace=ctx["namespace"],
            tab_id="tab_1",
            execution_mode="execute",
            expected_origin=ORIGIN,
            dataset_id=ds1["dataset_id"],
            dataset_binding=binding_col2,
            confirmation_token=pre["confirmation_token"],
            request_id="req_2b_swap_01",
            draft_id=ctx["draft_id"],
        )

    # 5. Swapping to ds2 (identical headers, different file!) MUST also fail preflight without fresh dry_run for ds2
    binding_ds2 = DatasetBindingSpec(
        dataset_id=ds2["dataset_id"],
        columns_digest=ds2["columns_digest"],
        draft_id=ctx["draft_id"],
        column_indices={"ds_col_1": 1, "ds_col_2": 3},
        key_column_index=1,
    )
    with pytest.raises(WorkbenchError):
        runner.preflight(
            document=ctx["doc"],
            namespace=ctx["namespace"],
            tab_id="tab_1",
            expected_origin=ORIGIN,
            execution_mode="execute",
            dataset_id=ds2["dataset_id"],
            dataset_binding=binding_ds2,
            draft_id=ctx["draft_id"],
        )

    # 6. Original preflight token with exact binding_col3 executes cleanly with col 3 values (20, 40)
    res = runner.execute(
        document=ctx["doc"],
        namespace=ctx["namespace"],
        tab_id="tab_1",
        execution_mode="execute",
        expected_origin=ORIGIN,
        dataset_id=ds1["dataset_id"],
        dataset_binding=binding_col3,
        confirmation_token=pre["confirmation_token"],
        request_id="req_2b_ok_0001",
        draft_id=ctx["draft_id"],
    )
    assert res["status"] == "completed"
    assert [f["value"] for f in fills if not f["dryRun"] and not f["preflight"] and not f["verifyOnly"]] == ["20", "40"]
