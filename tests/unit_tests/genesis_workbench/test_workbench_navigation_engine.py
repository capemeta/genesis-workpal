"""Unit tests for the Workbench menu-navigation engine (design D-20261224-0905, M1)."""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import pytest

from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.navigation import (
    LlmStrategy,
    NavFingerprint,
    NavMemoryStore,
    NavResult,
    VisionStrategy,
    is_page_vision_available,
    memory_enabled,
    page_vision_policy,
    run_guided_navigation,
)
from jiuwenswarm.genesis_workbench.navigation.strategies.llm import (
    MAX_LLM_CANDIDATES,
    build_llm_candidate_payload,
)
from jiuwenswarm.genesis_workbench.navigation.config import llm_repair_enabled
from jiuwenswarm.genesis_workbench.navigation.engine import NavigationEngine
from jiuwenswarm.genesis_workbench.navigation.landing import grade_landing
from jiuwenswarm.genesis_workbench.navigation.matching import (
    is_contains,
    is_exact,
    norm_label,
    path_matches,
    squash_label,
)
from jiuwenswarm.genesis_workbench.navigation.models import Candidate, FailureClass, ScanResult
from jiuwenswarm.genesis_workbench.navigation.policy import Tier, contrast_conflict, grade_match
from jiuwenswarm.genesis_workbench.task_planning import NavigationTarget
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

ORIGIN = "https://app.example.test"


# ---- pure matching / policy / landing -----------------------------------------


def test_label_normalisation_and_path_matching():
    assert norm_label("  云视频预约　待审核 ") == "云视频预约 待审核"
    assert squash_label("云视频预约 待审核") == "云视频预约待审核"
    assert is_exact("云视频预约 待审核", "云视频预约待审核")
    assert is_contains("云视频预约", "云视频预约中心")
    assert not is_contains("云视频预约", "云视频预约")
    assert path_matches(["首页", "云视频预约"], ["云视频预约"])
    assert not path_matches(["云视频预约", "首页"], ["首页", "云视频预约"])
    assert path_matches(["系统管理", "用户", "列表"], ["系统管理", "列表"])


def test_contrast_words_and_numbers_never_match_automatically():
    assert grade_match("云视频预约待审核", "云视频预约已审核") is None
    assert grade_match("证明申请统计", "证明申请") is None
    assert grade_match("2025年报表", "2026年报表") is None
    assert grade_match("全部订单", "我的订单") is None
    assert contrast_conflict("待审批", "已通过")
    assert not contrast_conflict("待审批", "待审批")
    # Word-form containment without a contrast difference is tier B.
    assert grade_match("云视频预约", "云视频预约中心") is Tier.B
    assert grade_match("云视频预约", "云视频预约") is Tier.A


def test_landing_grading_prefers_contradictions_over_signals():
    grade, contradiction = grade_landing(
        {"signals": [{"strength": "strong"}], "contradictions": [{"name": "landed_on_other_menu"}]}, None,
    )
    assert (grade, contradiction) == ("contradiction", "landed_on_other_menu")
    assert grade_landing({"signals": [{"strength": "medium"}]}, None) == ("medium", None)
    assert grade_landing({"signals": []}, {"url_changed": True}) == ("effect_only", None)
    assert grade_landing({"signals": []}, {"url_changed": False}) == ("none", None)
    assert grade_landing({"signals": [], "contradictions": ["out_of_scope"]}, None) == (
        "contradiction", "out_of_scope",
    )


# ---- engine with fake browser primitives --------------------------------------


def _candidate(cid: str, label: str, **extra) -> Candidate:
    return Candidate(id=cid, label=label, **extra)


def _scan(generation: int, candidates: list[Candidate], clusters: int = 1) -> ScanResult:
    visible = sum(1 for item in candidates if item.visible)
    stats = {
        "generation": generation,
        "candidates": len(candidates),
        "visible": visible,
        "collapsed": len(candidates) - visible,
        "clusters": clusters,
        "frames": 1,
    }
    return ScanResult(generation, candidates, stats)


class FakePrimitives:
    """Duck-typed replacement for ``BrowserPrimitives`` that records every call."""

    def __init__(
        self,
        scans: list[ScanResult | dict | None],
        *,
        acts: list[dict] | None = None,
        verifies: list[dict] | None = None,
        shots: list[dict] | None = None,
        baseline: int = 7,
    ) -> None:
        self._scans = list(scans)
        self._acts = list(acts or [])
        self._verifies = list(verifies or [])
        self._shots = list(shots or [])
        self._baseline = baseline
        self.scan_calls = 0
        self.calls: list[tuple] = []

    async def baseline_seq(self) -> int:
        self.calls.append(("baseline",))
        return self._baseline

    async def scan(self, query: str, *, point: dict | None = None):
        self.calls.append(("scan", query, point) if point is not None else ("scan", query))
        index = min(self.scan_calls, len(self._scans) - 1)
        self.scan_calls += 1
        item = self._scans[index]
        if isinstance(item, ScanResult):
            return item, {}
        return None, item or {"error": "SCAN_FAILED"}

    async def act(self, scan, candidate, *, via: str, label: str, expect_list_api: bool = False, kind_hint=None, expected=None):
        self.calls.append(("act", candidate.label, via, expect_list_api))
        raw = self._acts.pop(0) if self._acts else {}
        result = {"url": f"{ORIGIN}/landed", "nav_start_seq": 9, "via": via, "effect": {"url_changed": True}}
        result.update(raw)
        result["action_id"] = "fixture-action"
        self.expected = expected
        result["ok"] = bool(result.get("ok") is not False and not result.get("error"))
        return result

    async def verify(self, expected: dict, *, action_id: str):
        assert expected == self.expected and action_id == "fixture-action"
        self.calls.append(("verify", tuple(expected.get("labels") or [])))
        return self._verifies.pop(0) if self._verifies else {
            "signals": [{"name": "url_match", "strength": "strong"}],
            "contradictions": [],
        }

    async def shot(self, clip: dict | None = None):
        self.calls.append(("shot", clip))
        raw = self._shots.pop(0) if self._shots else {
            "ok": True,
            "data_url": "data:image/jpeg;base64,/9j/4AAQSkZJRg==",
            "viewport": {"width": 1280, "height": 800},
            "clip": clip or {"x": 0, "y": 0, "width": 1280, "height": 800},
        }
        return raw


