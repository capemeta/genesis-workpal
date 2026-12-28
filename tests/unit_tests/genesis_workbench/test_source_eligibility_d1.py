"""D-1 source eligibility, recipe drift isolation, restricted network/POST boundaries, and native file input tests.

Covers D01, D02, D03, and D04 (input part) using synthetic purchase-order payable vs. paid fixtures.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.observed_recipes import ObservedRecipe, match_live_api_for_recipe
from jiuwenswarm.genesis_workbench.table_ingest import import_table
from jiuwenswarm.genesis_workbench.task_planning import (
    TabReadPlan,
    resolve_source_candidates,
    select_tab_source,
    try_select_tab_source_deterministically,
)


def test_d01_wrong_scope_official_api_excluded_even_when_sole_list():
    """D01: Official API restricted to 'my orders' when task requires 'company-wide orders' MUST be excluded (0 collections)."""
    candidates = [
        {
            "source_ref": "api_my_orders",
            "kind": "official_api",
            "alias": "orders",
            "tab_id": "tab_orders",
            "object_match": True,
            "fields": ["order_no", "payable_yuan", "acceptance_status"],
            "allowed": True,
            "can_traverse": True,
            "scope_match": False,  # Only "my orders", NOT company-wide!
            "snapshot_capable": True,
            "freshness": "live",
            "reason": "scope_restricted_to_self",
        },
        {
            "source_ref": "export_company_orders",
            "kind": "native_export",
            "alias": "orders",
            "tab_id": "tab_orders",
            "object_match": True,
            "fields": ["order_no", "payable_yuan", "acceptance_status"],
            "allowed": True,
            "can_traverse": True,
            "scope_match": True,
            "snapshot_capable": True,
            "freshness": "live",
            "reason": "",
        },
    ]
    res = resolve_source_candidates(
        candidates,
        required_full=True,
        allowed_permissions={"fetch_paginated", "read_file"},
        exec_mode="guided_auto",
        required_fields=("order_no", "payable_yuan"),
    )
    assert res["selected"]["source_ref"] == "export_company_orders"
    rejected_ids = {item["source_ref"]: item["reject_reason"] for item in res["rejected"]}
    assert rejected_ids["api_my_orders"] == "SCOPE_MISMATCH"

    # When ONLY the wrong-scope official API exists -> 0 selected, must clarify/stop!
    sole_wrong = resolve_source_candidates(
        [candidates[0]],
        required_full=True,
        allowed_permissions={"fetch_paginated"},
        exec_mode="guided_auto",
        required_fields=("order_no", "payable_yuan"),
    )
    assert sole_wrong["selected"] is None
    assert sole_wrong["action"] == "clarify_or_stop"

    # Deterministic tab selector also refuses wrong-scope / dictionary / observationOnly APIs
    plan = TabReadPlan(alias="orders", app_hint="采购系统", goal_hint="全公司本月已验收订单", full_scope=True)
    wrong_scope_apis = [
        {
            "tab_id": "tab_orders",
            "reqId": "req_my_only",
            "urlPath": "/api/orders/my",
            "method": "GET",
            "itemsPath": "data.items",
            "itemCount": 20,
            "scope_match": False,
        },
    ]
    assert try_select_tab_source_deterministically(plan, "tab_orders", wrong_scope_apis, []) is None


def test_d02_recipe_field_drift_keeps_old_recipe_immutable_and_prevents_mixing():
    """D02: Drifted recipe fails verification without mutating saved recipe; rebinding uses an independent source."""
    from jiuwenswarm.genesis_workbench.task_planning import Metric

    recipe = ObservedRecipe(
        recipe_id="wbr_0123456789abcdef",
        app_id="app_erp",
        name="采购订单列表",
        original_prompt="统计本月采购订单应付金额",
        target_url_path="/erp/orders",
        api_url_path="/api/erp/orders",
        items_path="data.list",
        full_scope=True,
        page_param="page",
        field_labels={"order_no": "订单编号", "payable_yuan": "应付金额"},
        metrics=[Metric(metric="sum", value_column="payable_yuan", group_column="order_no")],
        deliverables=[],
        exclusions=[],
        created_at="2026-12-28T00:00:00Z",
        updated_at="2026-12-28T00:00:00Z",
        digest="a" * 64,
    )
    snapshot_before = deepcopy(recipe.model_dump())

    # Live API drifted: payable_yuan renamed to payable_amount_cny
    drifted_apis = [
        {
            "tab_id": "tab_erp",
            "reqId": "req_new_1",
            "urlPath": "/api/erp/orders",
            "method": "GET",
            "itemsPath": "data.list",
            "itemCount": 15,
            "paginatable": True,
            "sampleKeys": ["order_no", "payable_amount_cny"],
            "schemaTruncated": False,
        },
    ]
    matched, reason = match_live_api_for_recipe(
        recipe,
        drifted_apis,
        "tab_erp",
        current_page_url="https://erp.local/erp/orders",
    )
    assert matched is None
    assert reason is not None and reason.startswith("missing_fields:payable_yuan")
    # Old recipe was NOT mutated in place!
    assert recipe.model_dump() == snapshot_before


@pytest.mark.asyncio
async def test_d03_unauthorized_get_page_tap_and_observed_post_blocked():
    """D03: Unauthorized GET template, page_tap self-reported response, and observed POST cannot replay (0 extra requests)."""
    plan = TabReadPlan(alias="payments", app_hint="财务系统", goal_hint="全部付款流水", full_scope=True)
    # 1. page_tap self-reported API & POST API without complete observed chain must be rejected by deterministic selector
    risky_apis = [
        {
            "tab_id": "tab_fin",
            "reqId": "req_tap",
            "urlPath": "/api/payments/list",
            "method": "GET",
            "source": "page_tap",
            "itemsPath": "rows",
            "itemCount": 20,
        },
        {
            "tab_id": "tab_fin",
            "reqId": "req_post",
            "urlPath": "/api/payments/query",
            "method": "POST",
            "itemsPath": "rows",
            "itemCount": 20,
            "observationOnly": True,
        },
    ]
    assert try_select_tab_source_deterministically(plan, "tab_fin", risky_apis, []) is None

    # 2. Candidate resolver rejects unauthorized GET (read_only / missing fetch_paginated), page_tap, and POST replay
    candidates = [
        {
            "source_ref": "get_no_perm",
            "kind": "observed_api",
            "alias": "payments",
            "tab_id": "tab_fin",
            "method": "GET",
            "object_match": True,
            "fields": ["payment_id", "source_order_no", "net_paid_fen"],
            "allowed": True,
            "can_traverse": True,
            "scope_match": True,
            "snapshot_capable": False,
            "freshness": "live",
        },
        {
            "source_ref": "page_tap_api",
            "kind": "observed_api",
            "alias": "payments",
            "tab_id": "tab_fin",
            "method": "GET",
            "source": "page_tap",
            "object_match": True,
            "fields": ["payment_id", "source_order_no", "net_paid_fen"],
            "allowed": True,
            "can_traverse": True,
            "scope_match": True,
            "snapshot_capable": False,
            "freshness": "live",
        },
        {
            "source_ref": "observed_post",
            "kind": "observed_api",
            "alias": "payments",
            "tab_id": "tab_fin",
            "method": "POST",
            "observation_only": True,
            "object_match": True,
            "fields": ["payment_id", "source_order_no", "net_paid_fen"],
            "allowed": True,
            "can_traverse": False,
            "scope_match": True,
            "snapshot_capable": False,
            "freshness": "live",
        },
    ]
    res = resolve_source_candidates(
        candidates,
        required_full=True,
        allowed_permissions=set(),  # No fetch_paginated!
        exec_mode="read_only",
        required_fields=("payment_id", "source_order_no"),
    )
    assert res["selected"] is None
    reasons = {r["source_ref"]: r["reject_reason"] for r in res["rejected"]}
    assert reasons["get_no_perm"] == "PERMISSION_DENIED"
    assert reasons["page_tap_api"] == "PAGE_TAP_UNTRUSTED"
    assert reasons["observed_post"] == "POST_REPLAY_BLOCKED"

    # 3. select_tab_source MUST NOT silently downgrade full_scope to all_pages=False when allow_all_pages=False!
    class _StubModel:
        async def invoke(self, *args: Any, **kwargs: Any) -> Any:
            return type(
                "Resp",
                (),
                {
                    "content": '{"action":"select","source":{"kind":"api","tab_id":"tab_fin","req_id":"req_get","all_pages":true}}',
                },
            )()

    ctx = {
        "tab": "tab_fin",
        "url": "https://fin.local/payments",
        "apis": [{"tab_id": "tab_fin", "reqId": "req_get", "urlPath": "/api/payments", "method": "GET"}],
        "tables": [],
    }
    choice = await select_tab_source(_StubModel(), plan, ctx, allow_all_pages=False)
    assert isinstance(choice, str) and ("权限" in choice or "全量" in choice or "受限" in choice)


def test_d04_input_native_file_preserves_leading_zeros_excludes_summary_and_flags_truncation(tmp_path: Path):
    """D04 (input): Authorized CSV keeps leading zeros, excludes summary rows, flags truncation vs expected total, rejects outside paths."""
    session = tmp_path / "session"
    session.mkdir()
    csv_file = session / "payments_export.csv"
    csv_file.write_text(
        "payment_id,source_order_no,net_paid_fen,posting_status\n"
        "P001,001,3000,POSTED\n"
        "P002,001,4000,POSTED\n"
        "合计,,7000,\n",
        encoding="utf-8",
    )
    meta, file_meta, sample = import_table(
        session,
        "app_fin",
        str(csv_file),
        "财务付款导出",
        None,
        Event(),
        exclude_summary_rows=True,
    )
    assert meta["coverage"]["status"] == "unknown"
    assert meta["coverage"]["reason"] == "FILE_SCOPE_ONLY"
    assert file_meta["row_count"] == 2
    assert file_meta["summary_rows_excluded"] == 1
    assert file_meta["truncated"] is False
    # Leading zeros preserved verbatim as strings!
    assert [r["source_order_no"] for r in sample] == ["001", "001"]

    # Truncated export (file has 2 rows, page declared 13240 rows) -> MUST flag EXPORT_TRUNCATED!
    meta_trunc, file_meta_trunc, _ = import_table(
        session,
        "app_fin",
        str(csv_file),
        "截断导出",
        None,
        Event(),
        exclude_summary_rows=True,
        expected_total_rows=13240,
    )
    assert file_meta_trunc["truncated"] is True
    assert meta_trunc["coverage"]["status"] == "partial"
    assert meta_trunc["coverage"]["reason"] == "EXPORT_TRUNCATED"

    # Forbidden file type rejected
    bad_script = session / "evil.exe"
    bad_script.write_bytes(b"MZ")
    with pytest.raises(WorkbenchError) as exc_info:
        import_table(session, "app_fin", str(bad_script), "bad", None, Event())
    assert exc_info.value.code == "FORBIDDEN_FILE_TYPE"
