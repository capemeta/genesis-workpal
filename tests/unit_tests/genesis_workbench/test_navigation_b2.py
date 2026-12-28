"""B-2 navigation explicit parent-path protection (B02) and upgrade_batch non-button pagination tests."""

from __future__ import annotations

import pytest

from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    apply_automation_revision,
)
from jiuwenswarm.genesis_workbench.navigation.engine import NavigationEngine
from test_automation_m2_m3 import _compile_single_submit_doc
from test_workbench_navigation_engine import FakePrimitives, ORIGIN, _candidate, _scan


@pytest.mark.asyncio
async def test_b02_explicit_parent_mismatch_never_auto_clicks_other_parent_leaf():
    """When user explicitly asks for 财务 > 申请列表, a lone visible 采购 > 申请列表 MUST get 0 clicks."""
    # Scenario A: 财务 is already expanded (or has no collapsed toggle), only 采购 > 申请列表 is visible.
    scan = _scan(1, [
        _candidate("c_caigou", "采购", kind="toggle", visible=True, expanded=True),
        _candidate("c_caiwu", "财务", kind="toggle", visible=True, expanded=True),
        _candidate(
            "c_wrong_leaf", "申请列表", kind="link", visible=True,
            path=["采购"], href_path="/procurement/apply",
        ),
    ])
    prim = FakePrimitives([scan])
    eng = NavigationEngine(prim, origin=ORIGIN)

    res = await eng.navigate(["财务", "申请列表"])
    assert res.ok is False
    # Zero clicks on wrong-parent leaf!
    assert [c for c in prim.calls if c[0] == "act"] == []


@pytest.mark.asyncio
async def test_b02_explicit_parent_expands_requested_parent_then_opens_exact_child_once():
    """With 采购 > 申请列表 already visible and 财务 collapsed, expand 财务 first and click ONLY 财务 > 申请列表 once."""
    scan1 = _scan(1, [
        _candidate("c_caigou", "采购", kind="toggle", visible=True, expanded=True),
        _candidate("c_wrong_leaf", "申请列表", kind="link", visible=True, path=["采购"], href_path="/procurement/apply"),
        _candidate("c_caiwu", "财务", kind="toggle", visible=True, expanded=False),
    ])
    scan2 = _scan(2, [
        _candidate("c_caigou", "采购", kind="toggle", visible=True, expanded=True),
        _candidate("c_wrong_leaf", "申请列表", kind="link", visible=True, path=["采购"], href_path="/procurement/apply"),
        _candidate("c_caiwu", "财务", kind="toggle", visible=True, expanded=True),
        _candidate("c_right_leaf", "申请列表", kind="link", visible=True, path=["财务"], href_path="/finance/apply"),
    ])
    prim = FakePrimitives(
        [scan1, scan2],
        acts=[
            {"ok": True, "via": "click", "effect": {"dom_changed": True}},
            {"ok": True, "via": "click", "effect": {"url_changed": True}},
        ],
        verifies=[{"signals": [{"strength": "strong", "name": "url_match"}], "contradictions": []}],
    )
    eng = NavigationEngine(prim, origin=ORIGIN)

    res = await eng.navigate(["财务", "申请列表"])
    assert res.ok is True
    act_labels = [c[1] for c in prim.calls if c[0] == "act"]
    assert act_labels == ["财务", "申请列表"]
    assert res.meta["nav_fingerprint"]["href_path"] == "/finance/apply"


@pytest.mark.asyncio
async def test_b02_structural_near_match_also_respects_explicit_parent_path():
    """Structural Tier-B match must also never click a leaf explicitly belonging to a different parent."""
    scan = _scan(1, [
        _candidate("c_caigou", "采购", kind="toggle", visible=True, expanded=True),
        _candidate("c_wrong_near", "申请列表管理", kind="link", visible=True, path=["采购"], href_path="/procurement/list"),
    ])
    prim = FakePrimitives([scan])
    eng = NavigationEngine(prim, origin=ORIGIN)

    res = await eng.navigate(["财务", "申请列表"])
    assert res.ok is False
    assert [c for c in prim.calls if c[0] == "act"] == []


def test_b02_upgrade_batch_next_strategies_do_not_force_button_tag():
    """Section 6.4: upgrade_batch default pagination strategies must support non-button next controls (a/li/div)."""
    ns = "b" * 64
    doc = _compile_single_submit_doc(ns)
    upgraded = apply_automation_revision(
        doc,
        namespace=ns,
        request=AutomationRevisionRequest(
            app_id="app_legacy",
            agent_id="default",
            mode="guided_auto",
            expected_edit_version=doc["revision"].get("edit_version") or doc["revision"]["flow_ref"]["definition_digest"],
            action="upgrade_batch",
            payload={
                "pagination_mode": "next_button",
                "key_headers": ["申请编号"],
                "filter_column_header": "状态",
                "filter_value": "待提交",
            },
        ),
    )
    next_target = upgraded["catalog"]["targets"]["t_batch_next"]
    strategies = next_target["strategies"]
    # Must NOT restrict every strategy to tag=="button"
    assert not all(s.get("tag") == "button" or s.get("role") == "button" for s in strategies)
    assert any(s.get("role") == "link" or (s.get("by") == "text" and "tag" not in s) for s in strategies)