STRONG = {"signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []}


async def test_exact_visible_leaf_is_clicked_and_verified():
    leaf = _candidate("main:1", "云视频预约待审核", kind="link", href_path="/cloudvideoappointlist", region="sidebar")
    prim = FakePrimitives([_scan(1, [leaf])], acts=[{"via": "click", "url": f"{ORIGIN}/cloudvideoappointlist"}])
    result = await NavigationEngine(prim).navigate(["云视频预约待审核"])
    assert result.ok is True
    assert result.reason == ""
    assert result.meta["resolved_menu_path"] == ["云视频预约待审核"]
    assert result.meta["nav_start_seq"] == 7
    assert result.meta["via_click"] is True
    assert result.meta["tier"] == "A"
    assert result.meta["strategy"] == "exact"
    assert [call[0] for call in prim.calls] == ["baseline", "scan", "act", "verify"]
    assert prim.calls[2] == ("act", "云视频预约待审核", "click", True)
    assert prim.calls[3][1] == ("云视频预约待审核",)


async def test_collapsed_leaf_expands_parent_before_clicking_leaf():
    parent = _candidate("main:1", "云视频预约", kind="toggle", visible=True, region="sidebar")
    leaf = _candidate(
        "main:2", "云视频预约待审核", kind="link", visible=False, parent_id="main:1",
        path=("云视频预约",), href_path="/cloudvideoappointlist",
    )
    scan1 = _scan(1, [parent, leaf])
    scan2 = _scan(2, [parent, _candidate(
        "main:2", "云视频预约待审核", kind="link", visible=True, parent_id="main:1",
        path=("云视频预约",), href_path="/cloudvideoappointlist",
    )])
    prim = FakePrimitives(
        [scan1, scan2],
        acts=[
            {"via": "click", "effect": {"children_visible": True}},
            {"via": "click", "url": f"{ORIGIN}/cloudvideoappointlist", "effect": {"doc_replaced": True}},
        ],
    )
    result = await NavigationEngine(prim).navigate(["云视频预约", "云视频预约待审核"])
    assert result.ok is True
    assert result.meta["resolved_menu_path"] == ["云视频预约", "云视频预约待审核"]
    assert result.meta["via_click"] is True
    acts = [call for call in prim.calls if call[0] == "act"]
    assert [(call[1], call[2]) for call in acts] == [("云视频预约", "click"), ("云视频预约待审核", "click")]


@pytest.mark.parametrize("failure", [
    {"error": "NOT_CLICKABLE", "reason": "not_visible"},
    {"error": "ACTION_FAILED", "reason": "detached"},
    {"error": "NAVIGATION_NO_EFFECT", "dispatched": True},
    {"error": "STALE_SCAN"},
    {"error": "STALE_SCAN", "dispatched": False, "reason": "target_changed"},
    {"error": "CANDIDATE_GONE"},
    {"error": "NAVIGATION_TIMEOUT"},
])
async def test_leaf_failure_never_reopens_or_uses_goto(failure):
    parent = _candidate("main:1", "云证明工作台", kind="toggle", visible=True)
    leaf = _candidate("main:2", "证明申请", kind="link", path=("云证明工作台",), href_path="/proof")
    prim = FakePrimitives(
        [_scan(1, [parent, leaf])], acts=[{"ok": False, **failure}], verifies=[{"signals": []}],
    )
    result = await NavigationEngine(prim).navigate(["云证明工作台", "证明申请"])
    assert not result.ok and result.meta["error"] == failure["error"]
    assert [call[2] for call in prim.calls if call[0] == "act"] == ["click"]


async def test_superseded_scan_cannot_rebind_by_public_label_and_path():
    leaf = _candidate("main:1", "证明申请", kind="link", href_path="/proof")
    next_leaf = _candidate("main:7", "证明申请", kind="link", href_path="/proof")
    prim = FakePrimitives(
        [_scan(1, [leaf]), _scan(2, [next_leaf])],
        acts=[{"error": "STALE_SCAN", "dispatched": False, "reason": "generation_changed"}],
    )
    result = await NavigationEngine(prim).navigate(["证明申请"])
    assert not result.ok and result.meta["error"] == "STALE_SCAN"
    assert len([call for call in prim.calls if call[0] == "act"]) == 1


async def test_expand_then_no_effect_stops_without_goto():
    parent = _candidate("main:1", "云视频预约", kind="toggle", visible=True)
    hidden = _candidate(
        "main:2", "云视频预约待审核", kind="link", visible=False, parent_id="main:1",
        path=("云视频预约",), href_path="/cloudvideoappointlist",
    )
    scan1 = _scan(1, [parent, hidden])
    scan2 = _scan(2, [parent, _candidate(
        "main:2", "云视频预约待审核", kind="link", visible=True, parent_id="main:1",
        path=("云视频预约",), href_path="/cloudvideoappointlist",
    )])
    prim = FakePrimitives(
        [scan1, scan2],
        acts=[
            {"via": "click", "effect": {"children_visible": True}},
            {"ok": False, "error": "NAVIGATION_NO_EFFECT"},
        ],
        verifies=[{"signals": []}],
    )
    result = await NavigationEngine(prim).navigate(["云视频预约", "云视频预约待审核"])
    assert not result.ok and result.meta["error"] == "NAVIGATION_NO_EFFECT"
    assert [call[2] for call in prim.calls if call[0] == "act"] == ["click"] * 2


async def test_ambiguous_same_name_candidates_fail_with_options():
    first = _candidate("main:1", "报表", kind="link", href_path="/a1", visible=True)
    second = _candidate("main:2", "报表", kind="link", href_path="/a2", visible=True)
    prim = FakePrimitives([_scan(1, [first, second])])
    result = await NavigationEngine(prim).navigate(["报表"])
    assert result.ok is False
    assert result.reason == "chooseMenu"
    assert result.meta["tier"] == "D"
    assert result.meta["failure_class"] == FailureClass.AMBIGUOUS.value
    assert result.meta["error"] == FailureClass.AMBIGUOUS.value
    assert [item["label"] for item in result.meta["options"]] == ["报表", "报表"]
    assert not [call for call in prim.calls if call[0] == "act"]

    # Unattended mode must never emit chooseMenu.
    unattended = await NavigationEngine(FakePrimitives([_scan(1, [first, second])]), mode="unattended").navigate(["报表"])
    assert unattended.ok is False
    assert unattended.reason == "navigationBlocked"


async def test_missing_menu_distinguishes_not_present_from_perception_empty():
    peers = [
        _candidate("main:1", "首页", kind="link", visible=True),
        _candidate("main:2", "视频任务", kind="link", visible=True),
        _candidate("main:3", "后台管理", kind="link", visible=True),
    ]
    not_present = await NavigationEngine(FakePrimitives([_scan(1, peers, clusters=1)])).navigate(["不存在的菜单"])
    assert not_present.ok is False
    assert not_present.reason == "chooseMenu"
    assert not_present.meta["tier"] == "D"
    assert not_present.meta["failure_class"] == FailureClass.NOT_PRESENT.value
    assert not_present.meta["available_menus"] == ["首页", "视频任务", "后台管理"]
    assert len(not_present.meta["options"]) == 3

    empty = await NavigationEngine(FakePrimitives([_scan(1, [], clusters=0)])).navigate(["不存在的菜单"])
    assert empty.ok is False
    assert empty.reason == "navigationBlocked"
    assert empty.meta["failure_class"] == FailureClass.PERCEPTION_EMPTY.value
    assert empty.meta["available_menus"] == []
    assert "options" not in empty.meta


async def test_unsafe_operation_label_is_never_clicked():
    dangerous = _candidate("main:1", "删除记录", kind="link", visible=True, unsafe=True, href_path="/delete")
    prim = FakePrimitives([_scan(1, [dangerous])])
    result = await NavigationEngine(prim).navigate(["删除记录"])
    assert result.ok is False
    assert result.meta["failure_class"] == FailureClass.UNSAFE.value
    assert result.meta["error"] == "UNSAFE_ACTION_TARGET"
    assert not [call for call in prim.calls if call[0] == "act"]


async def test_unattended_mode_skips_structural_matches_and_never_calls_repair():
    candidates = [
        _candidate("main:1", "云视频预约中心", kind="link", visible=True),
        _candidate("main:2", "视频任务", kind="link", visible=True),
        _candidate("main:3", "后台管理", kind="link", visible=True),
    ]
    prim = FakePrimitives([_scan(1, candidates)])
    repair_calls = []

    async def repair(failed, available):
        repair_calls.append(failed)
        return "云视频预约中心", True

    result = await NavigationEngine(prim, mode="unattended", repair=repair).navigate(["云视频预约"])
    assert result.ok is False
    assert result.meta["failure_class"] == FailureClass.NOT_PRESENT.value
    assert repair_calls == []
    assert not [call for call in prim.calls if call[0] == "act"]


async def test_unattended_mode_still_accepts_exact_matches():
    leaf = _candidate("main:1", "云视频预约待审核", kind="link", href_path="/cloudvideoappointlist")
    prim = FakePrimitives([_scan(1, [leaf])])
    result = await NavigationEngine(prim, mode="unattended").navigate(["云视频预约待审核"])
    assert result.ok is True


async def test_semantic_repair_is_adopted_only_without_contrast_difference():
    candidates = [
        _candidate("main:1", "云视频预约已审核", kind="link", visible=True, href_path="/reviewed"),
        _candidate("main:2", "视频任务", kind="link", visible=True),
        _candidate("main:3", "后台管理", kind="link", visible=True),
    ]
    prim = FakePrimitives(
        [_scan(1, candidates), _scan(2, candidates)],
        acts=[{"via": "click", "url": f"{ORIGIN}/reviewed"}],
    )

    async def repair(failed, available):
        assert failed == "云视频预约待审核"
        assert "云视频预约已审核" in available
        return "云视频预约已审核", True

    result = await NavigationEngine(prim, repair=repair).navigate(["云视频预约待审核"])
    assert result.ok is False
    assert result.reason == "chooseMenu"
    assert result.meta["tier"] == "D"
    assert result.meta["contrast_conflict"] is True
    assert result.meta["failure_class"] == FailureClass.NOT_PRESENT.value
    assert result.meta["options"][0]["label"] == "云视频预约已审核"
    assert not [call for call in prim.calls if call[0] == "act"]


async def test_semantic_repair_opens_then_asks_confirm_menu_and_remembers_in_session():
    from jiuwenswarm.genesis_workbench.navigation.ask import NavTokenStore

    candidates = [
        _candidate("main:1", "机构信息", kind="link", visible=True, href_path="/org"),
        _candidate("main:2", "视频任务", kind="link", visible=True, href_path="/video"),
        _candidate("main:3", "后台管理", kind="link", visible=True, href_path="/admin"),
    ]
    store = NavTokenStore()
    prim = FakePrimitives(
        [_scan(1, candidates)],
        acts=[{"via": "click", "url": f"{ORIGIN}/org"}],
    )

    async def repair(failed, available):
        assert failed == "办事处信息"
        return "机构信息", True

    # First occurrence: Tier C opens the page, verifies it, and pauses for confirmation.
    result = await NavigationEngine(prim, repair=repair, session_decisions=store).navigate(["办事处信息"])
    assert result.ok is False
    assert result.reason == "confirmMenu"
    assert result.meta["tier"] == "C"
    assert result.meta["resolved_menu_path"] == ["机构信息"]
    assert result.meta["strategy"] == "llm_repair"
    assert result.meta["semantic_repair"] is True
    assert result.meta["options"][0]["label"] == "机构信息"
    assert [alt["label"] for alt in result.meta["alternatives"]] == ["视频任务", "后台管理"]

    # User confirms the opened menu via the one-time token.
    rec = store.issue(
        session_id="wb_s1", turn_id="wbt_1", action="confirm_menu",
        requested_menu_path=["办事处信息"], original_prompt="统计办事处信息",
        raw_options=result.meta["options"], raw_alternatives=result.meta["alternatives"],
    )
    assert rec is not None
    choice = store.consume(token=rec["nav_token"], option_id=rec["options"][0]["id"], session_id="wb_s1")
    assert choice is not None and choice.already_open is True

    # Subsequent turn with the same phrase in the same session auto-proceeds at Tier A without asking again.
    prim2 = FakePrimitives(
        [_scan(1, candidates)],
        acts=[{"via": "click", "url": f"{ORIGIN}/org"}],
    )
    second = await NavigationEngine(prim2, repair=repair, session_decisions=store).navigate(["办事处信息"])
    assert second.ok is True
    assert second.meta["tier"] == "A"
    assert second.meta["session_confirmed"] is True
    assert second.meta["resolved_menu_path"] == ["机构信息"]


def test_nav_token_store_enforces_one_time_session_binding_and_rejection():
    from jiuwenswarm.genesis_workbench.navigation.ask import NavTokenStore

    store = NavTokenStore()
    rec = store.issue(
        session_id="wb_a", turn_id="wbt_1", action="confirm_menu",
        requested_menu_path=["云证明工作台", "证明申请统计"],
        original_prompt="统计证明申请",
        raw_options=[{"label": "证明申请", "path": ["云证明工作台"], "href_path": "/apply"}],
        raw_alternatives=[{"label": "统计报表", "path": ["云证明工作台"], "href_path": "/stats"}],
        target_tab_id="tab_abc",
    )
    assert rec is not None
    assert rec["target_tab_id"] == "tab_abc"
    tok = rec["nav_token"]
    # Wrong session or forged option_id must be rejected without consuming the token.
    assert store.consume(token=tok, option_id="opt_1", session_id="wb_other") is None
    assert store.consume(token=tok, option_id="opt_forged", session_id="wb_a") is None
    # Picking the alternative consumes the token, marks already_open=False, and rejects the opened option.
    alt_id = rec["alternatives"][0]["id"]
    resolved = store.consume(token=tok, option_id=alt_id, session_id="wb_a")
    assert resolved is not None
    assert resolved.already_open is False
    assert resolved.selected.full_menu_path == ["云证明工作台", "统计报表"]
    assert resolved.rejected_option is not None and resolved.rejected_option.label == "证明申请"
    assert "证明申请" in store.rejected_labels_for("证明申请统计")
    # Replay of the consumed token must fail.
    assert store.consume(token=tok, option_id=alt_id, session_id="wb_a") is None


async def test_tier_b_discloses_match_and_falls_back_to_confirm_on_weak_landing():
    cand = _candidate("main:1", "证明申请单", kind="link", visible=True, href_path="/apply")
    # Strong landing -> Tier B auto-succeeds with disclosure metadata.
    prim_ok = FakePrimitives([_scan(1, [cand])], acts=[{"via": "click", "url": f"{ORIGIN}/apply"}])
    res_ok = await NavigationEngine(prim_ok).navigate(["证明申请"])
    assert res_ok.ok is True
    assert res_ok.meta["tier"] == "B"
    assert res_ok.meta["disclosed_match"] == {"requested": "证明申请", "actual": "证明申请单"}

    # Weak effect_only landing on Tier B -> interactive mode asks confirmMenu instead of failing blindly.
    prim_weak = FakePrimitives(
        [_scan(1, [cand])],
        acts=[{"via": "click", "url": f"{ORIGIN}/apply", "effect": {"url_changed": True}}],
        verifies=[{"signals": [], "contradictions": []}],
    )
    res_weak = await NavigationEngine(prim_weak).navigate(["证明申请"])
    assert res_weak.ok is False
    assert res_weak.reason == "confirmMenu"
    assert res_weak.meta["tier"] == "C"


async def test_adapter_routes_secondary_tab_id_hook(tmp_path):
    primary_calls: list[str] = []
    secondary_calls: list[tuple[str, str]] = []

    async def primary(tool: str, args: dict):
        primary_calls.append(tool)
        return True, json.dumps({"ok": True})

    async def secondary(tab_id: str, tool: str, args: dict):
        secondary_calls.append((tab_id, tool))
        if tool == "workbench_list_apis":
            return True, json.dumps({"ok": True, "seq": 9, "apis": []})
        if tool == "workbench_nav_scan":
            return True, _payload_scan([_leaf_payload(label="客户档案", href="/crm/customers")])
        if tool == "workbench_nav_act":
            return True, json.dumps({"action_id": "fixture-action", "ok": True, "via": "click", "url": f"{ORIGIN}/crm/customers", "effect": {"url_changed": True}})
        if tool == "workbench_nav_verify":
            return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
        return True, json.dumps({"ok": True})

    collector = _collector(tmp_path, primary, read_secondary_browser=secondary)
    collector.read_target_tabs["tab_secondary_b"] = "crm"
    collector.read_targets["crm"] = [ORIGIN]
    result = await run_guided_navigation(collector, ["客户档案"], tab_id="tab_secondary_b")
    assert result.ok is True
    assert primary_calls == []
    assert [t for _, t in secondary_calls] == [
        "workbench_list_apis", "workbench_nav_scan", "workbench_nav_act", "workbench_nav_verify",
    ]
    assert all(tab == "tab_secondary_b" for tab, _ in secondary_calls)


async def test_budget_exhaustion_fails_without_scanning():
    leaf = _candidate("main:1", "首页", kind="link", visible=True)
    prim = FakePrimitives([_scan(1, [leaf])])
    result = await NavigationEngine(prim, budget_s=0.0).navigate(["首页"])
    assert result.ok is False
    assert result.meta["failure_class"] == FailureClass.BUDGET_EXCEEDED.value
    assert prim.calls == [("baseline",)]


async def test_act_failure_propagates_safe_diagnostics():
    leaf = _candidate("main:1", "证明申请", kind="link", href_path="/cert/apply", visible=True)
    prim = FakePrimitives(
        [_scan(1, [leaf])],
        acts=[{
            "ok": False,
            "error": "WORKBENCH_IDENTITY_CHANGED",
            "reason": "localStorage_changed",
            "changed_keys": ["vuex_state"],
        }],
    )
    result = await NavigationEngine(prim).navigate(["证明申请"])
    assert result.ok is False
    assert result.meta["error"] == "WORKBENCH_IDENTITY_CHANGED"
    assert result.meta["reason"] == "localStorage_changed"
    assert result.meta["changed_keys"] == ["vuex_state"]


async def test_hidden_leaf_clicks_opener_even_when_expanded_flag_is_stale():
    parent = _candidate("main:1", "云视频预约", kind="toggle", visible=True, expanded=True)
    hidden = _candidate(
        "main:2", "云视频预约待审核", kind="link", visible=False, parent_id="main:1",
        path=("云视频预约",), href_path="/cloudvideoappointlist",
    )
    visible = _candidate(
        "main:2", "云视频预约待审核", kind="link", visible=True, parent_id="main:1",
        path=("云视频预约",), href_path="/cloudvideoappointlist",
    )
    prim = FakePrimitives(
        [_scan(1, [parent, hidden]), _scan(2, [parent, visible])],
        acts=[
            {"via": "click", "effect": {"children_visible": True}},
            {"via": "click", "url": f"{ORIGIN}/cloudvideoappointlist"},
        ],
    )
    result = await NavigationEngine(prim).navigate(["云视频预约", "云视频预约待审核"])
    assert result.ok is True
    acts = [call for call in prim.calls if call[0] == "act"]
    assert [(call[1], call[2]) for call in acts] == [
        ("云视频预约", "click"), ("云视频预约待审核", "click"),
    ]


@pytest.mark.parametrize("lazy", [False, True])
async def test_stale_parent_stops_before_expansion_or_hover(lazy):
    parent = _candidate("main:1", "基础数据", kind="toggle", visible=True)
    peers = [_candidate("main:2", "其他", kind="link"), _candidate("main:3", "更多", kind="link")]
    hidden = _candidate(
        "main:4", "字典管理", kind="link", visible=False, parent_id="main:1",
        path=("基础数据",), href_path="/dict",
    )
    scan = _scan(1, [parent, *peers] if lazy else [parent, hidden])
    prim = FakePrimitives(
        [scan, scan],
        acts=[{"ok": False, "error": "STALE_SCAN", "dispatched": False, "reason": "generation_changed"}],
    )
    result = await NavigationEngine(prim).navigate(["基础数据", "字典管理"])
    assert not result.ok and result.meta["error"] == "STALE_SCAN"
    assert [(c[1], c[2]) for c in prim.calls if c[0] == "act"] == [("基础数据", "click")]


async def test_reveal_without_effect_stops_without_goto():
    parent = _candidate("main:1", "云视频预约", kind="toggle", visible=True)
    hidden = _candidate(
        "main:2", "云视频预约待审核", kind="link", visible=False, parent_id="main:1",
        path=("云视频预约",), href_path="/cloudvideoappointlist",
    )
    scan = _scan(1, [parent, hidden])
    prim = FakePrimitives(
        [scan, scan, scan],
        acts=[
            {"ok": False, "error": "NAVIGATION_NO_EFFECT"},
            {"ok": False, "error": "NAVIGATION_NO_EFFECT"},
        ],
    )
    result = await NavigationEngine(prim).navigate(["云视频预约", "云视频预约待审核"])
    assert not result.ok and result.meta["error"] == "NAVIGATION_NO_EFFECT"
    assert [call[2] for call in prim.calls if call[0] == "act"] == ["click"] * 1


def test_framework_meta_api_classifier_matches_js_rules():
    from jiuwenswarm.genesis_workbench.navigation.policy import is_framework_meta_api

    assert is_framework_meta_api("/cloudcertify/getRouters") is True
    assert is_framework_meta_api("/api/getInfo?t=1") is True
    assert is_framework_meta_api("/system/dict/data/type/proof_status") is True
    assert is_framework_meta_api("/api/meta/enums") is True
    assert is_framework_meta_api("/cloudcertify/cert/application/list?pageNum=1") is False
    assert is_framework_meta_api("/system/dict/type/list?pageNum=1") is False
    assert is_framework_meta_api("/system/menu/list") is False


async def test_parent_unsafe_effect_blocks_all_further_actions():
    parent = _candidate("main:1", "云证明工作台", kind="toggle", visible=True)
    leaf = _candidate("main:2", "证明申请", kind="link", visible=False, parent_id="main:1",
                      path=("云证明工作台",), href_path="/proof")
    prim = FakePrimitives(
        [_scan(1, [parent, leaf])],
        acts=[{"ok": False, "error": "UNSAFE_WRITE_REQUEST_DETECTED", "unsafe_effect": True}],
    )
    result = await NavigationEngine(prim).navigate(["云证明工作台", "证明申请"])
    assert not result.ok and result.meta["failure_class"] == FailureClass.UNSAFE.value
    assert result.meta.get("unsafe_effect") is True
    assert [call[1] for call in prim.calls if call[0] == "act"] == ["云证明工作台"]


# ---- adapter: events, locks, evidence -----------------------------------------


def _collector(tmp_path, handler, **overrides) -> WorkbenchTurnEventCollector:
    defaults = {
        "session_dir": tmp_path,
        "app_id": "app_cert",
        "app_name": "政务数据协同平台",
        "exec_mode": "guided_auto",
        "allowed_origins": [ORIGIN],
        "read_registered_browser": handler,
        "read_targets": {"app_cert": [ORIGIN]},
        "context_tab_id": "tab_" + "1" * 32,
        "read_target_tabs": {"tab_" + "1" * 32: "app_cert"},
        "runtime_permissions": frozenset({"navigate", "read_api_data", "inspect_page"}),
    }
    defaults.update(overrides)
    collector = WorkbenchTurnEventCollector(**defaults)
    return collector


def _payload_scan(candidates, generation=1, clusters=1) -> str:
    return json.dumps({
        "generation": generation,
        "candidates": candidates,
        "stats": {
            "nav_binding_version": 1,
            "candidates": len(candidates),
            "visible": sum(1 for item in candidates if item.get("visible", True)),
            "collapsed": sum(1 for item in candidates if not item.get("visible", True)),
            "clusters": clusters,
            "frames": 1,
        },
    }, ensure_ascii=False)


def _leaf_payload(label="云视频预约待审核", href="/cloudvideoappointlist") -> dict:
    return {"id": "main:1", "label": label, "kind": "link", "visible": True, "href_path": href, "region": "sidebar"}


@pytest.mark.skipif(
    not os.getenv("SWARM_TEST_MODULES") or not os.getenv("SWARM_TEST_BROWSER"),
    reason="Requires local Chromium and WorkPal MCP",
)
async def test_navigation_b2_real_stdio_binding_and_dispatch(tmp_path):
    import shutil
    import socket
    from pathlib import Path

    from openjiuwen.core.foundation.tool import McpServerConfig
    from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient
    from playwright.async_api import async_playwright

    from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool

    node = shutil.which("node")
    wrapper = Path(__file__).resolve().parents[3] / "jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs"
    hits = []
    calls = []
    changed = True

    async def page_content(route):
        path = route.request.url.removeprefix(ORIGIN)
        hits.append(path)
        html = ('<a href="/orders" data-order-id="A">订单</a>' if path == "/index" else "<h1>订单</h1>")
        await route.fulfill(content_type="text/html; charset=utf-8", body=html)

    async with async_playwright() as pw:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        context = await pw.chromium.launch_persistent_context(
            str(tmp_path / "profile"), executable_path=os.environ["SWARM_TEST_BROWSER"], headless=True,
            args=[f"--remote-debugging-port={port}"], timeout=15000,
        )
        try:
            page = context.pages[0]
            await page.route(ORIGIN + "/*", page_content)
            await page.goto(ORIGIN + "/index")
            cdp = await context.new_cdp_session(page)
            target = (await cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
            env = {
                "NODE_PATH": os.environ["SWARM_TEST_MODULES"], "PLAYWRIGHT_MCP_TARGET_ID": target,
                "PLAYWRIGHT_MCP_CDP_ENDPOINT": f"http://127.0.0.1:{port}", "WORKBENCH_ACTION_POLICY": "guided_auto",
                "PLAYWRIGHT_MCP_SESSION_ID": "workbench:fixture", "WORKBENCH_EXPECTED_APP_ID": "",
                "WORKBENCH_ALLOWED_ORIGINS": ORIGIN,
            }
            config = McpServerConfig(server_name="fixture", server_path=node, client_type="stdio",
                                     params={"command": node, "args": [str(wrapper)], "env": env})
            browser = BrowserMoveStdioClient(config)
            try:
                assert await browser.connect(timeout=15)

                async def read(tool, args):
                    calls.append(tool)
                    if changed and tool == "workbench_nav_act":
                        await page.locator("a").evaluate("a => a.dataset.orderId = 'B'")
                    return await pool.read_tab_unlocked(collector.context_tab_id, tool, args)

                collector = _collector(tmp_path, read)
                pool = WorkbenchBrowserPool(browser, collector, lambda *_: None)
                rejected = await run_guided_navigation(collector, ["订单"])
                assert not rejected.ok and rejected.meta["error"] == "STALE_SCAN", rejected.meta
                assert rejected.meta["dispatched"] is False and not collector.evidence.pending_operations
                assert hits == ["/index"] and calls.count("workbench_nav_act") == 1
                changed = False
                accepted = await run_guided_navigation(collector, ["订单"])
                assert accepted.ok and accepted.meta["landing"] == "strong", accepted.meta
                assert hits == ["/index", "/orders"]
                assert calls.count("workbench_nav_act") == 2 and calls.count("workbench_nav_verify") == 1
                assert collector.evidence.navigation_via_spa_click
            finally:
                await browser.disconnect(timeout=5)
        finally:
            await context.close()


@pytest.mark.skipif(not os.getenv("SWARM_TEST_MODULES"), reason="Requires the local Electron and MCP test runtime")
@pytest.mark.parametrize("direct", [True, False, None], ids=["native", "expand_then_goto", "consecutive"])
async def test_navigation_b1_b5_electron_connection_and_page_continuity(tmp_path, direct):
    import shutil
    import subprocess
    from pathlib import Path

    from openjiuwen.core.foundation.tool import McpServerConfig
    from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient

    from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool

    root = Path(__file__).resolve().parents[3]
    desktop = root / "jiuwenswarm/channels/desktop/electron"
    runtime = desktop / "node_modules/electron"
    binary = runtime / "dist" / (runtime / "path.txt").read_text().strip()
    fixtures = root / "tests/electron/workbench_nav"
    profile = tmp_path / "profile"
    profile.mkdir()
    host_env = {
        **os.environ, "WORKPAL_NAV_TEST_PROFILE": str(profile), "WORKPAL_NAV_TEST_DIRECT": str(int(bool(direct))),
        "WORKPAL_NAV_TEST_CONSECUTIVE": str(int(direct is None)),
    }
    host_env.pop("ELECTRON_RUN_AS_NODE", None)
    host = await asyncio.create_subprocess_exec(
        str(binary), str(fixtures / "isolated_host.cjs"), env=host_env,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    proof = tmp_path / "proof.jsonl"

    async def receive() -> dict:
        line = await host.stdout.readline()
        while line:
            if line.startswith(b"NAV_PROOF "):
                return json.loads(line.removeprefix(b"NAV_PROOF "))
            line = await host.stdout.readline()
        pytest.fail(f"Electron exited without proof, code={await host.wait()}")

    try:
        async with asyncio.timeout(15):
            ready = await receive()
        origin = ready["origin"]
        node = shutil.which("node")
        env = {
            "NODE_PATH": os.environ["SWARM_TEST_MODULES"], "PLAYWRIGHT_MCP_TARGET_ID": ready["target"],
            "PLAYWRIGHT_MCP_CDP_ENDPOINT": f"http://127.0.0.1:{ready['port']}",
            "WORKBENCH_ACTION_POLICY": "guided_auto", "PLAYWRIGHT_MCP_SESSION_ID": "workbench:fixture",
            "WORKBENCH_EXPECTED_APP_ID": "", "WORKBENCH_ALLOWED_ORIGINS": origin,
            "WORKPAL_NAV_TEST_PROOF": str(proof),
            "PLAYWRIGHT_MCP_DIAGNOSTIC_LOG": str(tmp_path / "mcp.jsonl"),
            "PLAYWRIGHT_MCP_CDP_TIMEOUT": "10000",
        }
        config = McpServerConfig(
            server_name="fixture", server_path=node, client_type="stdio",
            params={"command": node, "args": ["--require", str(fixtures / "continuity_probe.cjs"),
                                             str(desktop / "target_mcp_wrapper.cjs")], "env": env},
        )
        browser = BrowserMoveStdioClient(config)
        try:
            assert await browser.connect(timeout=15)

            async def read(tool, args):
                return await pool.read_tab_unlocked(collector.context_tab_id, tool, args)

            tab = "tab_" + "1" * 32
            collector = _collector(
                tmp_path, read, allowed_origins=[origin], read_targets={"app_cert": [origin]},
                context_tab_id=tab, read_target_tabs={tab: "app_cert"},
            )
            pool = WorkbenchBrowserPool(browser, collector, lambda *_: None)
            result = await run_guided_navigation(collector, ["订单"] if direct else ["采购", "订单"])
            assert result.ok and result.meta["landing"] == "strong", result.meta
        finally:
            await browser.disconnect(timeout=5)
        (profile / "release").touch()
        async with asyncio.timeout(8):
            final = await receive()
            assert await host.wait() == 0
        assert final["released"] and final["sameView"] and final["url"] == origin + "/orders"
        assert final["hits"].count("GET /orders") == 1 and "GET /wrong" not in final["hits"]
        events = [json.loads(line) for line in proof.read_text().splitlines()]
        steps = ["scan", "act", "verify"] if direct else ["scan", "act", "scan", "act", "verify"]
        assert [item["name"] for item in events] == steps
        assert all(item[key] for item in events for key in ("samePage", "sameFrame", "sameConnection", "sameTarget", "bound"))
        assert events[-2]["replaced"] and events[-2]["before"] == origin + "/index"
        assert events[-2]["via"] == ("goto" if direct is False else "click")
        assert events[-1]["before"] == events[-2]["after"] == origin + "/orders"
    finally:
        if host.returncode is None:
            host.kill()
            await host.wait()


@pytest.mark.parametrize("fault", ["old_host", "missing_receipt", "mismatched_receipt", "inactive", "heading_only"])
async def test_b3_b4_fail_closed_without_bound_landing(tmp_path, fault):
    calls = []

    async def handler(tool, args):
        calls.append((tool, args))
        if tool == "workbench_list_apis":
            return True, json.dumps({"seq": 1, "apis": []})
        if tool == "workbench_nav_scan":
            result = json.loads(_payload_scan([_leaf_payload()]))
            if fault == "old_host":
                result["stats"].pop("nav_binding_version")
            return True, json.dumps(result)
        if tool == "workbench_nav_act":
            assert args["expected"]["href_path"] == "/cloudvideoappointlist"
            if fault == "missing_receipt":
                return True, json.dumps({"ok": True, "dispatched": True})
            if fault == "inactive":
                return False, json.dumps({"error": "NAVIGATION_NO_EFFECT", "action_id": "action", "dispatched": True})
            return True, json.dumps({"ok": True, "action_id": "action", "dispatched": True})
        assert tool == "workbench_nav_verify"
        assert args["action_id"] == "action" and args["expected"] == calls[-2][1]["expected"]
        signal = {"name": "url_match", "strength": "strong"}
        if fault == "heading_only":
            signal = {"name": "heading_match", "strength": "weak"}
        return True, json.dumps({
            "action_id": "other" if fault == "mismatched_receipt" else "action",
            "signals": [signal], "contradictions": [], "already_on_target": False,
        })

    collector = _collector(tmp_path, handler)
    result = await run_guided_navigation(collector, ["云视频预约待审核"], mode="unattended")
    assert not result.ok
    assert sum(tool == "workbench_nav_act" for tool, _ in calls) == int(fault != "old_host")
    assert bool(collector.evidence.pending_operations) == (fault != "old_host")


async def test_adapter_v2_emits_tool_spans_and_sets_spa_click_evidence(tmp_path):
    events: list[tuple[str, dict]] = []
    seen_tools: list[str] = []

    async def handler(tool: str, args: dict):
        seen_tools.append(tool)
        if tool == "workbench_list_apis":
            return True, json.dumps({"ok": True, "seq": 5, "apis": []})
        if tool == "workbench_nav_scan":
            return True, _payload_scan([_leaf_payload()])
        if tool == "workbench_nav_act":
            return True, json.dumps({
                "action_id": "fixture-action", "ok": True, "via": "click", "url": f"{ORIGIN}/cloudvideoappointlist", "nav_start_seq": 6,
                "effect": {"url_changed": True},
            })
        if tool == "workbench_nav_verify":
            return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
        pytest.fail(f"unexpected tool {tool}")

    collector = _collector(tmp_path, handler)
    collector.emit = lambda event, payload: events.append((event, payload))
    result = await run_guided_navigation(collector, ["云视频预约待审核"], prompt="打开云视频预约待审核")
    assert result.ok is True
    assert result.meta["resolved_menu_path"] == ["云视频预约待审核"]
    assert result.meta["url"] == f"{ORIGIN}/cloudvideoappointlist"
    assert result.meta["nav_start_seq"] == 5
    assert collector.evidence.navigation_via_spa_click is True
    assert seen_tools == [
        "workbench_list_apis", "workbench_nav_scan", "workbench_nav_act", "workbench_nav_verify",
    ]
    starts = [payload for event, payload in events if event == "tool.start"]
    ends = [payload for event, payload in events if event == "tool.end"]
    assert [item["span_id"] for item in starts] == [item["span_id"] for item in ends]
    assert [item["tool_name"] for item in starts] == seen_tools
    assert starts[2]["label"] == "打开菜单「云视频预约待审核」"
    assert all(item["status"] == "done" for item in ends)


async def test_adapter_v2_direct_goto_leaves_spa_click_evidence_false(tmp_path):
    acts = iter([
        {"ok": True, "via": "goto", "url": f"{ORIGIN}/cloudvideoappointlist", "effect": {"doc_replaced": True}},
    ])

    async def handler(tool: str, args: dict):
        if tool == "workbench_list_apis":
            return True, json.dumps({"seq": 3, "apis": []})
        if tool == "workbench_nav_scan":
            return True, _payload_scan([{**_leaf_payload(), "visible": False}])
        if tool == "workbench_nav_act":
            return True, json.dumps({"action_id": "fixture-action", **next(acts)}, ensure_ascii=False)
        if tool == "workbench_nav_verify":
            return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
        pytest.fail(f"unexpected tool {tool}")

    collector = _collector(tmp_path, handler)
    result = await run_guided_navigation(collector, ["云视频预约待审核"])
    assert result.ok is True
    assert result.meta["via_click"] is False
    assert collector.evidence.navigation_via_spa_click is False


async def test_adapter_v2_unsafe_effect_records_pending_operation(tmp_path):
    async def handler(tool: str, args: dict):
        if tool == "workbench_list_apis":
            return True, json.dumps({"seq": 2, "apis": []})
        if tool == "workbench_nav_scan":
            return True, _payload_scan([_leaf_payload()])
        if tool == "workbench_nav_act":
            return False, json.dumps({
                "ok": False, "error": "UNSAFE_WRITE_REQUEST_DETECTED", "unsafe_effect": True,
                "methods": ["DELETE"],
            })
        pytest.fail(f"unexpected tool {tool}")

    collector = _collector(tmp_path, handler)
    result = await run_guided_navigation(collector, ["云视频预约待审核"])
    assert result.ok is False
    assert result.meta["failure_class"] == FailureClass.UNSAFE.value
    assert result.meta["unsafe_effect"] is True
    assert list(collector.evidence.pending_operations.values()) == [
        ("workbench_nav_act", collector.context_tab_id),
    ]


async def test_adapter_v2_unattended_never_calls_planner_model(tmp_path):
    candidates = [
        {"id": "main:1", "label": "云视频预约中心", "kind": "link", "visible": True},
        {"id": "main:2", "label": "视频任务", "kind": "link", "visible": True},
        {"id": "main:3", "label": "后台管理", "kind": "link", "visible": True},
    ]
    tools: list[str] = []

    async def handler(tool: str, args: dict):
        tools.append(tool)
        if tool == "workbench_list_apis":
            return True, json.dumps({"seq": 1, "apis": []})
        if tool == "workbench_nav_scan":
            return True, _payload_scan(candidates)
        pytest.fail(f"unexpected tool {tool}")

    class Planner:
        async def invoke(self, *args, **kwargs):  # pragma: no cover - must not be called
            raise AssertionError("unattended navigation must not call the model")

    collector = _collector(tmp_path, handler)
    result = await run_guided_navigation(
        collector, ["云视频预约"], mode="unattended", planner_model=Planner(), prompt="x",
    )
    assert result.ok is False
    assert result.meta["failure_class"] == FailureClass.NOT_PRESENT.value
    assert tools == ["workbench_list_apis", "workbench_nav_scan"]


async def test_adapter_v2_keeps_the_same_preflight_errors_as_legacy(tmp_path):
    async def handler(tool: str, args: dict):  # pragma: no cover - never reached
        pytest.fail("preflight must stop before any browser call")

    catalog = await run_guided_navigation(
        _collector(tmp_path, None, allowed_origins=[]), ["首页"],
    )
    assert catalog.as_tuple() == (False, "catalogUnavailable", {"error": "CATALOG_UNAVAILABLE"})
    browser = await run_guided_navigation(_collector(tmp_path, None), ["首页"])
    assert browser.as_tuple() == (False, "browserUnavailable", {"error": "BROWSER_UNAVAILABLE"})
    permission = await run_guided_navigation(
        _collector(tmp_path, handler, runtime_permissions=frozenset({"read_api_data"})), ["首页"],
    )
    assert permission.as_tuple() == (False, "navigationRequired", {"error": "NAVIGATE_PERMISSION_MISSING"})


# ---- env switches and runtime_bridge ------------------------------------------


def test_llm_repair_switch_resolution():
    assert llm_repair_enabled({}) is True
    assert llm_repair_enabled({"WORKPAL_NAV_LLM": "0"}) is False
    assert llm_repair_enabled({"WORKPAL_NAV_LLM": "off"}) is False
    assert memory_enabled({}) is True
    assert memory_enabled({"WORKPAL_NAV_MEMORY": "0"}) is False
    assert memory_enabled({"WORKPAL_NAV_MEMORY": "false"}) is False


async def test_runtime_bridge_uses_the_navigation_engine_directly(monkeypatch):
    calls: list[dict] = []

    async def fake_run_engine(collector, menu_path, **kwargs):
        calls.append({"menu_path": menu_path, **kwargs})
        return NavResult(True, "", {"resolved_menu_path": list(menu_path), "nav_start_seq": 4})

    monkeypatch.setattr("jiuwenswarm.genesis_workbench.navigation.run_guided_navigation", fake_run_engine)
    collector = SimpleNamespace(read_registered_browser=object())
    ok, reason, meta = await runtime_bridge._run_guided_navigation(
        collector,
        NavigationTarget(menu_path=["云视频预约", "云视频预约待审核"], target_hint="云视频预约待审核"),
        planner_model=None, prompt="打开", diag_context={"session": "s"},
        mode="unattended",
    )
    assert (ok, reason) == (True, "")
    assert meta == {"resolved_menu_path": ["云视频预约", "云视频预约待审核"], "nav_start_seq": 4}
    assert calls == [{
        "menu_path": ["云视频预约", "云视频预约待审核"],
        "mode": "unattended",
        "planner_model": None,
        "prompt": "打开",
        "diag_context": {"session": "s"},
        "tab_id": None,
        "session_decisions": None,
        "authorized_override": False,
        "memory": None,
        "origin": "",
        "expected_fingerprint": None,
    }]


# ---- M3 (I-07): persistent user-confirmed memory and fingerprint drift -------


def test_nav_memory_store_isolation_digest_ttl_cap_rejection_and_failures(tmp_path):
    from datetime import datetime, timedelta, timezone

    store = NavMemoryStore(tmp_path, owner_key="user-a", app_id="app_video", ttl_days=90, max_entries=2)
    other_owner = NavMemoryStore(tmp_path, owner_key="user-b", app_id="app_video")
    fp = NavFingerprint(label="云视频预约待审核", path=("云视频预约",), href_path="/cloudvideoappointlist", kind="link")
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

    # Model guesses (confirmed_by != "user") and sensitive labels must never be persisted.
    assert store.record_user_confirmed(
        origin=ORIGIN, requested_path=["预约待办"], resolved_path=["云视频预约", "云视频预约待审核"],
        fingerprint=fp, confirmed_by="llm", now=t0,
    ) is None
    assert store.record_user_confirmed(
        origin=ORIGIN, requested_path=["password"], resolved_path=["云视频预约待审核"],
        fingerprint=fp, confirmed_by="user", now=t0,
    ) is None

    saved = store.record_user_confirmed(
        origin=ORIGIN + "/admin/home",
        requested_path=["云视频预约", "预约待办"],
        resolved_path=["云视频预约", "云视频预约待审核"],
        fingerprint=fp,
        now=t0,
    )
    assert saved is not None
    assert saved.ok_count == 1
    assert store.lookup(ORIGIN, ["云视频预约", "预约待办"], now=t0) is not None
    assert store.lookup("https://other.example.test", ["云视频预约", "预约待办"], now=t0) is None
    assert other_owner.lookup(ORIGIN, ["云视频预约", "预约待办"], now=t0) is None

    # 90-day TTL expiration prunes stale entries.
    assert store.lookup(ORIGIN, ["云视频预约", "预约待办"], now=t0 + timedelta(days=91)) is None

    # Re-add and verify 2 consecutive landing failures auto-delete the entry.
    store.record_user_confirmed(
        origin=ORIGIN, requested_path=["预约待办"], resolved_path=["云视频预约", "云视频预约待审核"],
        fingerprint=fp, now=t0,
    )
    assert store.record_landing_failure(ORIGIN, ["预约待办"], now=t0) is False
    assert store.lookup(ORIGIN, ["预约待办"], now=t0) is not None
    assert store.record_landing_failure(ORIGIN, ["预约待办"], now=t0) is True
    assert store.lookup(ORIGIN, ["预约待办"], now=t0) is None

    # User rejection deletes matching entry and persists the rejected label.
    store.record_user_confirmed(
        origin=ORIGIN, requested_path=["办事处信息"], resolved_path=["机构信息"],
        fingerprint=NavFingerprint(label="机构信息", href_path="/org", kind="link"), now=t0,
    )
    assert store.record_rejection(
        origin=ORIGIN, requested_path=["办事处信息"], rejected_label="机构信息", now=t0,
    ) is True
    assert store.lookup(ORIGIN, ["办事处信息"], now=t0) is None
    assert "机构信息" in store.rejected_labels(ORIGIN, ["办事处信息"], now=t0)

    # Non-HTTP(S) schemes must be rejected by normalize_href_path / NavFingerprint.from_dict.
    fp_js = NavFingerprint.from_dict({"label": "机构信息", "href_path": "javascript:void(0)", "kind": "toggle"})
    assert fp_js is not None and fp_js.href_path is None

    # Cross-parent rejections must stay scoped to (origin, phrase_key) without bleeding across parents.
    store.record_rejection(origin=ORIGIN, requested_path=["模块A", "明细"], rejected_label="明细表")
    assert "明细表" in store.rejected_labels(ORIGIN, ["模块A", "明细"])
    assert "明细表" not in store.rejected_labels(ORIGIN, ["模块B", "明细"])

    # Per-app max_entries=2 cap evicts the oldest entry.
    for idx in range(3):
        store.record_user_confirmed(
            origin=ORIGIN,
            requested_path=[f"菜单{idx}"],
            resolved_path=[f"目标{idx}"],
            fingerprint=NavFingerprint(label=f"目标{idx}", href_path=f"/m{idx}", kind="link"),
            now=t0 + timedelta(minutes=idx),
        )
    entries = store.list_entries(now=t0 + timedelta(minutes=5))
    assert len(entries) == 2
    assert {e.fingerprint.label for e in entries} == {"目标1", "目标2"}

    # Tampered memory.json fails integrity digest check safely.
    mem_file = store.root / "memory.json"
    raw = json.loads(mem_file.read_text(encoding="utf-8"))
    raw["entries"][0]["fingerprint"]["href_path"] = "/evil"
    mem_file.write_text(json.dumps(raw), encoding="utf-8")
    assert store.list_entries(now=t0 + timedelta(minutes=5)) == []


async def test_engine_memory_hit_intact_fingerprint_runs_tier_a_and_verifies_landing(tmp_path):
    store = NavMemoryStore(tmp_path, owner_key="u1", app_id="app_org")
    fp = NavFingerprint(label="机构信息", path=("基础管理",), href_path="/org", kind="link")
    store.record_user_confirmed(
        origin=ORIGIN,
        requested_path=["办事处信息"],
        resolved_path=["基础管理", "机构信息"],
        fingerprint=fp,
    )

    leaf = Candidate(id="main:1", label="机构信息", path=("基础管理",), href_path="/org", kind="link")
    prim = FakePrimitives(
        scans=[_scan(1, [leaf, Candidate(id="main:2", label="首页", href_path="/home"), Candidate(id="main:3", label="管理")])],
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/org", "effect": {"url_changed": True}}],
        verifies=[{"signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []}],
    )
    engine = NavigationEngine(prim, memory=store, origin=ORIGIN)
    res = await engine.navigate(["办事处信息"])
    assert res.ok is True
    assert res.meta["tier"] == "A"
    assert res.meta["strategy"] == "memory"
    assert res.meta["memory_hit"] is True
    assert res.meta["disclosed_match"] == {"requested": "办事处信息", "actual": "机构信息"}
    assert res.meta["nav_fingerprint"]["href_path"] == "/org"
    assert any(call[0] == "verify" for call in prim.calls)


async def test_engine_memory_lazy_parent_expands_instead_of_tier_b_fuzzy_bypass(tmp_path):
    """Round-1 regression: memory pointing to a lazy collapsed leaf must expand the parent
    and verify fingerprint, never short-circuit to an unrelated visible Tier B fuzzy match."""
    store = NavMemoryStore(tmp_path, owner_key="u1", app_id="app_org")
    fp = NavFingerprint(label="机构信息", path=("基础管理",), href_path="/org", kind="link")
    store.record_user_confirmed(
        origin=ORIGIN,
        requested_path=["办事处信息"],
        resolved_path=["基础管理", "机构信息"],
        fingerprint=fp,
    )
    parent = Candidate(id="main:p", label="基础管理", kind="toggle", visible=True)
    fuzzy_decoy = Candidate(id="main:d", label="机构信息中心", kind="link", visible=True, href_path="/org-center")
    real_leaf = Candidate(id="main:1", label="机构信息", path=("基础管理",), href_path="/org", kind="link", visible=True)
    prim = FakePrimitives(
        scans=[
            _scan(1, [parent, fuzzy_decoy, Candidate(id="main:2", label="首页", href_path="/home")]),
            _scan(2, [parent, fuzzy_decoy, real_leaf, Candidate(id="main:2", label="首页", href_path="/home")]),
        ],
        acts=[
            {"ok": True, "via": "click", "effect": {"expanded_changed": True}},
            {"ok": True, "via": "click", "url": f"{ORIGIN}/org", "effect": {"url_changed": True}},
        ],
        verifies=[{"signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []}],
    )
    res = await NavigationEngine(prim, memory=store, origin=ORIGIN).navigate(["办事处信息"])
    assert res.ok is True
    assert res.meta["strategy"] == "memory"
    assert res.meta["resolved_menu_path"] == ["基础管理", "机构信息"]
    acted = [call[1] for call in prim.calls if call[0] == "act"]
    assert acted == ["基础管理", "机构信息"]


async def test_engine_memory_drift_downgrades_interactive_and_fails_unattended(tmp_path):
    store = NavMemoryStore(tmp_path, owner_key="u1", app_id="app_org")
    old_fp = NavFingerprint(label="机构信息", path=("基础管理",), href_path="/org/v1", kind="link")
    store.record_user_confirmed(
        origin=ORIGIN,
        requested_path=["机构信息"],
        resolved_path=["基础管理", "机构信息"],
        fingerprint=old_fp,
    )

    # Live DOM href drifted from /org/v1 -> /org/v2.
    drifted_leaf = Candidate(id="main:1", label="机构信息", path=("基础管理",), href_path="/org/v2", kind="link")
    peers = [
        drifted_leaf,
        Candidate(id="main:2", label="首页", href_path="/home"),
        Candidate(id="main:3", label="管理", href_path="/admin"),
    ]

    # Interactive mode: memory drift downgrades to Tier C confirmMenu (never auto-executes silently).
    prim_int = FakePrimitives(
        scans=[_scan(1, peers)],
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/org/v2", "effect": {"url_changed": True}}],
        verifies=[{"signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []}],
    )
    res_int = await NavigationEngine(prim_int, mode="interactive", memory=store, origin=ORIGIN).navigate(["机构信息"])
    assert res_int.ok is False
    assert res_int.reason == "confirmMenu"
    assert res_int.meta["strategy"] == "memory_drift"

    # Unattended mode (recipe replay with expected_fingerprint): fails immediately with FINGERPRINT_DRIFT.
    prim_un = FakePrimitives(scans=[_scan(1, peers)])
    res_un = await NavigationEngine(
        prim_un, mode="unattended", expected_fingerprint=old_fp,
    ).navigate(["基础管理", "机构信息"])
    assert res_un.ok is False
    assert res_un.reason == "navigationBlocked"
    assert res_un.meta["failure_class"] == FailureClass.FINGERPRINT_DRIFT.value
    assert not any(call[0] == "act" for call in prim_un.calls)


async def test_engine_memory_two_consecutive_landing_failures_deletes_entry(tmp_path):
    store = NavMemoryStore(tmp_path, owner_key="u1", app_id="app_org")
    fp = NavFingerprint(label="机构信息", href_path="/org", kind="link")
    store.record_user_confirmed(
        origin=ORIGIN, requested_path=["办事处信息"], resolved_path=["机构信息"], fingerprint=fp,
    )
    leaf = Candidate(id="main:1", label="机构信息", href_path="/org", kind="link")

    for expected_remaining in (True, False):
        prim = FakePrimitives(
            scans=[_scan(1, [leaf])],
            acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/wrong", "effect": {"url_changed": True}}],
            verifies=[{"signals": [], "contradictions": ["landed_on_other_menu"]}],
        )
        res = await NavigationEngine(prim, memory=store, origin=ORIGIN).navigate(["办事处信息"])
        assert res.ok is False
        assert res.meta["failure_class"] == FailureClass.LANDING_MISMATCH.value
        assert (store.lookup(ORIGIN, ["办事处信息"]) is not None) is expected_remaining


async def test_engine_persistent_rejection_prevents_reproposing_rejected_target(tmp_path):
    store = NavMemoryStore(tmp_path, owner_key="u1", app_id="app_org")
    store.record_rejection(origin=ORIGIN, requested_path=["办事处信息"], rejected_label="机构信息")

    async def bad_repair(failed: str, available: list[str]):
        assert "机构信息" not in available
        return "机构信息", True

    prim = FakePrimitives(
        scans=[_scan(1, [
            Candidate(id="main:1", label="机构信息", href_path="/org"),
            Candidate(id="main:2", label="办事大厅", href_path="/hall"),
            Candidate(id="main:3", label="首页", href_path="/home"),
        ])],
    )
    res = await NavigationEngine(prim, repair=bad_repair, memory=store, origin=ORIGIN).navigate(["办事处信息"])
    assert res.ok is False
    assert res.reason == "chooseMenu"
    assert not any(call[0] == "act" for call in prim.calls)


# ---- M4 (I-08 / I-09): S3 Candidate-ID LLM loop & S4 Vision fallback ---------


async def test_llm_strategy_sanitizes_pii_secrets_caps_120_and_rejects_out_of_bounds_ids():
    # Build >130 candidates including unsafe, sensitive, PII, and rejected items.
    cands = [
        Candidate(id="main:unsafe", label="删除记录", kind="link", unsafe=True, region="sidebar"),
        Candidate(id="main:secret", label="api_token配置", kind="link", region="sidebar"),
        Candidate(id="main:pii", label="13800138000", kind="link", region="sidebar"),
        Candidate(id="main:rejected", label="旧菜单", kind="link", region="sidebar"),
        Candidate(id="main:contrast", label="云视频预约已审核", kind="link", href_path="/reviewed?token=TOPSECRET", region="sidebar"),
        *[
            Candidate(id=f"main:{i}", label=f"业务模块{i}", kind="link", region="sidebar")
            for i in range(1, 140)
        ],
    ]
    scan = _scan(1, cands)
    payload, allowed = build_llm_candidate_payload(
        scan,
        target=["云视频预约待审核"],
        prompt="打开 https://biz.test/x?token=SECRET123 联系人 13800138000 email a@b.com 统计",
        rejected_labels=["旧菜单"],
    )
    assert len(payload["candidates"]) == MAX_LLM_CANDIDATES
    assert "SECRET123" not in payload["user_request"]
    assert "TOPSECRET" not in json.dumps(payload, ensure_ascii=False)
    assert "13800138000" not in json.dumps(payload, ensure_ascii=False)
    assert "a@b.com" not in payload["user_request"]
    assert "main:unsafe" not in allowed
    assert "main:secret" not in allowed
    assert "main:pii" not in allowed
    assert "main:rejected" not in allowed
    # No href_path leaked into LLM candidate dicts (I-6).
    assert all("href_path" not in item for item in payload["candidates"])

    # Out-of-bounds invented ID -> discarded (I-2).
    async def invent_id(_payload):
        return {"action": "open", "candidate_id": "main:99999", "confidence": "high"}

    prop_bad, _ = await LlmStrategy(invent_id).propose(
        scan, target=["云视频预约待审核"], requested_leaf="云视频预约待审核", prompt="",
        expanded_parents=set(), tried_ids=set(), rejected_labels=frozenset(),
        rounds_used=0, elapsed_s=0.0, remaining_deadline_s=20.0,
    )
    assert prop_bad is None

    # Contrast-word crossing ID -> discarded (D-05).
    async def cross_contrast(_payload):
        return {"action": "open", "candidate_id": "main:contrast", "confidence": "high"}

    prop_contrast, _ = await LlmStrategy(cross_contrast).propose(
        scan, target=["云视频预约待审核"], requested_leaf="云视频预约待审核", prompt="",
        expanded_parents=set(), tried_ids=set(), rejected_labels=frozenset(),
        rounds_used=0, elapsed_s=0.0, remaining_deadline_s=20.0,
    )
    assert prop_contrast is None


async def test_engine_s3_llm_bounded_multi_round_expand_then_open_and_round_cap():
    # Round 1: parent name differs semantically ("预约管理" vs "云视频预约") and children are lazy.
    # Round 2: after expanding "云视频预约", newly revealed semantic leaf "视频预约审批单" is opened -> Tier C confirmMenu!
    parent = Candidate(id="main:1", label="云视频预约", kind="toggle", visible=True, region="sidebar")
    peer1 = Candidate(id="main:2", label="首页", kind="link", visible=True, region="sidebar")
    peer2 = Candidate(id="main:3", label="后台管理", kind="link", visible=True, region="top")
    leaf = Candidate(
        id="main:5", label="视频预约审批单", kind="link", visible=True,
        path=("云视频预约",), href_path="/appoint/review", region="sidebar",
    )
    llm_calls: list[dict] = []

    async def multi_round_propose(payload: dict):
        llm_calls.append(payload)
        ids = {c["id"] for c in payload["candidates"]}
        if "main:5" in ids:
            return {"action": "open", "candidate_id": "main:5", "confidence": "high"}
        return {"action": "expand", "candidate_id": "main:1", "confidence": "high"}

    prim = FakePrimitives(
        scans=[
            _scan(1, [parent, peer1, peer2]),
            _scan(2, [parent, peer1, peer2, leaf]),
        ],
        acts=[
            {"ok": True, "via": "click", "effect": {"expanded_changed": True}},
            {"ok": True, "via": "click", "url": f"{ORIGIN}/appoint/review", "effect": {"url_changed": True}},
        ],
        verifies=[STRONG],
    )
    res = await NavigationEngine(
        prim, llm_strategy=LlmStrategy(multi_round_propose), prompt="打开预约管理下的视频审核单",
    ).navigate(["预约管理", "视频审核单"])
    assert res.ok is False
    assert res.reason == "confirmMenu"
    assert res.meta["tier"] == "C"
    assert res.meta["strategy"] == "llm_repair"
    assert res.meta["resolved_menu_path"] == ["云视频预约", "视频预约审批单"]
    assert len(llm_calls) == 2

    # Hard cap: even if LLM keeps suggesting expanding toggles, never exceeds MAX_LLM_ROUNDS (3).
    toggles = [Candidate(id=f"main:t{i}", label=f"分组{i}", kind="toggle", visible=True, region="sidebar") for i in range(6)]
    expand_calls = {"n": 0}

    async def always_expand(payload: dict):
        expand_calls["n"] += 1
        tried = set(payload["tried_ids"])
        for c in payload["candidates"]:
            if c["id"] not in tried:
                return {"action": "expand", "candidate_id": c["id"], "confidence": "medium"}
        return {"action": "none", "candidate_id": None}

    prim_cap = FakePrimitives(
        scans=[_scan(i, toggles) for i in range(1, 8)],
        acts=[{"ok": True, "via": "click", "effect": {"expanded_changed": True}}] * 6,
    )
    res_cap = await NavigationEngine(
        prim_cap, llm_strategy=LlmStrategy(always_expand),
    ).navigate(["不存在的菜单"])
    assert res_cap.ok is False
    assert expand_calls["n"] == 3


async def test_b1_reprojects_after_renumbering_and_shares_attempts_across_strategies():
    first = _candidate("main:1", "分组", kind="toggle", path=("采购",))
    other = _candidate("main:1", "分组", kind="toggle", path=("财务",))
    moved = _candidate("main:2", "分组", kind="toggle", path=("采购",))
    scans = [_scan(1, [first]), _scan(2, [other, moved]), _scan(3, [other, moved])]
    scans.append(ScanResult(4, [other, moved], {"point_candidate_id": "main:2"}))
    prim = FakePrimitives(scans)
    prompts = []

    async def propose(payload):
        prompts.append(payload["tried_ids"])
        return {"action": "expand", "candidate_id": "main:1", "confidence": "high"}

    vision = VisionStrategy(
        vision_caller=lambda _: json.dumps({"action": "expand", "x_ratio": 0.3, "y_ratio": 0.2, "confidence": "high"}),
        env={"WORKPAL_PAGE_VISION": "local"},
    )
    result = await NavigationEngine(prim, llm_strategy=LlmStrategy(propose), vision_strategy=vision).navigate(["未知"])
    assert not result.ok
    assert prompts == [[], ["main:2"], ["main:1", "main:2"]]
    assert len([call for call in prim.calls if call[0] == "act"]) == 2
    assert any(call[0] == "shot" for call in prim.calls)


def test_b1_only_unique_strict_matches_in_both_scans_are_excluded():
    from jiuwenswarm.genesis_workbench.navigation.memory import NavigationAttempts

    old = _candidate("frame_1:1", "菜单", kind="link", href_path="/orders?a=1", frame="frame_1", frame_scope="a")
    new = _candidate("frame_2:3", "菜单", kind="link", href_path="/orders?a=1", frame="frame_2", frame_scope="a")
    attempts = NavigationAttempts()
    attempts.record(_scan(1, [old]), old, "click")
    assert attempts.project(_scan(2, [new])) == {new.id: "click"}
    for change in ({"frame_scope": "b"}, {"frame_scope": ""}, {"href_path": "/orders?a=2"},
                   {"attempt_eligible": False},
                   {"path": ("其他",)}, {"label": "菜单中心"}, {"kind": "toggle"}, {"target": "_blank"}):
        assert not attempts.project(_scan(2, [Candidate(**{**vars(new), **change})]))
    twin = Candidate(**{**vars(new), "id": "frame_2:4"})
    assert not attempts.project(_scan(2, [new, twin]))
    assert not attempts.project(ScanResult(2, [new], {"truncated": True}))
    ambiguous = NavigationAttempts()
    ambiguous.record(_scan(1, [new, twin]), new, "click")
    assert not ambiguous.project(_scan(2, [new]))


async def test_b5_unsafe_parent_cannot_be_bypassed_by_hidden_leaf_goto():
    parent = _candidate("main:1", "订单", kind="toggle", unsafe=True)
    leaf = _candidate("main:2", "详情", kind="link", visible=False, href_path="/orders", parent_id=parent.id)
    prim = FakePrimitives([_scan(1, [parent, leaf])])
    result = await NavigationEngine(prim).navigate(["详情"])
    assert not result.ok and result.meta["failure_class"] == FailureClass.UNSAFE.value
    assert not any(call[0] == "act" for call in prim.calls)


async def test_engine_s4_vision_disabled_or_unavailable_skips_without_shot_or_network(monkeypatch):
    # NAV-V-21: WORKPAL_PAGE_VISION disabled -> zero shots, zero vision calls.
    assert page_vision_policy({"WORKPAL_PAGE_VISION": "off"}) == "off"
    assert is_page_vision_available({"WORKPAL_PAGE_VISION": "off"}, has_custom_caller=True) is False
    assert is_page_vision_available({"WORKPAL_PAGE_VISION": "disabled"}, has_custom_caller=True) is False
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.vision_ocr._resolve_local_vision_endpoint", lambda explicit=True: None)
    assert is_page_vision_available({"WORKPAL_PAGE_VISION": "local"}) is False
    assert is_page_vision_available({"WORKPAL_PAGE_VISION": "configured"}) is False
    assert is_page_vision_available({"WORKPAL_PAGE_VISION": "enterprise", "WORKPAL_PAGE_VISION_MODEL": ""}) is False

    called = {"vlm": 0}

    def must_not_run(_messages):
        called["vlm"] += 1
        raise AssertionError("vision caller must not be invoked when disabled")

    prim = FakePrimitives(scans=[_scan(1, [], clusters=0)])
    vision = VisionStrategy(vision_caller=must_not_run, env={"WORKPAL_PAGE_VISION": "disabled"})
    res = await NavigationEngine(prim, vision_strategy=vision).navigate(["云视频预约待审核"])
    assert res.ok is False
    assert res.meta["failure_class"] == FailureClass.PERCEPTION_EMPTY.value
    assert called["vlm"] == 0
    assert not any(c[0] == "shot" for c in prim.calls)


async def test_engine_s4_vision_expands_unlabeled_toggle_via_point_then_exact_clicks_leaf():
    # Round 1: PERCEPTION_EMPTY (0 candidates) -> S4 shoots viewport -> VLM locates hamburger at (0.05, 0.08)
    # -> host maps point via scan(point=...) to synthetic safe toggle main:pt1 -> clicks it
    # -> Round 2 scan finds exact leaf -> Tier A exact click succeeds!
    empty_scan = _scan(1, [], clusters=0)
    pt_toggle = Candidate(id="main:pt1", label="导航菜单", kind="toggle", visible=True, region="top")
    pt_scan = ScanResult(2, [pt_toggle], {"generation": 2, "clusters": 0, "point_candidate_id": "main:pt1"})
    revealed_leaf = Candidate(
        id="main:1", label="云视频预约待审核", kind="link", visible=True,
        path=("云视频预约",), href_path="/cloudvideoappointlist", region="sidebar",
    )
    revealed_scan = _scan(3, [revealed_leaf, Candidate(id="main:2", label="首页"), Candidate(id="main:3", label="管理")])

    def fake_vlm(_messages):
        return json.dumps({"action": "expand", "label": "展开菜单", "x_ratio": 0.05, "y_ratio": 0.08, "confidence": "high"})

    prim = FakePrimitives(
        scans=[empty_scan, pt_scan, revealed_scan],
        acts=[
            {"ok": True, "via": "click", "effect": {"visible_items_increased": True}},
            {"ok": True, "via": "click", "url": f"{ORIGIN}/cloudvideoappointlist", "effect": {"url_changed": True}},
        ],
        verifies=[STRONG],
    )
    vision = VisionStrategy(vision_caller=fake_vlm, env={"WORKPAL_PAGE_VISION": "local"})
    res = await NavigationEngine(prim, vision_strategy=vision).navigate(["云视频预约待审核"])
    assert res.ok is True
    assert res.meta["tier"] == "A"
    assert res.meta["resolved_menu_path"] == ["云视频预约待审核"]
    assert any(c[0] == "shot" for c in prim.calls)
    assert any(c[0] == "scan" and len(c) == 3 and c[2] is not None for c in prim.calls)


async def test_engine_s4_vision_open_semantic_match_pauses_confirm_menu_and_blocks_contrast():
    org = Candidate(id="main:1", label="机构信息", kind="link", visible=True, href_path="/org", region="sidebar", rect=(10, 100, 180, 36))
    reviewed = Candidate(id="main:2", label="云视频预约已审核", kind="link", visible=True, href_path="/reviewed", region="sidebar", rect=(10, 150, 180, 36))
    home = Candidate(id="main:3", label="首页", kind="link", visible=True, href_path="/home", region="sidebar", rect=(10, 50, 180, 36))
    scan = _scan(1, [org, reviewed, home])
    scan.stats["by_region"] = {"sidebar": 3, "top": 0, "other": 0}
    scan.stats["viewport"] = {"width": 1280, "height": 800}

    # Semantic match via visual rect hit -> opens & pauses with Tier C confirmMenu, using cropped sidebar clip!
    prim1 = FakePrimitives(
        scans=[scan],
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/org", "effect": {"url_changed": True}}],
        verifies=[STRONG],
    )
    vlm_org = VisionStrategy(
        vision_caller=lambda _m: json.dumps({"action": "open", "label": "机构信息", "x_ratio": 0.2, "y_ratio": 0.14, "confidence": "high"}),
        env={"WORKPAL_PAGE_VISION": "local"},
    )
    res1 = await NavigationEngine(prim1, vision_strategy=vlm_org).navigate(["办事处信息"])
    assert res1.ok is False
    assert res1.reason == "confirmMenu"
    assert res1.meta["strategy"] == "vision"
    shot_calls = [c for c in prim1.calls if c[0] == "shot"]
    assert len(shot_calls) == 1 and shot_calls[0][1] is not None and shot_calls[0][1]["width"] <= 420

    # Contrast-word conflict -> never auto-opens via vision!
    prim2 = FakePrimitives(scans=[scan])
    vlm_bad = VisionStrategy(
        vision_caller=lambda _m: json.dumps({"action": "open", "label": "云视频预约已审核", "x_ratio": 0.2, "y_ratio": 0.2, "confidence": "high"}),
        env={"WORKPAL_PAGE_VISION": "local"},
    )
    res2 = await NavigationEngine(prim2, vision_strategy=vlm_bad).navigate(["云视频预约待审核"])
    assert res2.ok is False
    assert res2.reason == "chooseMenu"
    assert not any(c[0] == "act" for c in prim2.calls)


async def test_unattended_mode_never_invokes_s3_llm_or_s4_vision():
    called = {"llm": 0, "vlm": 0}

    async def fail_llm(_payload):
        called["llm"] += 1
        raise AssertionError("unattended must never call S3 LLM")

    def fail_vlm(_messages):
        called["vlm"] += 1
        raise AssertionError("unattended must never call S4 Vision")

    prim = FakePrimitives(scans=[_scan(1, [], clusters=0)])
    res = await NavigationEngine(
        prim,
        mode="unattended",
        llm_strategy=LlmStrategy(fail_llm),
        vision_strategy=VisionStrategy(vision_caller=fail_vlm, env={"WORKPAL_PAGE_VISION": "local"}),
    ).navigate(["云视频预约待审核"])
    assert res.ok is False
    assert res.meta["failure_class"] == FailureClass.PERCEPTION_EMPTY.value
    assert called == {"llm": 0, "vlm": 0}
    assert not any(c[0] == "shot" for c in prim.calls)


async def test_s3_llm_and_s4_vision_coerce_accidental_open_on_collapsed_toggle_to_expand():
    """Round-1 review regression: when LLM/VLM mistakenly emits action='open' on a collapsed
    parent toggle or synthetic hamburger icon, the strategy coerces it to 'expand' so the
    engine reveals children and reaches the exact leaf at Tier A."""
    parent = Candidate(id="main:1", label="云视频预约", kind="toggle", visible=True, expanded=False, region="sidebar")
    exact_leaf = Candidate(
        id="main:2", label="云视频预约待审核", kind="link", visible=True,
        path=("云视频预约",), href_path="/cloudvideoappointlist", region="sidebar",
    )
    prim_llm = FakePrimitives(
        scans=[_scan(1, [parent]), _scan(2, [parent, exact_leaf])],
        acts=[
            {"ok": True, "via": "click", "effect": {"expanded_changed": True}},
            {"ok": True, "via": "click", "url": f"{ORIGIN}/cloudvideoappointlist", "effect": {"url_changed": True}},
        ],
        verifies=[STRONG],
    )

    async def llm_says_open_on_toggle(_payload):
        return {"action": "open", "candidate_id": "main:1", "confidence": "high"}

    res_llm = await NavigationEngine(
        prim_llm, llm_strategy=LlmStrategy(llm_says_open_on_toggle),
    ).navigate(["预约管理", "云视频预约待审核"])
    assert res_llm.ok is True
    assert res_llm.meta["tier"] == "A"
    assert res_llm.meta["resolved_menu_path"] == ["预约管理", "云视频预约待审核"]

    # Vision mistakenly emits action="open" on unlabeled hamburger main:pt1 -> coerced to expand!
    pt_toggle = Candidate(id="main:pt1", label="导航菜单", kind="toggle", visible=True, region="top")
    prim_vis = FakePrimitives(
        scans=[
            _scan(1, [], clusters=0),
            ScanResult(2, [pt_toggle], {"generation": 2, "clusters": 0, "point_candidate_id": "main:pt1"}),
            _scan(3, [exact_leaf]),
        ],
        acts=[
            {"ok": True, "via": "click", "effect": {"visible_items_increased": True}},
            {"ok": True, "via": "click", "url": f"{ORIGIN}/cloudvideoappointlist", "effect": {"url_changed": True}},
        ],
        verifies=[STRONG],
    )
    vlm_says_open = VisionStrategy(
        vision_caller=lambda _m: json.dumps({"action": "open", "label": None, "x_ratio": 0.04, "y_ratio": 0.06}),
        env={"WORKPAL_PAGE_VISION": "local"},
    )
    res_vis = await NavigationEngine(prim_vis, vision_strategy=vlm_says_open).navigate(["云视频预约待审核"])
    assert res_vis.ok is True
    assert res_vis.meta["tier"] == "A"
    assert res_vis.meta["resolved_menu_path"] == ["云视频预约待审核"]


# ---- P0 + P1 audit hardening regressions ----


async def test_p0_landing_effect_only_and_verify_error_boundaries(tmp_path):
    """P0-4:
    - Unattended mode and memory hits must NEVER accept `effect_only` (prevents /login redirect false positives).
    - Interactive exact match with `effect_only` asks `confirmMenu` instead of silently passing.
    - Verify transport error returns `verify_error` and does NOT penalize NavMemoryStore.
    """
    cand = _candidate("main:1", "机构信息", kind="link", href_path="/org", region="sidebar")
    # 1. Unattended mode rejects effect_only as LANDING_UNCONFIRMED.
    prim_u = FakePrimitives(
        [_scan(1, [cand])],
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/login", "effect": {"url_changed": True}}],
        verifies=[{"signals": [], "contradictions": []}],
    )
    res_u = await NavigationEngine(prim_u, mode="unattended").navigate(["机构信息"])
    assert res_u.ok is False and res_u.meta["error"] == "LANDING_UNCONFIRMED"

    # 2. Interactive Tier A with effect_only pauses with confirmMenu (does not auto-pass /login).
    prim_i = FakePrimitives(
        [_scan(1, [cand])],
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/login", "effect": {"url_changed": True}}],
        verifies=[{"signals": [], "contradictions": []}],
    )
    res_i = await NavigationEngine(prim_i, mode="interactive").navigate(["机构信息"])
    assert res_i.ok is False and res_i.reason == "confirmMenu"

    # 3. Verify timeout error does NOT increment NavMemoryStore consecutive_failures.
    store = NavMemoryStore(tmp_path, owner_key="u1", app_id="app1")
    store.record_user_confirmed(
        origin=ORIGIN,
        requested_path=["办事处信息"],
        resolved_path=["机构信息"],
        fingerprint=NavFingerprint.from_candidate(cand),
    )
    prim_err = FakePrimitives(
        [_scan(1, [cand])],
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/org", "effect": {"url_changed": True}}],
        verifies=[{"signals": [], "contradictions": [], "error": "NAVIGATION_TIMEOUT"}],
    )
    res_err = await NavigationEngine(prim_err, memory=store, origin=ORIGIN).navigate(["办事处信息"])
    assert res_err.ok is False and res_err.meta["failure_class"] == FailureClass.BUDGET_EXCEEDED.value
    entry = store.lookup(ORIGIN, ["办事处信息"])
    assert entry is not None and entry.consecutive_failures == 0


async def test_p0_expanded_parents_normalized_and_already_expanded_parent_not_collapsed():
    """P0-5:
    - Whitespace/case differences between user parent and DOM parent never cause expand/collapse loops.
    - An already-expanded parent is never clicked (and collapsed) before S3 runs.
    """
    expanded_parent = _candidate(
        "main:1", "云视频 预约", kind="toggle", visible=True, expanded=True, region="sidebar",
    )
    sibling_leaf = _candidate("main:2", "预约待办", kind="link", path=("云视频 预约",), href_path="/todo", region="sidebar")
    prim = FakePrimitives(
        [_scan(1, [expanded_parent, sibling_leaf])],
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/todo", "effect": {"url_changed": True}}],
        verifies=[STRONG],
    )

    async def _propose(_p):
        return {"action": "open", "candidate_id": "main:2", "confidence": "high"}

    llm = LlmStrategy(_propose)
    res = await NavigationEngine(prim, llm_strategy=llm).navigate(["云视频预约", "视频待办"])
    act_labels = [c[1] for c in prim.calls if c[0] == "act"]
    # Should NOT have clicked main:1 (already expanded) before S3 proposed main:2!
    assert act_labels == ["预约待办"]
    assert res.reason == "confirmMenu"

    # Collapsed parent with whitespace diff expands AT MOST ONCE (no infinite toggle loop!).
    collapsed_parent = _candidate(
        "main:1", "云视频 预约", kind="toggle", visible=True, expanded=False, region="sidebar",
    )
    prim_loop = FakePrimitives(
        [_scan(1, [collapsed_parent]), _scan(2, [collapsed_parent])],
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/home", "effect": {"expanded_changed": True}}],
    )
    res_loop = await NavigationEngine(prim_loop).navigate(["云视频预约", "不存在页面"])
    assert res_loop.ok is False and res_loop.meta["failure_class"] != FailureClass.BUDGET_EXCEEDED.value
    assert [c[1] for c in prim_loop.calls if c[0] == "act"] == ["云视频 预约"]


async def test_p0_duplicate_leaf_under_wrong_parent_expands_requested_parent_first():
    """P0-6: When '财务管理' is collapsed and '人事管理 -> 审批列表' is visible, expand '财务管理' first."""
    hr_leaf = _candidate("main:1", "审批列表", kind="link", path=("人事管理",), href_path="/hr/approve", region="sidebar")
    fin_parent = _candidate("main:2", "财务管理", kind="toggle", visible=True, expanded=False, region="sidebar")
    fin_leaf = _candidate("main:3", "审批列表", kind="link", path=("财务管理",), href_path="/fin/approve", region="sidebar")
    prim = FakePrimitives(
        [_scan(1, [hr_leaf, fin_parent]), _scan(2, [hr_leaf, fin_parent, fin_leaf])],
        acts=[
            {"ok": True, "via": "click", "url": f"{ORIGIN}/home", "effect": {"expanded_changed": True}},
            {"ok": True, "via": "click", "url": f"{ORIGIN}/fin/approve", "effect": {"url_changed": True}},
        ],
        verifies=[STRONG],
    )
    res = await NavigationEngine(prim).navigate(["财务管理", "审批列表"])
    assert res.ok is True
    assert [c[1] for c in prim.calls if c[0] == "act"] == ["财务管理", "审批列表"]
    assert res.meta["resolved_menu_path"] == ["财务管理", "审批列表"]


async def test_p0_vision_point_miss_fresh_scan():
    # Vision point scan misses point_candidate_id -> must adopt generation=2 for label fallback!
    leaf_g1 = _candidate("main:2", "机构信息", kind="link", href_path="/org", region="sidebar")
    leaf_g2 = _candidate("main:2", "机构信息", kind="link", href_path="/org", region="sidebar")
    used_generations: list[int] = []

    class GenTrackingPrimitives(FakePrimitives):
        async def act(self, scan, candidate, *, via: str, label: str, expect_list_api: bool = False, kind_hint=None, expected=None):
            used_generations.append(scan.generation)
            return await super().act(scan, candidate, via=via, label=label, expect_list_api=expect_list_api, kind_hint=kind_hint, expected=expected)

    prim_v = GenTrackingPrimitives(
        [_scan(1, [leaf_g1]), _scan(2, [leaf_g2])],  # 2nd scan is scan(point) without point_candidate_id!
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/org", "effect": {"url_changed": True}}],
        verifies=[STRONG],
    )
    vlm = VisionStrategy(
        vision_caller=lambda _m: json.dumps({"action": "open", "label": "机构信息", "x_ratio": 0.5, "y_ratio": 0.5}),
        env={"WORKPAL_PAGE_VISION": "local"},
    )
    res_v = await NavigationEngine(prim_v, vision_strategy=vlm).navigate(["办事处信息"])
    assert res_v.reason == "confirmMenu"
    assert used_generations == [2]


async def test_p1_contrast_boundaries_badges_cjk_pii_and_deferred_alias():
    """P1:
    - English contrast tokens require word boundaries ('install', 'firewall', 'mysql' do NOT false-positive).
    - Trailing numeric badge counts ('待审核 12', '待审核(5)') do NOT trigger contrast_conflict.
    - CJK-adjacent PII is redacted in S3 prompt & target_menu_path.
    - NavTokenStore does NOT persist session alias until `confirm_alias` is called after nav succeeds.
    - `authorized_override` with `expected_fingerprint` disambiguates duplicate-label siblings without looping.
    """
    from jiuwenswarm.genesis_workbench.navigation.ask import NavTokenStore
    from jiuwenswarm.genesis_workbench.navigation.strategies.llm import build_llm_candidate_payload, sanitize_prompt_for_nav

    assert contrast_conflict("Apps", "Installed Apps") is False
    assert contrast_conflict("Rules", "Firewall Rules") is False
    assert contrast_conflict("MySQL", "MySQL管理") is False
    assert contrast_conflict("All Orders", "My Orders") is True
    assert contrast_conflict("待审核", "待审核 12") is False
    assert contrast_conflict("待审核", "待审核(5)") is False
    assert contrast_conflict("云视频预约待审核", "云视频预约已审核") is True

    masked = sanitize_prompt_for_nav("手机号13812345678的预约，邮箱alice@corp.com记录，token=abc123")
    assert "13812345678" not in masked and "alice@corp.com" not in masked and "abc123" not in masked
    scan_obj = _scan(1, [_candidate("main:1", "预约管理", kind="link", href_path="/a", region="sidebar")])
    payload, _ = build_llm_candidate_payload(scan_obj, target=["13812345678预约"], prompt="查13812345678")
    assert "13812345678" not in json.dumps(payload, ensure_ascii=False)

    # Deferred alias in NavTokenStore: consume() alone does NOT register alias for choose_menu.
    tokens = NavTokenStore()
    rec = tokens.issue(
        session_id="wb_1", turn_id="t1", action="choose_menu",
        requested_menu_path=["审批"], original_prompt="打开审批",
        raw_options=[{"label": "审批A", "path": [], "href_path": "/a", "kind": "link", "frame": "main"}],
    )
    assert rec is not None
    choice = tokens.consume(token=rec["nav_token"], option_id=rec["options"][0]["id"], session_id="wb_1")
    assert choice is not None
    assert tokens.lookup_confirmed_alias(["审批"]) is None
    tokens.confirm_alias(choice.requested_menu_path, choice.selected.full_menu_path)
    assert tokens.lookup_confirmed_alias(["审批"]) == ["审批A"]

    # Duplicate-label siblings with empty parent path disambiguated by expected_fingerprint on authorized_override!
    dup_a = _candidate("main:1", "明细", kind="link", href_path="/dept-a/detail", region="sidebar")
    dup_b = _candidate("main:2", "明细", kind="link", href_path="/dept-b/detail", region="sidebar")
    prim_dup = FakePrimitives(
        [_scan(1, [dup_a, dup_b])],
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/dept-b/detail", "effect": {"url_changed": True}}],
        verifies=[STRONG],
    )
    res_dup = await NavigationEngine(
        prim_dup,
        authorized_override=True,
        expected_fingerprint=NavFingerprint.from_candidate(dup_b),
    ).navigate(["明细"])
    assert res_dup.ok is True
    assert res_dup.meta["nav_fingerprint"]["href_path"] == "/dept-b/detail"

    # If the user's explicitly chosen href_path disappeared and only the OTHER sibling remains,
    # authorized_override must report FINGERPRINT_DRIFT rather than clicking the wrong sibling.
    prim_drift = FakePrimitives([_scan(1, [dup_a])])
    res_drift = await NavigationEngine(
        prim_drift,
        authorized_override=True,
        expected_fingerprint=NavFingerprint.from_candidate(dup_b),
    ).navigate(["明细"])
    assert res_drift.ok is False and res_drift.meta["failure_class"] == FailureClass.FINGERPRINT_DRIFT.value


async def test_false_positive_medium_landing_without_transition_stops_without_goto():
    leaf = _candidate("main:2", "证明申请", kind="link", href_path="/staging/proofApply", region="sidebar")
    medium_only = {"signals": [{"name": "active_menu", "strength": "medium"}], "contradictions": [], "url": f"{ORIGIN}/index"}
    prim = FakePrimitives(
        [_scan(1, [leaf])],
        acts=[{"ok": True, "via": "click", "url": f"{ORIGIN}/index", "effect": {"expanded_changed": True}}],
        verifies=[medium_only, STRONG],
    )
    result = await NavigationEngine(prim).navigate(["证明申请"])
    assert not result.ok and result.meta["error"] == "LANDING_UNCONFIRMED"
    assert [call[2] for call in prim.calls if call[0] == "act"] == ["click"]

    # 3. NAVIGATION_NO_EFFECT on a leaf with known href_path must require 'strong' (URL match) for already_on_target.
    prim_no_effect = FakePrimitives(
        [_scan(1, [leaf])],
        acts=[
            {"ok": False, "error": "NAVIGATION_NO_EFFECT", "url": f"{ORIGIN}/index"},
            {"ok": False, "error": "NAVIGATION_NO_EFFECT", "url": f"{ORIGIN}/index"},
        ],
        verifies=[medium_only],
    )
    res_no_effect = await NavigationEngine(prim_no_effect).navigate(["证明申请"])
    assert res_no_effect.ok is False
    assert res_no_effect.meta["failure_class"] == FailureClass.NO_EFFECT.value


@pytest.mark.parametrize("reply", [
    {"ok": False, "error": "NAVIGATION_NO_EFFECT", "dispatched": True},
    {"ok": False, "error": "ACTION_FAILED"},
    {"ok": False, "error": "CONNECTION_LOST"},
    {"error": "WORKBENCH_IDENTITY_CHANGED", "reason": "localStorage_changed"},
    {},
    {"ok": True, "dispatched": False},
])
async def test_adapter_ambiguous_dispatch_blocks_further_actions(tmp_path, reply):
    calls = []

    async def handler(tool, args):
        calls.append(tool)
        if tool == "workbench_list_apis":
            return True, json.dumps({"seq": 0, "apis": []})
        if tool == "workbench_nav_scan":
            return True, _payload_scan([_leaf_payload()])
        if tool == "workbench_nav_verify":
            return True, json.dumps({"action_id": "fixture-action", "signals": []})
        return True, json.dumps(reply)

    collector = _collector(tmp_path, handler)
    result = await run_guided_navigation(collector, ["云视频预约待审核"])
    assert not result.ok and result.meta["dispatch_unverified"]
    assert calls[:3] == ["workbench_list_apis", "workbench_nav_scan", "workbench_nav_act"]
    assert calls.count("workbench_nav_act") == 1
    assert list(collector.evidence.pending_operations.values()) == [("workbench_nav_act", collector.context_tab_id)]


@pytest.mark.parametrize("failure", [ConnectionError, asyncio.CancelledError])
async def test_interrupted_act_preserves_pending_operation(tmp_path, failure):
    async def handler(tool, args):
        if tool == "workbench_list_apis":
            return True, json.dumps({"seq": 0, "apis": []})
        if tool == "workbench_nav_scan":
            return True, _payload_scan([_leaf_payload()])
        assert tool == "workbench_nav_act"
        raise failure()

    collector = _collector(tmp_path, handler)
    with pytest.raises(failure):
        await run_guided_navigation(collector, ["云视频预约待审核"])
    assert list(collector.evidence.pending_operations.values()) == [("workbench_nav_act", collector.context_tab_id)]


