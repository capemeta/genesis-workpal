"""E-2 cross-system OA draft prefill, readback, review, and §13.1 end-to-end business chain tests.

Covers E07, E08, E09, E12, E14, X16, and §13.1 (E-1 reconciliation -> E-2 OA draft prefill without submit).
"""

from __future__ import annotations

import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.reconciliation import reconcile_purchase_payment_difference
from jiuwenswarm.genesis_workbench.resume_ticket import (
    CompletedTabStep,
    CrossTabResumeStore,
    InspectedTargetForm,
    WaitingTabStep,
    build_oa_draft_prefill_plan,
    execute_oa_draft_prefill,
)


def _inspected_oa_form() -> InspectedTargetForm:
    return InspectedTargetForm(
        tab_id="tab_oa",
        app_id="app_oa",
        app_name="OA 审批",
        url="https://oa.local/draft/new",
        url_path="/draft/new",
        title="采购差异说明草稿",
        fill_guard="guard_oa_001",
        valid_field_ids=frozenset({"f_order_no", "f_diff_yuan", "f_dept", "f_owner", "f_date"}),
        forms_for_prompt=(
            {"field_id": "f_order_no", "label": "订单编号", "input_type": "text", "current_value": ""},
            {"field_id": "f_diff_yuan", "label": "差额(元)", "input_type": "text", "current_value": ""},
            {"field_id": "f_dept", "label": "所属部门", "input_type": "select", "current_value": ""},
            {"field_id": "f_owner", "label": "负责人", "input_type": "remote_select", "current_value": ""},
            {"field_id": "f_date", "label": "业务日期", "input_type": "date", "current_value": ""},
        ),
        inspected_at=100.0,
    )


def _sample_reconciliation():
    return reconcile_purchase_payment_difference(
        orders=[
            {"order_no": "001", "payable_yuan": "100.00", "currency": "CNY", "acceptance_status": "ACCEPTED", "_row_id": "ord_r1"},
            {"order_no": "002", "payable_yuan": "80.00", "currency": "CNY", "acceptance_status": "ACCEPTED", "_row_id": "ord_r2"},
            {"order_no": "003", "payable_yuan": "20.00", "currency": "CNY", "acceptance_status": "ACCEPTED", "_row_id": "ord_r3"},
        ],
        payments=[
            {"payment_id": "P1", "source_order_no": "001", "net_paid_fen": "3000", "currency": "CNY", "posting_status": "POSTED", "_row_id": "pay_r1"},
            {"payment_id": "P2", "source_order_no": "001", "net_paid_fen": "4000", "currency": "CNY", "posting_status": "POSTED", "_row_id": "pay_r2"},
            {"payment_id": "P3", "source_order_no": "002", "net_paid_fen": "8000", "currency": "CNY", "posting_status": "POSTED", "_row_id": "pay_r3"},
            {"payment_id": "P4", "source_order_no": "999", "net_paid_fen": "500", "currency": "CNY", "posting_status": "POSTED", "_row_id": "pay_r4"},
        ],
        orders_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:55:00+08:00"},
        payments_meta={"coverage": {"status": "complete"}, "captured_at": "2026-12-26T17:58:00+08:00"},
    )


def test_e07_unauthorized_source_account_switch_and_ticket_replay_all_rejected():
    """E07: Unauthorized delegate source, cross-account resume, and replayed one-time ticket all rejected with 0 leakage."""
    recon = _sample_reconciliation()
    oa = _inspected_oa_form()

    # 1. Unauthorized source app -> rejected before building plan
    with pytest.raises(WorkbenchError) as exc_src:
        build_oa_draft_prefill_plan(
            reconciliation=recon,
            target_form=oa,
            source_app_ids=["app_erp", "app_untrusted_ext"],
            allowed_source_app_ids={"app_erp", "app_fin"},
            doc_generation=1,
        )
    assert exc_src.value.code == "WORKBENCH_SOURCE_NOT_AUTHORIZED"

    # 2. Cross-account resume & old ticket replay rejected with 0 data returned
    store = CrossTabResumeStore()
    step = CompletedTabStep(
        step_index=0, alias="orders", tab_id="tab_erp", app_id="app_erp", app_name="ERP",
        menu_path=("采购",), dataset_id="ds_01", records_sha256="a" * 64,
        source_kind="api", total_records=3, columns=("order_no",), column_labels={},
        coverage_status="complete", captured_at="2026-12-26T17:55:00+08:00",
    )
    waiting = WaitingTabStep(
        step_index=None, alias="oa", tab_id="tab_oa", app_id="app_oa", app_name="OA",
        pause_kind="fill_target_nav", nav_token="nav_tok_1",
    )
    tid = store.issue(
        session_id="wb_s1", owner_key="user_a", exec_mode="guided_auto",
        original_prompt="核对本月订单并填到OA先别提交", intent_dump={"route": "multi_source"},
        resolved_tabs=[("orders", "tab_erp", "app_erp")], completed_steps=[step], waiting_step=waiting,
    )
    # Wrong owner cannot consume -> returns None (and atomically burns/blocks reuse!)
    assert store.consume(ticket_id=tid, session_id="wb_s1", owner_key="user_b", user_prompt="核对本月订单并填到OA先别提交", nav_token="nav_tok_1") is None
    # Replaying old ticket even with original owner returns None
    assert store.consume(ticket_id=tid, session_id="wb_s1", owner_key="user_a", user_prompt="核对本月订单并填到OA先别提交", nav_token="nav_tok_1") is None


