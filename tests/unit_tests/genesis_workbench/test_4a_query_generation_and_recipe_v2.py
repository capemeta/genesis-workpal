"""Round 4A verification: Hash business routing, query generation, verified empty, v2 writer guard & unified selection.

Covers G4-01..G4-12 and scenarios 4, 8, 13, 14.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.observed_recipes import (
    ObservedRecipeStore,
    SaveObservedRecipeRequest,
    build_observed_recipe_candidate,
)
from jiuwenswarm.genesis_workbench.recipe_freshness import (
    canonical_query_scope_digest,
    normalize_page_route,
    page_route_matches_recipe,
    select_live_api_for_recipe,
)
from jiuwenswarm.genesis_workbench.runtime_bridge import _merge_profile_api_alignments
from jiuwenswarm.genesis_workbench.task_planning import api_catalog


def test_g4_01_and_g4_07_hash_business_routes_anchors_unknown_hashes_and_canonical_query_scope():
    """G4-01 & G4-07: Business Hash routes distinct, plain anchors ignored, unknown hashes blocked, query scope canonical."""
    r_orders = normalize_page_route("https://erp.local/index#/orders")
    r_refunds = normalize_page_route("https://erp.local/index#/refunds")
    r_anchor = normalize_page_route("https://erp.local/index#section-top")
    r_unknown = normalize_page_route("https://erp.local/index#?token=abc&bad=1")
    r_dyn_1 = normalize_page_route("https://erp.local/index#/orders/100234")
    r_dyn_2 = normalize_page_route("https://erp.local/index#/orders/999888")

    assert r_orders.hash_kind == "business_hash" and r_orders.route_key == "/index#/orders"
    assert r_refunds.hash_kind == "business_hash" and r_refunds.route_key == "/index#/refunds"
    assert r_orders.route_key != r_refunds.route_key
    assert r_anchor.hash_kind == "anchor" and r_anchor.route_key == "/index"
    assert r_unknown.hash_kind == "unknown"
    # Dynamic numeric segments templatize to {id} in saved template while remaining distinct in runtime route_key
    assert r_dyn_1.template_key == "/index#/orders/{id}"
    assert r_dyn_2.template_key == "/index#/orders/{id}"
    assert r_dyn_1.route_key != r_dyn_2.route_key

    # Matching against saved v2 route template
    ok_o, _, _ = page_route_matches_recipe(
        recipe_route_template="/index#/orders", recipe_target_url_path="/index", current_page_url="https://erp.local/index#/orders?status=paid",
    )
    ok_r, err_r, _ = page_route_matches_recipe(
        recipe_route_template="/index#/orders", recipe_target_url_path="/index", current_page_url="https://erp.local/index#/refunds",
    )
    ok_u, err_u, _ = page_route_matches_recipe(
        recipe_route_template="/index#/orders", recipe_target_url_path="/index", current_page_url="https://erp.local/index#?bad=1",
    )
    # Legacy v1 recipe on generic /index shell cannot distinguish business hash routes -> requires rebind (G4-09)
    ok_v1, err_v1, _ = page_route_matches_recipe(
        recipe_route_template="", recipe_target_url_path="/index", current_page_url="https://erp.local/index#/orders",
    )
    assert ok_o is True
    assert ok_r is False and err_r == "page_path_mismatch"
    assert ok_u is False and err_u == "unknown_hash_route"
    assert ok_v1 is False and err_v1 == "hash_route_rebind_required"

    # G4-07: Canonical query scope digest preserves bare vs empty, empty nonce vs value nonce, duplicate keys, excludes page params
    d_p1, s_p1 = canonical_query_scope_digest("https://erp.local/api/orders?status=paid&page=1&pageSize=20&_t=111")
    d_p2, s_p2 = canonical_query_scope_digest("https://erp.local/api/orders?status=paid&page=2&pageSize=20&_t=999")
    assert d_p1 == d_p2 and s_p1 == s_p2  # Same query across page turn & different nonce!

    d_bare, _ = canonical_query_scope_digest("https://erp.local/api/orders?flag")
    d_empty, _ = canonical_query_scope_digest("https://erp.local/api/orders?flag=")
    assert d_bare != d_empty

    d_nonce_empty, _ = canonical_query_scope_digest("https://erp.local/api/orders?_csrf=")
    d_nonce_val, _ = canonical_query_scope_digest("https://erp.local/api/orders?_csrf=abc")
    assert d_nonce_empty != d_nonce_val

    d_dup1, _ = canonical_query_scope_digest("https://erp.local/api/orders?tag=a&tag=b")
    d_dup2, _ = canonical_query_scope_digest("https://erp.local/api/orders?tag=b&tag=a")
    assert d_dup1 != d_dup2

    _, sort_a = canonical_query_scope_digest("https://erp.local/api/orders?sort=amount&dir=asc")
    _, sort_d = canonical_query_scope_digest("https://erp.local/api/orders?sort=amount&dir=desc")
    assert sort_a != sort_d


def test_g4_02_03_04_05_06_08_10_12_unified_selection_freshness_empty_schema_and_alignment(tmp_path: Path):
    """G4-02..06, G4-08, G4-10, G4-12: Unified selector handles late responses, verified empty, truncation, schema & permissions."""
    store = ObservedRecipeStore(tmp_path, owner_key="op-4a", app_id="app_erp")
    recipe = store.save(SaveObservedRecipeRequest.model_validate({
        "name": "订单按状态统计",
        "app_id": "app_erp",
        "original_prompt": "统计本月订单金额并导出Excel",
        "menu_path": ["订单中心", "订单列表"],
        "target_url_path": "/index#/orders",
        "api_url_path": "/api/orders/list",
        "items_path": "rows",
        "full_scope": True,
        "metrics": [{"metric": "sum", "group_column": "order_status", "value_column": "amount"}],
        "deliverables": ["xlsx"],
        "field_labels": {"order_status": "状态", "amount": "金额"},
    }))
    assert recipe.version == 2
    assert recipe.target_route_template == "/index#/orders"

    # G4-03: Late slow response from Query 1 (seq=99, startSeq=1, queryGen=1) MUST NOT beat Query 2 (seq=10, startSeq=2, queryGen=2)!
    apis_ooo = [
        {
            "reqId": "req_old_slow", "tab_id": "tab_1", "method": "GET", "urlPath": "/api/orders/list",
            "itemsPath": "rows", "itemCount": 20, "totalCount": 20, "paginatable": True,
            "seq": 99, "startSeq": 1, "documentGeneration": 1, "queryGeneration": 1, "initiationVerified": True,
            "sampleKeys": ["order_status", "amount"],
        },
        {
            "reqId": "req_new_fast", "tab_id": "tab_1", "method": "GET", "urlPath": "/api/orders/list",
            "itemsPath": "rows", "itemCount": 5, "totalCount": 5, "paginatable": True,
            "seq": 10, "startSeq": 2, "documentGeneration": 1, "queryGeneration": 2, "initiationVerified": True,
            "sampleKeys": ["order_status", "amount"],
        },
    ]
    sel_ooo = select_live_api_for_recipe(
        recipe, apis_ooo, "tab_1", current_page_url="https://erp.local/index#/orders",
        exec_mode="guided_auto", runtime_permissions={"read_api_data", "fetch_paginated"},
    )
    assert sel_ooo.ok and sel_ooo.matched_api["reqId"] == "req_new_fast"

    # G4-02: Filter switches from 20 rows (gen=1) to verified 0 rows (gen=2, totalCount=0) -> verified_empty, NEVER falls back to old 20!
    apis_empty = [
        apis_ooo[0],
        {
            "reqId": "req_new_zero", "tab_id": "tab_1", "method": "GET", "urlPath": "/api/orders/list",
            "itemsPath": "rows", "itemCount": 0, "totalCount": 0, "status": 200, "paginatable": True,
            "seq": 11, "startSeq": 3, "documentGeneration": 1, "queryGeneration": 2,
            "initiationVerified": True, "verifiedEmpty": True, "sampleKeys": [],
        },
    ]
    sel_empty = select_live_api_for_recipe(
        recipe, apis_empty, "tab_1", current_page_url="https://erp.local/index#/orders",
        exec_mode="guided_auto", runtime_permissions={"read_api_data", "fetch_paginated"},
    )
    assert sel_empty.status == "verified_empty"
    assert sel_empty.matched_api is None
    for invalid in ({"itemCount": None}, {"status": 500}, {"status": None}, {"source": "page_tap"},
                    {"initiationVerified": None}, {"currentQuery": False}, {"totalConflict": True}):
        decision = select_live_api_for_recipe(
            recipe, [{**apis_empty[-1], **invalid}], "tab_1", current_page_url="https://erp.local/index#/orders",
        )
        assert decision.status not in {"matched", "verified_empty"}

    # Unverified empty (no totalCount=0 proof) -> scope_unverified
    apis_unver_empty = [{
        "reqId": "req_empty_no_total", "tab_id": "tab_1", "method": "GET", "urlPath": "/api/orders/list",
        "itemsPath": "rows", "itemCount": 0, "totalCount": None, "status": 200, "paginatable": True,
        "seq": 12, "startSeq": 4, "documentGeneration": 1, "queryGeneration": 3, "initiationVerified": True,
    }]
    sel_unver = select_live_api_for_recipe(
        recipe, apis_unver_empty, "tab_1", current_page_url="https://erp.local/index#/orders",
    )
    assert sel_unver.status == "scope_unverified" and sel_unver.reason == "query_result_unverified"

    # G4-12: Missing initiationVerified=False -> scope_unverified, NEVER matched!
    apis_no_init = [{**apis_ooo[1], "initiationVerified": False}]
    sel_no_init = select_live_api_for_recipe(
        recipe, apis_no_init, "tab_1", current_page_url="https://erp.local/index#/orders",
    )
    assert sel_no_init.status == "scope_unverified" and sel_no_init.reason == "initiation_unverified"

    # G4-12: api_catalog strips forged queryGeneration from page_tap entries!
    sanitized_cat = api_catalog("tab_1", [{
        "reqId": "tap_forged", "method": "GET", "urlPath": "/api/orders/list", "itemsPath": "rows",
        "itemCount": 5, "source": "page_tap", "queryGeneration": 999, "initiationVerified": True, "verifiedEmpty": True,
    }], [])
    assert len(sanitized_cat) == 1
    assert "queryGeneration" not in sanitized_cat[0]
    assert "initiationVerified" not in sanitized_cat[0]
    assert "verifiedEmpty" not in sanitized_cat[0]

    # G4-04: _merge_profile_api_alignments NEVER leaks metadata by (method, urlPath) across different reqIds!
    merged = _merge_profile_api_alignments(
        [{"reqId": "req_dept_B", "method": "GET", "urlPath": "/api/orders/list"}],
        [{"reqId": "req_dept_A", "method": "GET", "urlPath": "/api/orders/list", "schemaTruncated": True, "nonScalarKeys": ["amount"], "tableAlignment": {"score": 1.0}}],
    )
    assert len(merged) == 1
    assert "schemaTruncated" not in merged[0]
    assert "nonScalarKeys" not in merged[0]
    assert "tableAlignment" not in merged[0]

    # G4-06: Non-scalar, truncated sample, and ambiguous same-display-label column detection
    sel_ns = select_live_api_for_recipe(
        recipe, [{**apis_ooo[1], "nonScalarKeys": ["amount"]}], "tab_1",
        current_page_url="https://erp.local/index#/orders",
    )
    assert sel_ns.status == "schema_drift" and "non_scalar_field" in (sel_ns.reason or "")

    sel_trunc = select_live_api_for_recipe(
        recipe, [{**apis_ooo[1], "sampleKeys": ["amount"], "schemaTruncated": True}], "tab_1",
        current_page_url="https://erp.local/index#/orders",
    )
    assert sel_trunc.status == "scope_unverified" and sel_trunc.reason == "schema_sample_truncated"

    sel_ambig = select_live_api_for_recipe(
        recipe,
        [{
            **apis_ooo[1],
            "sampleKeys": ["order.status", "payment.status", "amount"],
            "columnLabels": {"order.status": "状态", "payment.status": "状态", "amount": "金额"},
        }],
        "tab_1",
        current_page_url="https://erp.local/index#/orders",
    )
    assert sel_ambig.status == "ambiguous_field"
    assert set(sel_ambig.ambiguous_columns) == {"order.status", "payment.status"}

    # G4-10: Permission checks (missing fetch_paginated or revoked ai_callable)
    sel_perm = select_live_api_for_recipe(
        recipe, apis_ooo, "tab_1", current_page_url="https://erp.local/index#/orders",
        exec_mode="read_only", runtime_permissions={"read_api_data"},
    )
    assert sel_perm.status == "permission_denied" and sel_perm.reason == "FULL_SCOPE_PERMISSION_REQUIRED"

    revoked = store.set_ai_callable(recipe.recipe_id, ai_callable=False)
    sel_ai = select_live_api_for_recipe(
        revoked, apis_ooo, "tab_1", current_page_url="https://erp.local/index#/orders",
        exec_mode="guided_auto", runtime_permissions={"read_api_data", "fetch_paginated"},
        require_ai_callable=True,
    )
    assert sel_ai.status == "permission_denied" and sel_ai.reason == "WORKBENCH_REPLAY_NOT_ALLOWED"


def test_g4_11_v1_v2_mixed_store_writer_protection_and_replace_concurrency(tmp_path: Path):
    """G4-11: Unknown version in recipes.json blocks ALL whole-file writers; stale expected_digest conflict rejected."""
    store = ObservedRecipeStore(tmp_path, owner_key="op-v2", app_id="app_erp")
    r_v1 = store.save(SaveObservedRecipeRequest.model_validate({
        "name": "旧版订单统计",
        "app_id": "app_erp",
        "original_prompt": "统计订单",
        "target_url_path": "/orders",
        "api_url_path": "/api/orders/list",
        "items_path": "rows",
        "metrics": [{"metric": "count"}],
    }))
    assert r_v1.version == 1

    r_v2 = store.save(SaveObservedRecipeRequest.model_validate({
        "name": "新版Hash订单统计",
        "app_id": "app_erp",
        "original_prompt": "统计已付款订单",
        "target_url_path": "/index#/orders",
        "api_url_path": "/api/orders/list",
        "items_path": "rows",
        "scope_mode": "fixed_constraints",
        "fixed_scope_filters": {"status": "paid"},
        "metrics": [{"metric": "count"}],
    }))
    assert r_v2.version == 2
    assert r_v2.scope_mode == "fixed_constraints"

    # Concurrent replace with expected_digest -> exactly 1 succeeds, 1 raises WORKBENCH_RECIPE_CONFLICT
    def try_replace(i: int) -> str:
        try:
            store.save(SaveObservedRecipeRequest.model_validate({
                "name": f"并发更新-{i}",
                "app_id": "app_erp",
                "original_prompt": "统计已付款订单",
                "target_url_path": "/index#/orders",
                "api_url_path": "/api/orders/list",
                "items_path": "rows",
                "scope_mode": "fixed_constraints",
                "fixed_scope_filters": {"status": "paid"},
                "metrics": [{"metric": "count"}],
                "replace_recipe_id": r_v2.recipe_id,
                "expected_digest": r_v2.digest if i else None,
            }))
            return "ok"
        except WorkbenchError as exc:
            return exc.code

    assert try_replace(0) == "WORKBENCH_RECIPE_CONFLICT"
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(try_replace, [1, 2]))
    assert outcomes.count("ok") == 1
    assert outcomes.count("WORKBENCH_RECIPE_CONFLICT") == 1

    # Inject an unknown future version (version: 99) into recipes.json
    recipes_file = store.root / "recipes.json"
    raw_list = json.loads(recipes_file.read_text(encoding="utf-8"))
    raw_list.append({"version": 99, "recipe_id": "wbr_ffffffffffffffff", "name": "future"})
    recipes_file.write_text(json.dumps(raw_list, ensure_ascii=False), encoding="utf-8")
    before_bytes = recipes_file.read_bytes()

    # Readers still return known valid v1 & v2 entries safely
    listed = store.list_recipes()
    assert len(listed) == 2

    # ALL mutating writers MUST refuse whole-file rewrite and keep recipes.json untouched!
    with pytest.raises(WorkbenchError) as exc_mark:
        store.mark_run(r_v1.recipe_id)
    assert exc_mark.value.code == "WORKBENCH_RECIPE_STORE_UNSUPPORTED_VERSION"

    with pytest.raises(WorkbenchError) as exc_del:
        store.delete(r_v1.recipe_id)
    assert exc_del.value.code == "WORKBENCH_RECIPE_STORE_UNSUPPORTED_VERSION"

    with pytest.raises(WorkbenchError) as exc_ai:
        store.set_ai_callable(r_v1.recipe_id, ai_callable=False)
    assert exc_ai.value.code == "WORKBENCH_RECIPE_STORE_UNSUPPORTED_VERSION"

    with pytest.raises(WorkbenchError) as exc_save:
        store.save(SaveObservedRecipeRequest.model_validate({
            "name": "新任务",
            "app_id": "app_erp",
            "original_prompt": "统计订单",
            "api_url_path": "/api/orders/list",
            "metrics": [{"metric": "count"}],
        }))
    assert exc_save.value.code == "WORKBENCH_RECIPE_STORE_UNSUPPORTED_VERSION"

    assert recipes_file.read_bytes() == before_bytes
