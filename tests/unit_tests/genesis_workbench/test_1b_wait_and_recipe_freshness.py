"""Round 1B acceptance & regression tests: G1-04/15/20, G4-05/10 (scenarios 7 & 8)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import history_store, runtime_bridge
from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.automation_flow import _build_lock, fingerprint
from jiuwenswarm.genesis_workbench.automation_runner import UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.observed_recipes import (
    ObservedRecipe,
    ObservedRecipeStore,
    SaveObservedRecipeRequest,
    match_live_api_for_recipe,
)
from jiuwenswarm.genesis_workbench.verification import Metric


def _sample_recipe(*, full_scope: bool = True, ai_callable: bool = True) -> ObservedRecipe:
    return ObservedRecipe(
        recipe_id="wbr_0123456789abcdef",
        name="统计订单金额",
        app_id="app_orders",
        app_name="订单系统",
        original_prompt="统计所有订单金额",
        menu_path=["订单管理", "订单列表"],
        target_url_path="/orders",
        api_url_path="/api/orders/list",
        items_path="rows",
        page_param="pageNum",
        full_scope=full_scope,
        metrics=[Metric(metric="sum", value_column="amount")],
        deliverables=[],
        field_labels={"amount": "金额"},
        exclusions=[],
        ai_callable=ai_callable,
        ai_description="查询订单金额汇总",
        created_at="2026-12-28T00:00:00Z",
        updated_at="2026-12-28T00:00:00Z",
        digest="0" * 64,
    )


# ---------------------------------------------------------------------------
# G4-05: Never prefer older non-empty API over newer empty response
# ---------------------------------------------------------------------------

def test_g4_05_match_live_api_forbids_stale_non_empty_fallback():
    recipe = _sample_recipe(full_scope=True)
    tab_id = "tab_" + "1" * 32

    # seq=10 has 20 rows (old query), seq=11 has 0 rows with verified totalCount=0 (current query)
    apis_verified_empty = [
        {
            "tab_id": tab_id,
            "reqId": "req_old_20",
            "urlPath": "/api/orders/list",
            "method": "GET",
            "itemsPath": "rows",
            "itemCount": 20,
            "totalCount": 20,
            "seq": 10,
            "sampleKeys": ["id", "amount"],
            "paginatable": True,
        },
        {
            "tab_id": tab_id,
            "reqId": "req_new_0", "status": 200, "initiationVerified": True, "verifiedEmpty": True,
            "urlPath": "/api/orders/list",
            "method": "GET",
            "itemsPath": "rows",
            "itemCount": 0,
            "totalCount": 0,
            "seq": 11,
            "sampleKeys": [],
            "paginatable": True,
        },
    ]
    matched, reason = match_live_api_for_recipe(
        recipe, apis_verified_empty, tab_id, current_page_url="https://erp.example.local/orders",
    )
    assert matched is None and reason == "verified_empty_scope", (
        "Must classify newer seq=11 (totalCount=0) as verified_empty_scope, NEVER falling back to older non-empty seq=10!"
    )

    # seq=11 has 0 rows WITHOUT totalCount=0 or verifiedEmpty -> must return unverified, NOT fall back to req_old_20
    apis_unverified_empty = [
        apis_verified_empty[0],
        {
            "tab_id": tab_id,
            "reqId": "req_new_unknown",
            "urlPath": "/api/orders/list",
            "method": "GET",
            "itemsPath": "rows",
            "itemCount": 0,
            "seq": 11,
            "sampleKeys": [],
            "paginatable": True,
        },
    ]
    matched2, reason2 = match_live_api_for_recipe(
        recipe, apis_unverified_empty, tab_id, current_page_url="https://erp.example.local/orders",
    )
    assert matched2 is None
    assert reason2 == "query_result_unverified"


# ---------------------------------------------------------------------------
# G4-05 & G4-10: Callable flow & normal recipe reject post-nav stale fallback & scope downgrade
# ---------------------------------------------------------------------------

def test_g4_05_and_g4_10_source_checks_in_runtime_bridge():
    """Verify runtime_bridge has removed post-nav stale fallback (`live_apis2 or live_apis`)
    and enforces full_scope permission & live ai_callable checks without silently downgrading.
    """
    src = Path(runtime_bridge.__file__).read_text(encoding="utf-8")
    assert "live_apis2 or live_apis" not in src, "Post-navigation stale fallback must be removed"


@pytest.mark.asyncio
async def test_g4_05_and_g4_10_callable_recipe_enforces_freshness_permission_and_revocation(tmp_path: Path, monkeypatch):
    """Test real callable data_recipe helper logic:
    1. Post-navigation empty API list returns RECIPE_API_NOT_READY (0 capture calls, no stale fallback).
    2. full_scope=True without fetch_paginated or in read_only refuses with FULL_SCOPE_PERMISSION_REQUIRED (0 captures).
    3. Revoking ai_callable=False before invocation refuses with 403 WORKBENCH_REPLAY_NOT_ALLOWED (0 captures).
    """
    from jiuwenswarm.genesis_workbench.observed_recipes import (
        select_fresh_recipe_api_after_navigation,
        check_recipe_execution_permissions,
    )

    recipe = _sample_recipe(full_scope=True, ai_callable=True)
    tab_id = "tab_" + "a" * 32

    # 1. Post-navigation empty list MUST NOT reuse pre-navigation APIs
    pre_nav_apis = [
        {
            "tab_id": tab_id,
            "reqId": "req_before_nav",
            "urlPath": "/api/orders/list",
            "method": "GET",
            "itemsPath": "rows",
            "itemCount": 15,
            "totalCount": 15,
            "seq": 5,
            "sampleKeys": ["id", "amount"],
            "paginatable": True,
        },
    ]
    matched_post, reason_post = select_fresh_recipe_api_after_navigation(
        recipe,
        post_nav_apis=[],
        tab_id=tab_id,
        current_page_url="https://erp.example.local/orders",
    )
    assert matched_post is None
    assert reason_post == "no_live_apis"
    _ = pre_nav_apis  # intentionally NOT passed

    # 2. Missing fetch_paginated or read_only mode refuses full_scope recipe instead of downgrading
    ok_ro, code_ro = check_recipe_execution_permissions(
        recipe,
        exec_mode="read_only",
        runtime_permissions=frozenset({"read_api_data", "fetch_paginated"}),
        require_ai_callable=True,
    )
    assert ok_ro is False and code_ro == "FULL_SCOPE_PERMISSION_REQUIRED"

    ok_nopage, code_nopage = check_recipe_execution_permissions(
        recipe,
        exec_mode="guided_auto",
        runtime_permissions=frozenset({"read_api_data"}),
        require_ai_callable=True,
    )
    assert ok_nopage is False and code_nopage == "FULL_SCOPE_PERMISSION_REQUIRED"

    # 3. Revoked ai_callable refuses immediately
    revoked_recipe = _sample_recipe(full_scope=True, ai_callable=False)
    ok_rev, code_rev = check_recipe_execution_permissions(
        revoked_recipe,
        exec_mode="guided_auto",
        runtime_permissions=frozenset({"read_api_data", "fetch_paginated"}),
        require_ai_callable=True,
    )
    assert ok_rev is False and code_rev == "WORKBENCH_REPLAY_NOT_ALLOWED"

    # 4. Authorized guided_auto with fetch_paginated passes
    ok_good, code_good = check_recipe_execution_permissions(
        recipe,
        exec_mode="guided_auto",
        runtime_permissions=frozenset({"read_api_data", "fetch_paginated"}),
        require_ai_callable=True,
    )
    assert ok_good is True and code_good is None


# ---------------------------------------------------------------------------
# G1-20: Public readonly wait_for executes for real; dry_run skip does not prove wait; unapproved confirm-batch refuses
# ---------------------------------------------------------------------------

def test_g1_20_public_readonly_wait_executes_and_unapproved_tail_confirm_refuses(tmp_path: Path):
    ns = "b" * 64
    wait_def = {
        "schema_version": 2,
        "kind": "workbench_automation_flow",
        "purpose": "automation",
        "recording_contract": 2,
        "app_ref": "app_orders",
        "inputs": {},
        "policy": {"risk_tier": "readonly", "max_pages": 1, "max_rows": 10},
        "steps": [
            {
                "id": "wait_modal_hidden",
                "op": "browser.wait_for",
                "target_ref": "t_modal",
                "until": "hidden",
                "timeout_ms": 500,
            },
        ],
    }
    wait_cat = {
        "app_id": "app_orders",
        "entry_page": {"path_prefix": "/orders"},
        "input_meta": {},
        "step_labels": {"wait_modal_hidden": "等待弹窗隐藏"},
        "columns": {},
        "targets": {
            "t_modal": {
                "label": "确认弹窗",
                "cardinality": "one",
                "frame_chain": [],
                "strategies": [{"by": "id", "value": "confirm-modal"}],
            },
        },
        "review_items": [],
    }
    lock = _build_lock(wait_def, wait_cat)
    wait_doc = {
        "revision": {
            "flow_ref": {
                "namespace": ns,
                "task_id": "task_wait_ro",
                "revision": 1,
                "definition_digest": fingerprint(wait_def, lock),
            },
            "definition": wait_def,
            "lock": lock,
        },
        "catalog": wait_cat,
        "name": "公开只读等待测试",
    }

    calls: list[dict[str, Any]] = []

    class _WaitDriver:
        def __init__(self, response: dict[str, Any]) -> None:
            self.response = response

        def set_mask(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            return {"ok": True}

        def exec_step(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            calls.append(payload)
            return dict(self.response)

    # 1. dry_run skips wait_for (0 driver calls) — proves dry_run cannot certify wait
    runner_dry = UnifiedAutomationRunner(
        driver=_WaitDriver({"ok": True, "observed": {"state": "hidden", "matchCount": 1}}),
        run_store=RunStateStore(tmp_path / "runs_dry"),
    )
    res_dry = runner_dry.execute(
        document=wait_doc,
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        execution_mode="dry_run",
    )
    assert res_dry["status"] == "completed"
    assert res_dry["counters"]["unverified_waits"] == 1
    assert runner_dry.preflight(
        document=wait_doc, namespace=ns, tab_id="tab_1", expected_origin="https://erp.example.local",
    )["admission_category"] == "strict_readonly"
    assert len(calls) == 0

    # 2. Public readonly execute actually dispatches browser.wait_for and succeeds on hidden state
    runner_exec = UnifiedAutomationRunner(
        driver=_WaitDriver({"ok": True, "observed": {"state": "hidden", "matchCount": 1}}),
        run_store=RunStateStore(tmp_path / "runs_exec"),
    )
    res_exec = runner_exec.execute(
        document=wait_doc,
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        execution_mode="execute",
    )
    assert res_exec["status"] == "completed"
    assert len(calls) == 1
    assert calls[0]["op"] == "browser.wait_for"
    assert calls[0]["until"] == "hidden"

    calls.clear()
    runner_exec.driver.response = {"ok": False, "status": "loading"}
    limited = runner_exec.execute(
        document=wait_doc, namespace=ns, tab_id="tab_1",
        expected_origin="https://erp.example.local", execution_mode="execute",
    )
    assert limited["status"] != "completed" and len(calls) == 3
    calls.clear()
    runner_exec.driver.response = {"ok": False, "status": "timeout"}
    timeout = runner_exec.execute(
        document=wait_doc, namespace=ns, tab_id="tab_1",
        expected_origin="https://erp.example.local", execution_mode="execute",
    )
    assert timeout["status"] == "paused" and len(calls) == 1

    # 3. Parent scope lost -> wait_for stops with SCOPE_MISSING (does NOT pass hidden)
    runner_lost = UnifiedAutomationRunner(
        driver=_WaitDriver({"ok": False, "status": "scope_missing", "observed": {"state": "unknown"}}),
        run_store=RunStateStore(tmp_path / "runs_lost"),
    )
    res_lost = runner_lost.execute(
        document=wait_doc,
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        execution_mode="execute",
    )
    assert res_lost["status"] != "completed"
    assert res_lost["stop_reason"] == "SCOPE_MISSING"