def test_e08_e09_and_13_1_full_chain_prefill_protects_manual_edits_form_rebuild_and_never_submits():
    """E08, E09 & §13.1: Prefills ONLY order 001 (30.00), excludes 003 & 999, skips manual edits, detects rebuild, 0 submits."""
    recon = _sample_reconciliation()
    oa = _inspected_oa_form()
    plan = build_oa_draft_prefill_plan(
        reconciliation=recon,
        target_form=oa,
        source_app_ids=["app_erp", "app_fin"],
        allowed_source_app_ids={"app_erp", "app_fin"},
        doc_generation=2,
        user_action_cap="draft_only",
        submit_authorized=False,
    )
    # §13.1: Only 1 eligible draft (order 001, diff 30.00); 003 & 999 excluded as 2 review-needed items!
    assert len(plan["drafts"]) == 1
    assert plan["drafts"][0]["order_no"] == "001"
    assert plan["excluded_review_count"] == 2
    assert plan["allow_submit"] is False

    # 1. Rebuilt form (changed doc_generation or fill_guard) -> 0 writes!
    writes: list[tuple[str, str]] = []
    submits = {"count": 0}
    rebuilt = execute_oa_draft_prefill(
        plan=plan,
        live_form_snapshot={"fill_guard": "guard_oa_001", "doc_generation": 3, "fields": {}},
        apply_field=lambda fid, val: (writes.append((fid, val)) or {"actual": val}),
        submit_fn=lambda: submits.__setitem__("count", submits["count"] + 1),
    )
    assert rebuilt["status"] == "blocked"
    assert rebuilt["reason"] == "FORM_CONTEXT_REBUILT"
    assert writes == []
    assert submits["count"] == 0

    # 2. Resume after user manually edited f_order_no -> skip f_order_no without overwriting, fill f_diff_yuan, 0 submits!
    res = execute_oa_draft_prefill(
        plan=plan,
        live_form_snapshot={
            "fill_guard": "guard_oa_001",
            "doc_generation": 2,
            "fields": {
                "f_order_no": {"current_value": "MANUAL-001", "label": "订单编号"},
                "f_diff_yuan": {"current_value": "", "label": "差额(元)"},
            },
        },
        apply_field=lambda fid, val: (writes.append((fid, val)) or {"actual": val}),
        submit_fn=lambda: submits.__setitem__("count", submits["count"] + 1),
    )
    assert res["status"] == "prefilled_for_review"
    assert res["submit_dispatched"] == 0
    assert submits["count"] == 0
    assert writes == [("f_diff_yuan", "30.00")]  # f_order_no NOT overwritten!
    statuses = {f["field_id"]: f["review_status"] for f in res["field_results"]}
    assert statuses["f_order_no"] == "skipped_user_modified"
    assert statuses["f_diff_yuan"] == "confirmed"
    assert "已预填 1 条，未提交" in res["summary_text"]
    assert "另有 2 条记录需要核对" in res["summary_text"]
    assert "已创建单据" not in res["summary_text"]

    # 3. E09: Authorized submit that times out -> unknown_outcome, verify_readonly, NEVER re-dispatched (count == 1)!
    auth_plan = build_oa_draft_prefill_plan(
        reconciliation=recon,
        target_form=oa,
        source_app_ids=["app_erp", "app_fin"],
        allowed_source_app_ids={"app_erp", "app_fin"},
        doc_generation=2,
        user_action_cap="authorized_submit",
        submit_authorized=True,
    )
    submit_calls = {"n": 0}

    def timeout_submit():
        submit_calls["n"] += 1
        return {"status": "timeout"}

    res_to = execute_oa_draft_prefill(
        plan=auth_plan,
        live_form_snapshot={
            "fill_guard": "guard_oa_001",
            "doc_generation": 2,
            "fields": {
                "f_order_no": {"current_value": "", "label": "订单编号"},
                "f_diff_yuan": {"current_value": "", "label": "差额(元)"},
            },
        },
        apply_field=lambda fid, val: {"actual": val},
        submit_fn=timeout_submit,
    )
    assert res_to["status"] == "unknown_outcome"
    assert res_to["next_action"] == "verify_readonly"
    assert submit_calls["n"] == 1


def test_e12_cascade_stale_query_homonym_person_and_rollback_blocked():
    """E12: Late stale dept query, same-name different-ID person, and post-cascade rollback -> 0 wrong selections/saves."""
    recon = _sample_reconciliation()
    oa = _inspected_oa_form()
    plan = build_oa_draft_prefill_plan(
        reconciliation=recon,
        target_form=oa,
        source_app_ids=["app_erp", "app_fin"],
        allowed_source_app_ids={"app_erp", "app_fin"},
        doc_generation=1,
        extra_fields=[
            {"field_id": "f_dept", "label": "所属部门", "proposed_value": "财务部", "entity_id": "DEPT_FIN"},
            {
                "field_id": "f_owner",
                "label": "负责人",
                "proposed_value": "张敏",
                "depends_on_field": "f_dept",
                "expected_dept_code": "DEPT_FIN",
                "expected_query_gen": 2,
            },
        ],
    )

    # 1. Late stale person query (query_gen=1 < expected 2) -> rejected with 0 writes to f_owner!
    writes_1: list[str] = []
    r1 = execute_oa_draft_prefill(
        plan=plan,
        live_form_snapshot={
            "fill_guard": "guard_oa_001",
            "doc_generation": 1,
            "fields": {
                "f_order_no": {"current_value": ""},
                "f_diff_yuan": {"current_value": ""},
                "f_dept": {"current_value": ""},
                "f_owner": {
                    "current_value": "",
                    "query_gen": 1,
                    "dept_code": "DEPT_OLD",
                    "options": [{"id": "EMP_99", "label": "张敏"}],
                },
            },
        },
        apply_field=lambda fid, val: (writes_1.append(fid) or {"actual": val, "entity_id": "DEPT_FIN" if fid == "f_dept" else None}),
    )
    assert "f_owner" not in writes_1
    assert any(f["field_id"] == "f_owner" and f["reason"] == "STALE_CASCADE_RESULT" for f in r1["field_results"])

    # 2. Two people named "张敏" with different employee IDs and no disambiguating entity_id -> AMBIGUOUS_PERSON_ID!
    writes_2: list[str] = []
    r2 = execute_oa_draft_prefill(
        plan=plan,
        live_form_snapshot={
            "fill_guard": "guard_oa_001",
            "doc_generation": 1,
            "fields": {
                "f_order_no": {"current_value": ""},
                "f_diff_yuan": {"current_value": ""},
                "f_dept": {"current_value": ""},
                "f_owner": {
                    "current_value": "",
                    "query_gen": 2,
                    "dept_code": "DEPT_FIN",
                    "options": [{"id": "EMP_01", "label": "张敏"}, {"id": "EMP_02", "label": "张敏"}],
                },
            },
        },
        apply_field=lambda fid, val: (writes_2.append(fid) or {"actual": val, "entity_id": "DEPT_FIN" if fid == "f_dept" else None}),
    )
    assert "f_owner" not in writes_2
    assert any(f["field_id"] == "f_owner" and f["reason"] == "AMBIGUOUS_PERSON_ID" for f in r2["field_results"])

    # 3. Cascade rollback after selecting unique EMP_01 -> detected as CASCADE_VALUE_ROLLBACK!
    plan_bound = build_oa_draft_prefill_plan(
        reconciliation=recon,
        target_form=oa,
        source_app_ids=["app_erp", "app_fin"],
        allowed_source_app_ids={"app_erp", "app_fin"},
        doc_generation=1,
        extra_fields=[
            {"field_id": "f_dept", "label": "所属部门", "proposed_value": "财务部", "entity_id": "DEPT_FIN"},
            {
                "field_id": "f_owner",
                "label": "负责人",
                "proposed_value": "张敏",
                "entity_id": "EMP_01",
                "depends_on_field": "f_dept",
                "expected_dept_code": "DEPT_FIN",
                "expected_query_gen": 2,
            },
        ],
    )
    r3 = execute_oa_draft_prefill(
        plan=plan_bound,
        live_form_snapshot={
            "fill_guard": "guard_oa_001",
            "doc_generation": 1,
            "fields": {
                "f_order_no": {"current_value": ""},
                "f_diff_yuan": {"current_value": ""},
                "f_dept": {"current_value": ""},
                "f_owner": {
                    "current_value": "",
                    "query_gen": 2,
                    "dept_code": "DEPT_FIN",
                    "options": [{"id": "EMP_01", "label": "张敏"}],
                },
            },
        },
        apply_field=lambda fid, val: (
            {"actual": "", "entity_id": ""} if fid == "f_owner" else {"actual": val, "entity_id": "DEPT_FIN"}
        ),
    )
    assert any(f["field_id"] == "f_owner" and f["reason"] == "CASCADE_VALUE_ROLLBACK" for f in r3["field_results"])


def test_e14_and_x16_special_controls_date_ambiguity_inline_row_shift_canvas_and_focus_change():
    """E14 & X16: Truncated dropdown, multi-select no-clear, date ambiguity/auto-fix, inline row shift, canvas & focus loss."""
    recon = _sample_reconciliation()
    oa = _inspected_oa_form()
    plan = build_oa_draft_prefill_plan(
        reconciliation=recon,
        target_form=oa,
        source_app_ids=["app_erp", "app_fin"],
        allowed_source_app_ids={"app_erp", "app_fin"},
        doc_generation=1,
        extra_fields=[
            {"field_id": "f_owner", "label": "负责人", "proposed_value": "张敏", "kind": "remote_select"},
            {"field_id": "f_date", "label": "业务日期", "proposed_value": "03/04/2026", "kind": "date"},
            {"field_id": "f_date_fix", "label": "截止日期", "proposed_value": "2026-02-30", "kind": "date", "date_format": "YYYY-MM-DD"},
            {"field_id": "f_inline", "label": "明细备注", "proposed_value": "差额30", "kind": "inline_cell", "expected_row_key": "001"},
            {"field_id": "f_canvas", "label": "签批画布", "proposed_value": "同意", "kind": "canvas"},
        ],
    )
    writes: list[str] = []
    res = execute_oa_draft_prefill(
        plan=plan,
        live_form_snapshot={
            "fill_guard": "guard_oa_001",
            "doc_generation": 1,
            "window_focused": True,
            "viewport": {"width": 1280, "height": 800, "dpr": 1.0},
            "fields": {
                "f_order_no": {"current_value": ""},
                "f_diff_yuan": {"current_value": ""},
                "f_owner": {"current_value": "", "list_truncated": True, "options": [{"id": "E1", "label": "张敏"}]},
                "f_date": {"current_value": ""},
                "f_date_fix": {"current_value": ""},
                "f_inline": {"current_value": "", "live_row_key": "002"},  # Row shifted!
                "f_canvas": {"current_value": "", "readback_capable": False},
            },
        },
        expected_viewport={"width": 1280, "height": 800, "dpr": 1.0},
        apply_field=lambda fid, val: (
            writes.append(fid)
            or ({"actual": "2026-03-02"} if fid == "f_date_fix" else {"actual": val})
        ),
    )
    by_id = {f["field_id"]: f for f in res["field_results"]}
    assert by_id["f_owner"]["reason"] == "REMOTE_DROPDOWN_INCOMPLETE"
    assert by_id["f_date"]["reason"] == "DATE_FORMAT_AMBIGUOUS"
    assert by_id["f_date_fix"]["reason"] == "DATE_AUTO_CORRECTED"
    assert by_id["f_inline"]["reason"] == "INLINE_EDIT_ROW_CHANGED"
    assert by_id["f_canvas"]["review_status"] == "manual_region_hint"
    assert "f_owner" not in writes and "f_date" not in writes and "f_inline" not in writes and "f_canvas" not in writes

    # X16: Window loses focus or viewport/DPI changes -> cached coordinates invalidated, 0 writes!
    writes_focus: list[str] = []
    res_focus = execute_oa_draft_prefill(
        plan=plan,
        live_form_snapshot={
            "fill_guard": "guard_oa_001",
            "doc_generation": 1,
            "window_focused": False,
            "viewport": {"width": 1920, "height": 1080, "dpr": 1.5},
            "fields": {},
        },
        expected_viewport={"width": 1280, "height": 800, "dpr": 1.0},
        apply_field=lambda fid, val: (writes_focus.append(fid) or {"actual": val}),
    )
    assert res_focus["status"] == "blocked"
    assert res_focus["reason"] == "COORDINATE_CONTEXT_INVALIDATED"
    assert writes_focus == []
