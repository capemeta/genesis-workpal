"""Regression tests for:
1. Unlocking 'Save as Observed Recipe' (`recipeCandidate`) in historical session preview (same-app `turn.done` only).
2. Route-scoped `page_tap` filtering (prevents stale cross-route SPA API leakage).
3. Already-on-target navigation (`NAVIGATION_NO_EFFECT` + strong/medium landing verification).
4. Post-navigation warm-CDP reuse & cold-CDP bounded safe reload (`recover_current_page_cdp_apis`).
5. Cold-CDP `page_tap` auto-hydration on direct `route="data"` (`hydrate_page_tap_api_sources`).
6. Canonicalizing host-known API metadata (`items_path`, `detectedPageParam`) before dual-pass `_compare_requirements`
   to eliminate cosmetic `conflictScope` false alarms while keeping genuine conflicts strict.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.genesis_workbench import history_store
from jiuwenswarm.genesis_workbench.live_source_hydration import (
    filter_captured_apis_for_live_route,
    has_target_business_api,
    hydrate_page_tap_api_sources,
    recover_current_page_cdp_apis,
    safe_reload_current_page,
)
from jiuwenswarm.genesis_workbench.navigation.engine import NavigationEngine
from jiuwenswarm.genesis_workbench.navigation.models import Candidate, ScanResult
from jiuwenswarm.genesis_workbench.task_execution import validate_sources
from jiuwenswarm.genesis_workbench.task_planning import (
    BrowserRead,
    RequirementConflict,
    SourceContractError,
    TaskIntent,
    _canonicalize_api_sources_from_catalog,
    _compare_requirements,
    api_catalog,
)


ORIGIN = "https://cloudcertify.example.test:8443"
TAB_ID = "tab_0123456789abcdef0123456789abcdef"


def _sample_recipe_candidate(app_id: str = "app_cert") -> dict[str, Any]:
    return {
        "suggested_name": "证明申请统计",
        "app_id": app_id,
        "app_name": "政务数据协同平台",
        "original_prompt": "打开云证明工作台下的证明申请菜单，统计证明申请的所有记录数",
        "menu_path": ["云证明工作台", "证明申请"],
        "target_url_path": "/staging/proofApply",
        "api_url_path": "/prod-api/cert/proofApply/list",
        "items_path": "rows",
        "page_param": "pageNum",
        "full_scope": True,
        "metrics": [{"metric": "count"}],
        "deliverables": ["chart", "xlsx"],
        "field_labels": {"status": "状态"},
        "exclusions": [],
        "metric_labels": ["记录数"],
    }


def test_history_preserves_sanitized_recipe_candidate_for_ended_same_app_turn(tmp_path: Path) -> None:
    session_id = "wb_hist_recipe_ok_1"
    turn_id = "wbt_done_001"
    session_dir = tmp_path / session_id
    session_dir.mkdir(parents=True)
    history_store.save_session_snapshot(
        wb_session_id=session_id,
        app_id="app_cert",
        app_name="政务数据协同平台",
        messages=[
            {"id": "u1", "role": "user", "content": "统计证明申请"},
            {
                "id": "a1",
                "role": "assistant",
                "content": "已完成统计",
                "runtimeTurnId": turn_id,
                "recipeCandidate": {
                    **_sample_recipe_candidate("app_cert"),
                    "unexpected_secret": "should-be-stripped",
                },
            },
        ],
        owner_key="owner_1",
        base_dir=tmp_path,
    )
    (session_dir / "turns.jsonl").write_text(
        json.dumps({"turn_id": turn_id, "event": "turn.done", "mode": "guided_auto"}) + "\n",
        encoding="utf-8",
    )

    detail = history_store.get_session_detail(session_id, owner_key="owner_1", base_dir=tmp_path)
    assistant_msg = detail["messages"][1]
    assert assistant_msg["historyExecution"] == "ended"
    cand = assistant_msg.get("recipeCandidate")
    assert isinstance(cand, dict)
    assert cand["suggested_name"] == "证明申请统计"
    assert cand["app_id"] == "app_cert"
    assert cand["api_url_path"] == "/prod-api/cert/proofApply/list"
    assert cand["metric_labels"] == ["记录数"]
    assert "unexpected_secret" not in cand


@pytest.mark.parametrize(
    "terminal_event,cand_app_id,continued_from",
    [
        ("turn.error", "app_cert", None),
        ("turn.incomplete", "app_cert", None),
        ("turn.cancelled", "app_cert", None),
        ("turn.done", "other_app_id", None),
        ("turn.done", "app_cert", "wb_other_session"),
    ],
)
def test_history_strips_recipe_candidate_for_non_ended_cross_app_or_continued_turns(
    tmp_path: Path,
    terminal_event: str,
    cand_app_id: str,
    continued_from: str | None,
) -> None:
    session_id = f"wb_hist_strip_{terminal_event.replace('.', '_')}_{cand_app_id}"
    turn_id = "wbt_strip_001"
    session_dir = tmp_path / session_id
    session_dir.mkdir(parents=True)
    msg: dict[str, Any] = {
        "id": "a1",
        "role": "assistant",
        "content": "结果",
        "runtimeTurnId": turn_id,
        "recipeCandidate": _sample_recipe_candidate(cand_app_id),
    }
    if continued_from:
        msg["continuedFromSessionId"] = continued_from
    history_store.save_session_snapshot(
        wb_session_id=session_id,
        app_id="app_cert",
        app_name="政务数据协同平台",
        messages=[{"id": "u1", "role": "user", "content": "统计"}, msg],
        owner_key="owner_1",
        base_dir=tmp_path,
    )
    (session_dir / "turns.jsonl").write_text(
        json.dumps({"turn_id": turn_id, "event": terminal_event, "mode": "guided_auto"}) + "\n",
        encoding="utf-8",
    )

    detail = history_store.get_session_detail(session_id, owner_key="owner_1", base_dir=tmp_path)
    assert "recipeCandidate" not in detail["messages"][1]


def test_filter_captured_apis_for_live_route_drops_stale_cross_route_entries() -> None:
    captured = [
        {
            "reqId": "api-9",
            "urlPath": "/prod-api/cert/proofApply/list",
            "documentUrl": f"{ORIGIN}/staging/proofApply?pageNum=1",
            "source": "page_tap",
        },
        {
            "reqId": "api-10",
            "urlPath": "/prod-api/home/overview",
            "documentUrl": f"{ORIGIN}/index?firstLogin=1",
            "source": "page_tap",
        },
        {
            "reqId": "api-11",
            "urlPath": "/prod-api/hash/orders",
            "documentUrl": f"{ORIGIN}/app#/orders?status=open",
            "source": "page_tap",
        },
        {
            "reqId": "api-12",
            "urlPath": "/prod-api/legacy/no-doc",
            "source": "page_tap",
        },
    ]

    on_index = filter_captured_apis_for_live_route(captured, f"{ORIGIN}/index")
    assert [a["reqId"] for a in on_index] == ["api-10", "api-12"]

    on_proof = filter_captured_apis_for_live_route(captured, f"{ORIGIN}/staging/proofApply?pageNum=2#top")
    assert [a["reqId"] for a in on_proof] == ["api-9", "api-12"]

    on_hash_orders = filter_captured_apis_for_live_route(captured, f"{ORIGIN}/app#/orders?page=3")
    assert [a["reqId"] for a in on_hash_orders] == ["api-11", "api-12"]

    on_hash_other = filter_captured_apis_for_live_route(captured, f"{ORIGIN}/app#/invoices")
    assert [a["reqId"] for a in on_hash_other] == ["api-12"]


class _FakeNavPrimitives:
    href_path = "/staging/proofApply"

    def __init__(self, *, verify_signals: list[dict[str, Any]], contradictions: list[dict[str, Any]] | None = None):
        self._signals = verify_signals
        self._contradictions = contradictions or []
        self.verify_calls = 0

    async def baseline_seq(self) -> int:
        return 10

    async def scan(self, target_hint: str = "") -> tuple[ScanResult, dict[str, Any]]:
        leaf = Candidate(
            id="m_proof",
            label="证明申请",
            path=("云证明工作台",),
            visible=True,
            expanded=False,
            unsafe=False,
            kind="menu",
            frame="main",
            href_path=self.href_path,
        )
        scan = ScanResult(
            generation=1,
            candidates=[leaf],
            stats={"clusters": 1},
        )
        return scan, {"ok": True}

    async def act(self, scan: ScanResult, cand: Candidate, **kwargs: Any) -> dict[str, Any]:
        return {
            "ok": False,
            "error": "NAVIGATION_NO_EFFECT",
            "url": f"{ORIGIN}/staging/proofApply",
            "effect": {"url_changed": False, "doc_replaced": False, "new_list_api_count": 0},
        }

    async def verify(self, expected: dict[str, Any]) -> dict[str, Any]:
        self.verify_calls += 1
        return {
            "url": f"{ORIGIN}/staging/proofApply",
            "signals": self._signals,
            "contradictions": self._contradictions,
        }


@pytest.mark.parametrize(
    "href,strength,signal,accepted",
    [
        ("/staging/proofApply", "strong", "url_match", True),
        ("/staging/proofApply", "medium", "active_menu", False),
        ("", "medium", "active_menu", True),
    ],
)
def test_navigation_engine_already_on_target_requires_url_match_for_known_href(
    href: str, strength: str, signal: str, accepted: bool,
) -> None:
    prim = _FakeNavPrimitives(verify_signals=[{"strength": strength, "name": signal}])
    prim.href_path = href
    engine = NavigationEngine(prim, mode="interactive")
    res = asyncio.run(engine.navigate(["云证明工作台", "证明申请"]))
    assert res.ok is accepted
    if accepted:
        assert res.meta["already_on_target"] is True
        assert res.meta["via_click"] is False
    assert prim.verify_calls == 1


def test_navigation_engine_rejects_no_effect_when_landing_not_strong_or_medium() -> None:
    prim_weak = _FakeNavPrimitives(verify_signals=[{"strength": "weak", "name": "title"}])
    engine = NavigationEngine(prim_weak, mode="interactive")
    res = asyncio.run(engine.navigate(["云证明工作台", "证明申请"]))
    assert res.ok is False

    prim_contra = _FakeNavPrimitives(
        verify_signals=[{"strength": "strong", "name": "url_match"}],
        contradictions=[{"name": "login_page"}],
    )
    engine2 = NavigationEngine(prim_contra, mode="interactive")
    res2 = asyncio.run(engine2.navigate(["云证明工作台", "证明申请"]))
    assert res2.ok is False


def test_recover_current_page_cdp_apis_reuses_warm_cdp_without_reload() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_read(tool: str, args: dict[str, Any]) -> tuple[bool, str]:
        calls.append((tool, dict(args)))
        if tool == "workbench_page_profile":
            return True, json.dumps({"url": f"{ORIGIN}/staging/proofApply", "tables": [{"headers": ["颁证部门", "状态"]}], "apis": []})
        if tool == "workbench_list_apis":
            return True, json.dumps({
                "apis": [
                    {
                        "reqId": "req_cdp_7",
                        "method": "GET",
                        "urlPath": "/prod-api/cert/proofApply/list?pageNum=1",
                        "documentUrl": f"{ORIGIN}/staging/proofApply",
                        "itemsPath": "rows",
                        "itemCount": 10,
                        "totalCount": 399,
                        "sampleKeys": ["id", "status", "certification.dept.deptName"],
                        "seq": 7,
                    },
                    {
                        "reqId": "req_other_route",
                        "method": "GET",
                        "urlPath": "/prod-api/other/list",
                        "documentUrl": f"{ORIGIN}/index",
                        "itemsPath": "rows",
                        "itemCount": 5,
                        "sampleKeys": ["id"],
                        "seq": 6,
                    },
                ],
            })
        raise AssertionError(f"Should not call {tool}")

    collector = SimpleNamespace(
        read_registered_browser=fake_read,
        browser_read_lock=asyncio.Lock(),
    )
    _prof, _raw, tbls, choices, reloaded, unsafe = asyncio.run(
        recover_current_page_cdp_apis(
            collector,
            context_tab_id=TAB_ID,
            referenced_tabs=[],
            allowed_origins={ORIGIN},
            live_url=f"{ORIGIN}/staging/proofApply",
            trial_requested=False,
            allow_reload=True,
            merge_alignments=lambda a, _b: a,
        )
    )
    assert reloaded is False
    assert unsafe is False
    assert len(tbls) == 1
    assert [c["reqId"] for c in choices] == ["req_cdp_7"]
    assert all(name != "workbench_reload_current_page" for name, _ in calls)


async def _check_access() -> None:
    return None


def _protected_collector(read, *, secondary=False):
    async def reload_target(tab):
        if secondary:
            return await read(tab, "workbench_reload_current_page", {})
        return await read("workbench_reload_current_page", {})

    return SimpleNamespace(
        read_secondary_browser=read if secondary else None,
        read_registered_browser=None if secondary else read,
        protected_reload=reload_target,
        exec_mode="guided_auto",
        runtime_permissions={"navigate", "read_api_data", "fetch_paginated"},
        read_target_tabs={TAB_ID: "orders"},
        pending_effects=[],
        check_runtime_access=_check_access,
        browser_read_lock=asyncio.Lock(),
    )


@pytest.mark.parametrize("protected", [False, True])
def test_recover_current_page_cdp_apis_requires_host_operation(protected: bool) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    reloaded_flag = {"done": False}

    async def fake_read(tool: str, args: dict[str, Any]) -> tuple[bool, str]:
        calls.append((tool, dict(args)))
        if tool == "workbench_page_profile":
            return True, json.dumps({"url": f"{ORIGIN}/staging/proofApply", "tables": [{"headers": ["状态"]}], "apis": []})
        if tool == "workbench_list_apis":
            if not reloaded_flag["done"]:
                return True, json.dumps({"apis": []})
            return True, json.dumps({
                "apis": [{
                    "reqId": "req_fresh_20",
                    "method": "GET",
                    "urlPath": "/prod-api/cert/proofApply/list?pageNum=1",
                    "documentUrl": f"{ORIGIN}/staging/proofApply",
                    "itemsPath": "rows",
                    "itemCount": 10,
                    "totalCount": 399,
                    "sampleKeys": ["id", "status"],
                    "seq": 20,
                }],
            })
        if tool == "workbench_reload_current_page":
            reloaded_flag["done"] = True
            return True, json.dumps({"ok": True, "nav_start_seq": 15, "url": f"{ORIGIN}/staging/proofApply"})
        return False, "{}"

    collector = _protected_collector(fake_read)
    if not protected:
        collector.protected_reload = None
    _prof, _raw, _tbls, choices, reloaded, unsafe = asyncio.run(
        recover_current_page_cdp_apis(
            collector,
            context_tab_id=TAB_ID,
            referenced_tabs=[],
            allowed_origins={ORIGIN},
            live_url=f"{ORIGIN}/staging/proofApply",
            trial_requested=False,
            allow_reload=True,
            merge_alignments=lambda a, _b: a,
            settle_interval_s=0.0,
        )
    )
    if not protected:
        assert not reloaded and not unsafe and not choices
        assert _tbls == [{"headers": ["状态"]}]
        assert [name for name, _ in calls] == ["workbench_page_profile", "workbench_list_apis"]
        return
    assert reloaded is True
    assert unsafe is False
    assert [c["reqId"] for c in choices] == ["req_fresh_20"]
    assert sum(1 for name, _ in calls if name == "workbench_reload_current_page") == 1


@pytest.mark.parametrize(
    "receipt,unsafe",
    [
        (TimeoutError(), True),
        (ConnectionError(), True),
        ((False, ""), True),
        ((True, "{"), True),
        pytest.param((True, "[" * 5000 + "]" * 5000), True, id="nested-invalid-receipt"),
        ((False, '{"ok":false,"error":"READ_ONLY_POLICY_BLOCKED","reloaded":0}'), True),
        ((True, '{"ok":true}'), True),
        ((False, json.dumps({"ok": True, "nav_start_seq": 2, "url": ORIGIN})), True),
        ((False, '{"ok":false,"error":"RELOAD_CANCELLED","unsafe_effect":false,"nav_start_seq":1}'), True),
        ((True, json.dumps({"ok": True, "nav_start_seq": 2, "url": ORIGIN, "unsafe_effect": True})), True),
        ((True, json.dumps({"ok": True, "nav_start_seq": 2, "url": ORIGIN.replace("//", "//user@")})), True),
        ((False, '{"error":"RELOAD_TIMEOUT"}'), True),
        ((True, '{"ok":true,"nav_start_seq":1,"url":"https://outside.test"}'), True),
        ((True, json.dumps({"ok": True, "nav_start_seq": True, "url": ORIGIN})), True),
        ((True, json.dumps({"ok": True, "nav_start_seq": "bad", "url": ORIGIN})), True),
        ((True, '{"ok":true,"nav_start_seq":1}'), True),
        ((False, '{"ok":false,"error":"READ_ONLY_POLICY_BLOCKED"}'), False),
        ((False, '{"ok":false,"error":"RELOAD_OBSERVATION_UNAVAILABLE","unsafe_effect":false}'), False),
    ],
)
async def test_secondary_reload_stops_on_lost_or_invalid_receipt(receipt, unsafe) -> None:
    calls = []

    async def read_secondary(tab_id, tool, args):
        calls.append((tab_id, tool))
        if tool == "workbench_reload_current_page":
            if isinstance(receipt, Exception):
                raise receipt
            return receipt
        return True, '{"apis":[],"tables":[]}'

    collector = _protected_collector(read_secondary, secondary=True)
    result = await recover_current_page_cdp_apis(
        collector, context_tab_id=TAB_ID, target_tab_id="secondary", referenced_tabs=[],
        allowed_origins={ORIGIN}, live_url=ORIGIN, trial_requested=False, allow_reload=True,
        merge_alignments=lambda a, _b: a, settle_interval_s=0.0,
    )
    assert result[-1] is unsafe
    assert calls == [
        ("secondary", "workbench_page_profile"),
        ("secondary", "workbench_list_apis"),
        ("secondary", "workbench_reload_current_page"),
    ]
    assert not collector.browser_read_lock.locked()


async def test_reload_cancellation_keeps_unknown_effect_on_actual_tab() -> None:
    started = asyncio.Event()

    async def read_secondary(tab_id, tool, args):
        if tool == "workbench_reload_current_page":
            started.set()
            await asyncio.Event().wait()
        return True, '{"apis":[],"tables":[]}'

    collector = _protected_collector(read_secondary, secondary=True)
    task = asyncio.create_task(recover_current_page_cdp_apis(
        collector, context_tab_id=TAB_ID, target_tab_id="secondary", referenced_tabs=[],
        allowed_origins={ORIGIN}, live_url=ORIGIN, trial_requested=False, allow_reload=True,
        merge_alignments=lambda a, _b: a,
    ))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not collector.browser_read_lock.locked()
    assert len(collector.pending_effects) == 1
    assert collector.pending_effects[0]["tab_id"] == "secondary"
    assert collector.pending_effects[0]["tool"] == "workbench_reload_current_page"


@pytest.mark.parametrize("mode", ["unavailable", "warm", "protected", "lost"])
def test_hydrate_page_tap_api_sources_rebinds_cold_page_tap_to_live_cdp(mode: str) -> None:
    prompt = "统计所有证明申请记录数"
    intent = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{
                "kind": "api",
                "tab_id": TAB_ID,
                "req_id": "api-9",
                "items_path": "rows",
                "all_pages": True,
            }],
            "goals": [{"quote": prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )
    api_choices = api_catalog(
        TAB_ID,
        [{
            "reqId": "api-9",
            "method": "GET",
            "urlPath": "/prod-api/cert/proofApply/list?pageNum=1",
            "itemsPath": "rows",
            "itemCount": 10,
            "totalCount": 399,
            "sampleKeys": ["id", "status"],
            "source": "page_tap",
        }],
        [],
    )
    state = {"reloaded": False}

    async def fake_read(tool: str, args: dict[str, Any]) -> tuple[bool, str]:
        if tool == "workbench_list_apis":
            if not state["reloaded"] and mode != "warm":
                return True, json.dumps({"apis": []})
            return True, json.dumps({
                "apis": [{
                    "reqId": "req_cdp_99",
                    "method": "GET",
                    "urlPath": "/prod-api/cert/proofApply/list?pageNum=1&pageSize=10",
                    "documentUrl": f"{ORIGIN}/staging/proofApply",
                    "itemsPath": "rows",
                    "itemCount": 10,
                    "totalCount": 399,
                    "sampleKeys": ["id", "status"],
                    "seq": 99,
                }],
            })
        if tool == "workbench_reload_current_page":
            state["reloaded"] = True
            if mode == "lost":
                return False, ""
            return True, json.dumps({"ok": True, "nav_start_seq": 90, "url": f"{ORIGIN}/staging/proofApply"})
        return False, "{}"

    collector = _protected_collector(fake_read)
    if mode in {"unavailable", "warm"}:
        collector.protected_reload = None
    updated, updated_choices, unsafe = asyncio.run(
        hydrate_page_tap_api_sources(
            intent,
            api_choices,
            collector,
            context_tab_id=TAB_ID,
            allowed_origins={ORIGIN},
            live_url=f"{ORIGIN}/staging/proofApply",
            trial_requested=False,
            allow_reload=True,
            settle_interval_s=0.0,
        )
    )
    if mode == "unavailable":
        assert not state["reloaded"] and not unsafe
        assert updated == intent and updated_choices == api_choices
        with pytest.raises(SourceContractError) as exc:
            validate_sources(updated, collector, [], updated_choices)
        assert exc.value.code == "SOURCE_HOST_CAPTURE_REQUIRED"
        collector.runtime_permissions.remove("fetch_paginated")
        with pytest.raises(SourceContractError) as exc:
            validate_sources(updated, collector, [], updated_choices)
        assert exc.value.code == "SOURCE_PERMISSION_DENIED"
        return
    assert state["reloaded"] is (mode != "warm")
    if mode == "lost":
        assert unsafe and updated == intent and updated_choices == api_choices
        return
    assert unsafe is False
    assert isinstance(updated.sources[0], BrowserRead)
    assert updated.sources[0].req_id == "req_cdp_99"
    assert any(item["reqId"] == "req_cdp_99" for item in updated_choices)
    validate_sources(updated, collector, [], updated_choices)


@pytest.mark.parametrize("url", [ORIGIN + "/orders", ORIGIN + "/other", "https://outside.test/orders"])
async def test_secondary_recovery_never_borrows_primary_or_stale_reference(url: str) -> None:
    calls = []
    async def read_secondary(tab, tool, args):
        calls.append((tab, tool))
        return True, json.dumps({"url": url, "tables": [{"table_index": 1}], "apis": []})

    collector = SimpleNamespace(read_secondary_browser=read_secondary, browser_read_lock=asyncio.Lock())
    refs = [
        {"tab_id": tab, "snapshot": {"url": url}, "apis": [
            {"reqId": "cdp-api-2", "method": "GET", "urlPath": "/list", "itemsPath": "rows"},
        ]}
        for tab in (TAB_ID, "secondary")
    ]
    _, _, tables, choices, reloaded, unsafe = await recover_current_page_cdp_apis(
        collector, context_tab_id=TAB_ID, target_tab_id="secondary", referenced_tabs=refs,
        allowed_origins={ORIGIN}, live_url=ORIGIN + "/orders", trial_requested=False, allow_reload=True,
        merge_alignments=lambda a, _b: a,
    )
    assert not reloaded and not unsafe and not has_target_business_api(choices, "secondary")
    assert calls[0] == ("secondary", "workbench_page_profile")
    if url == ORIGIN + "/orders":
        assert len(calls) == 2 and calls[1] == ("secondary", "workbench_list_apis")
        assert has_target_business_api(choices, TAB_ID) and tables
    else:
        assert len(calls) == 1 and not tables and not choices


async def test_reload_cancelled_before_dispatch_has_no_pending_effect() -> None:
    calls = []
    async def read(tool, args):
        calls.append(tool)
        return True, "{}"

    collector = _protected_collector(read)
    async with collector.browser_read_lock:
        task = asyncio.create_task(safe_reload_current_page(
            collector, context_tab_id=TAB_ID, allowed_origins={ORIGIN},
        ))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not calls and not collector.pending_effects
    collector.runtime_permissions.remove("navigate")
    result = await safe_reload_current_page(collector, context_tab_id=TAB_ID, allowed_origins={ORIGIN})
    assert not result.ok and not result.unsafe_effect and not calls


def test_canonicalize_api_sources_eliminates_cosmetic_conflict_scope_but_keeps_real_conflicts() -> None:
    prompt = "统计所有记录数"
    catalog_ctx = {
        "apis": api_catalog(
            TAB_ID,
            [{
                "reqId": "req_1",
                "method": "GET",
                "urlPath": "/prod-api/cert/proofApply/list?pageNum=1",
                "itemsPath": "rows",
                "detectedPageParam": "pageNum",
                "itemCount": 10,
                "totalCount": 399,
                "sampleKeys": ["id", "status"],
            }],
            [],
        )
    }

    pass1 = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{
                "kind": "api",
                "tab_id": TAB_ID,
                "req_id": "req_1",
                "items_path": "rows",
                "page_param": "pageNum",
                "all_pages": True,
            }],
            "goals": [{"quote": prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )
    pass2 = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{
                "kind": "api",
                "tab_id": TAB_ID,
                "req_id": "req_1",
                "all_pages": True,
            }],
            "goals": [{"quote": prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )

    # Without canonicalization, omitted catalog fields triggered cosmetic conflictScope.
    with pytest.raises(RequirementConflict, match="conflictScope"):
        _compare_requirements(pass1, pass2)

    # After canonicalization from host catalog, both reconcile cleanly.
    c1 = _canonicalize_api_sources_from_catalog(pass1, catalog_ctx)
    c2 = _canonicalize_api_sources_from_catalog(pass2, catalog_ctx)
    _compare_requirements(c1, c2)
    assert isinstance(c2.sources[0], BrowserRead)
    assert c2.sources[0].items_path == "rows"
    assert c2.sources[0].page_param == "pageNum"

    # Real conflict (explicitly different page_param or all_pages) MUST still raise conflictScope.
    pass_conflict = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{
                "kind": "api",
                "tab_id": TAB_ID,
                "req_id": "req_1",
                "items_path": "rows",
                "page_param": "pageNo",
                "all_pages": True,
            }],
            "goals": [{"quote": prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )
    with pytest.raises(RequirementConflict, match="conflictScope"):
        _compare_requirements(
            _canonicalize_api_sources_from_catalog(pass1, catalog_ctx),
            _canonicalize_api_sources_from_catalog(pass_conflict, catalog_ctx),
        )


def test_canonicalize_strips_non_compare_api_record_key_while_preserving_compare_and_large_reads() -> None:
    """Single-source metric API reads must not false-conflict on optional record_key; compare and >10k reads stay strict."""
    prompt = "统计证明申请的所有记录数，按颁证部门和状态统计"
    small_catalog = {
        "apis": api_catalog(
            TAB_ID,
            [{
                "reqId": "api-17",
                "method": "GET",
                "urlPath": "/cloudcertify/cert/application/list",
                "itemsPath": "rows",
                "detectedPageParam": "pageNum",
                "totalCount": 399,
                "sampleKeys": ["id", "applyId", "certification.dept.deptName", "status"],
            }],
            [],
        )
    }

    p1 = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{
                "kind": "api",
                "tab_id": TAB_ID,
                "req_id": "api-17",
                "items_path": "rows",
                "record_key": "id",
                "all_pages": True,
            }],
            "goals": [{"quote": prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )
    p2 = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{
                "kind": "api",
                "tab_id": TAB_ID,
                "req_id": "api-17",
                "all_pages": True,
            }],
            "goals": [{"quote": prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )

    c1 = _canonicalize_api_sources_from_catalog(p1, small_catalog)
    c2 = _canonicalize_api_sources_from_catalog(p2, small_catalog)
    _compare_requirements(c1, c2)
    assert isinstance(c1.sources[0], BrowserRead)
    assert c1.sources[0].record_key is None
    assert c2.sources[0].record_key is None

    # Large (>10000) paginated API reads keep record_key intact and still fail closed on mismatch.
    large_catalog = {
        "apis": api_catalog(
            TAB_ID,
            [{
                "reqId": "api-17",
                "method": "GET",
                "urlPath": "/cloudcertify/cert/application/list",
                "itemsPath": "rows",
                "totalCount": 25000,
                "sampleKeys": ["id", "status"],
            }],
            [],
        )
    }
    lc1 = _canonicalize_api_sources_from_catalog(p1, large_catalog)
    lc2 = _canonicalize_api_sources_from_catalog(p2, large_catalog)
    assert lc1.sources[0].record_key == "id"
    with pytest.raises(RequirementConflict, match="conflictScope"):
        _compare_requirements(lc1, lc2)

    # Compare tasks MUST keep record_key and fail closed when Pass 1 and Pass 2 disagree.
    tab_b = "tab_" + "b" * 32
    cmp_prompt = "核对两页订单金额"
    cmp1 = TaskIntent.parse(
        cmp_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [
                {"kind": "api", "tab_id": TAB_ID, "req_id": "req_a", "record_key": "orderNo", "all_pages": True},
                {"kind": "api", "tab_id": tab_b, "req_id": "req_b", "record_key": "orderNo", "all_pages": True},
            ],
            "goals": [{"quote": cmp_prompt, "kind": "compare", "comparisons": [{"left": "amount", "right": "amt", "type": "decimal"}]}],
        },
    )
    cmp2 = TaskIntent.parse(
        cmp_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [
                {"kind": "api", "tab_id": TAB_ID, "req_id": "req_a", "record_key": "id", "all_pages": True},
                {"kind": "api", "tab_id": tab_b, "req_id": "req_b", "record_key": "orderNo", "all_pages": True},
            ],
            "goals": [{"quote": cmp_prompt, "kind": "compare", "comparisons": [{"left": "amount", "right": "amt", "type": "decimal"}]}],
        },
    )
    with pytest.raises(RequirementConflict, match="conflictScope"):
        _compare_requirements(
            _canonicalize_api_sources_from_catalog(cmp1, small_catalog),
            _canonicalize_api_sources_from_catalog(cmp2, small_catalog),
        )


def test_resolve_active_model_entry_respects_is_default_and_default_selection() -> None:
    """Workbench active model selection must honor `models.default_selection` and `is_default=True`."""
    from jiuwenswarm.genesis_workbench.egress_policy import resolve_active_model_entry

    cfg = {
        "models": {
            "defaults": [
                {
                    "model_id": "mdl_m31",
                    "is_default": False,
                    "model_client_config": {
                        "model_name": "MiniMax-M3.1-Flash",
                        "api_base": "https://api.minimaxi.com/v1",
                        "api_key": "k-1",
                        "client_provider": "OpenAI",
                    },
                    "model_config_obj": {"reasoning_level": "on"},
                },
                {
                    "model_id": "mdl_ds",
                    "is_default": True,
                    "model_client_config": {
                        "model_name": "DeepSeek-Flash",
                        "api_base": "https://api.minimaxi.com/v1",
                        "api_key": "k-2",
                        "client_provider": "OpenAI",
                    },
                    "model_config_obj": {"reasoning_level": ""},
                },
            ]
        }
    }
    active, candidates = resolve_active_model_entry(cfg)
    assert active is not None
    assert active["model_client_config"]["model_name"] == "DeepSeek-Flash"
    assert [c["model_client_config"]["model_name"] for c in candidates] == [
        "DeepSeek-Flash",
        "MiniMax-M3.1-Flash",
    ]

    # Explicit models.default_selection wins over list order / is_default flag.
    cfg_with_sel = {
        "models": {
            **cfg["models"],
            "default_selection": {"type": "model", "id": "mdl_m31"},
        }
    }
    active_sel, _ = resolve_active_model_entry(cfg_with_sel)
    assert active_sel is not None
    assert active_sel["model_client_config"]["model_name"] == "MiniMax-M3.1-Flash"

    # Keyless local models (api_key="") with is_default=True on second entry must still pick second entry.
    cfg_keyless = {
        "models": {
            "defaults": [
                {
                    "model_id": "mdl_local_0",
                    "is_default": False,
                    "model_client_config": {
                        "model_name": "local-slow-thinker",
                        "api_base": "http://127.0.0.1:11434/v1",
                        "api_key": "",
                        "client_provider": "OpenAI",
                    },
                },
                {
                    "model_id": "mdl_local_1",
                    "is_default": True,
                    "model_client_config": {
                        "model_name": "local-fast-default",
                        "api_base": "http://127.0.0.1:11434/v1",
                        "api_key": "",
                        "client_provider": "OpenAI",
                    },
                },
            ]
        }
    }
    active_local, _ = resolve_active_model_entry(cfg_keyless)
    assert active_local is not None
    assert active_local["model_client_config"]["model_name"] == "local-fast-default"


@pytest.mark.asyncio
async def test_interpret_timeout_retries_once_with_minimal_reasoning_and_parallelizes_direct_data() -> None:
    """Plan A: timeout retries once with minimal reasoning; direct current-page data requests parallelize extract+audit."""
    import asyncio
    from types import SimpleNamespace

    from jiuwenswarm.genesis_workbench.task_planning import PlanningFailure, interpret

    prompt = "统计下证明申请的所有记录数"
    plan_json = json.dumps(
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "api", "tab_id": TAB_ID, "req_id": "api-17", "all_pages": True}],
            "goals": [{"quote": prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
        ensure_ascii=False,
    )

    # 1. Timeout on first attempt retries once with reasoning={"mode": "disabled"} and succeeds.
    seen_reasonings: list[Any] = []
    attempt = {"n": 0}

    class _FakeReasoningModel:
        model_client_config = {
            "client_provider": "OpenAI",
            "api_base": "https://api.minimaxi.com/v1",
            "model_name": "MiniMax-M3.1-Flash",
        }
        model_config = SimpleNamespace(model_name="MiniMax-M3.1-Flash", reasoning={"mode": "enabled"})

        async def invoke(self, messages, max_tokens=8192, temperature=0, reasoning=None):
            attempt["n"] += 1
            seen_reasonings.append(reasoning)
            if attempt["n"] == 1:
                raise TimeoutError("slow reasoning")
            return SimpleNamespace(content=plan_json)

    ctx_no_apis = {"tab": TAB_ID, "apis": [], "tables": []}
    result = await interpret(_FakeReasoningModel(), prompt, ctx_no_apis)
    assert result.route == "data"
    assert seen_reasonings[0] is None
    assert seen_reasonings[1] == {"mode": "disabled"}

    # 2. Model already at minimal reasoning does NOT retry on timeout.
    already_min_calls = {"n": 0}

    class _AlreadyMinimalModel(_FakeReasoningModel):
        model_config = SimpleNamespace(model_name="MiniMax-M3.1-Flash", reasoning={"mode": "disabled"})

        async def invoke(self, messages, max_tokens=8192, temperature=0, reasoning=None):
            already_min_calls["n"] += 1
            raise TimeoutError("still timed out")

    with pytest.raises(PlanningFailure) as exc_info:
        await interpret(_AlreadyMinimalModel(), prompt, ctx_no_apis)
    assert exc_info.value.reason_code == "timeout"
    assert already_min_calls["n"] == 1

    # 3. Direct current-page data request with list API runs extract & data_audit concurrently.
    in_flight = {"cur": 0, "max": 0, "total": 0}

    async def concurrent_invoke(messages, max_tokens, temperature):
        in_flight["total"] += 1
        in_flight["cur"] += 1
        in_flight["max"] = max(in_flight["max"], in_flight["cur"])
        await asyncio.sleep(0.05)
        in_flight["cur"] -= 1
        return SimpleNamespace(content=plan_json)

    ctx_with_list_api = {
        "tab": TAB_ID,
        "apis": [{
            "tab_id": TAB_ID,
            "reqId": "api-17",
            "method": "GET",
            "urlPath": "/cloudcertify/cert/application/list",
            "itemsPath": "rows",
            "totalCount": 399,
            "sampleKeys": ["id", "status"],
        }],
        "tables": [],
    }
    conc_res = await interpret(SimpleNamespace(invoke=concurrent_invoke), prompt, ctx_with_list_api)
    assert conc_res.route == "data"
    assert in_flight["total"] == 2
    assert in_flight["max"] == 2

    # 4. In parallel mode, when extract resolves to non-data (clarify), background audit is cancelled immediately.
    audit_cancelled = {"flag": False}

    async def clarify_fast_audit_slow(messages, max_tokens, temperature):
        if "Audit the original request independently" in messages[0]["content"]:
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                audit_cancelled["flag"] = True
                raise
            return SimpleNamespace(content=plan_json)
        return SimpleNamespace(content=json.dumps({"route": "clarify", "question": "请确认统计口径"}, ensure_ascii=False))

    t0 = asyncio.get_running_loop().time()
    clarify_res = await interpret(SimpleNamespace(invoke=clarify_fast_audit_slow), prompt, ctx_with_list_api)
    elapsed = asyncio.get_running_loop().time() - t0
    assert clarify_res.route == "clarify"
    assert audit_cancelled["flag"] is True
    assert elapsed < 1.0


def test_percent_decimals_planning_canonicalization_and_staged_binding():
    from jiuwenswarm.genesis_workbench.field_clarification import detect_single_slot_field_conflict
    from jiuwenswarm.genesis_workbench.task_planning import (
        BrowserRead,
        DeferredGoal,
        Goal,
        NavigationTarget,
        PlanningFailure,
        RequirementConflict,
        TaskIntent,
        _canonicalize_api_sources_from_catalog,
        _compare_requirements,
        _is_field_only_bind_conflict,
        _validate_bound_against_staged,
    )
    from jiuwenswarm.genesis_workbench.verification import Metric

    tab_id = "tab_" + "c" * 32
    catalog = {
        "apis": [{
            "tab_id": tab_id,
            "reqId": "req_1",
            "method": "GET",
            "urlPath": "/api/cert/list",
            "itemsPath": "rows",
            "totalCount": 399,
            "sampleKeys": ["id", "status", "createdAt"],
        }],
    }

    # 1. Explicit default percent_decimals=2 & scalar percent_decimals canonicalize to None (prevents false conflictScope)
    first = TaskIntent(
        route="data",
        full_scope=True,
        sources=[BrowserRead(kind="api", tab_id=tab_id, req_id="req_1", all_pages=True)],
        goals=[
            Goal(quote="总记录数", kind="metric", metric=Metric(metric="count", percent_decimals=4)),
            Goal(quote="按状态统计", kind="metric", metric=Metric(metric="count", group_column="status", percent_decimals=2)),
        ],
    )
    second = TaskIntent(
        route="data",
        full_scope=True,
        sources=[BrowserRead(kind="api", tab_id=tab_id, req_id="req_1", all_pages=True)],
        goals=[
            Goal(quote="总记录数", kind="metric", metric=Metric(metric="count")),
            Goal(quote="按状态统计", kind="metric", metric=Metric(metric="count", group_column="status")),
        ],
    )
    c1 = _canonicalize_api_sources_from_catalog(first, catalog)
    c2 = _canonicalize_api_sources_from_catalog(second, catalog)
    _compare_requirements(c1, c2)
    assert c1.goals[0].metric.percent_decimals is None  # stripped on ungrouped scalar
    assert c1.goals[1].metric.percent_decimals is None  # default 2 normalized to None

    # 2. Time-bucket count/sum retains explicit non-default precision (4 decimals)
    ts_4 = TaskIntent(
        route="data",
        full_scope=True,
        sources=[BrowserRead(kind="api", tab_id=tab_id, req_id="req_1", all_pages=True)],
        goals=[Goal(quote="按月统计", kind="metric", metric=Metric(metric="count", date_column="createdAt", time_bucket="month", percent_decimals=4))],
    )
    assert _canonicalize_api_sources_from_catalog(ts_4, catalog).goals[0].metric.percent_decimals == 4

    # 3. Genuine non-default precision (4 vs None) is preserved and NOT treated as field-only diff
    prec_4 = TaskIntent(
        route="data",
        full_scope=True,
        sources=[BrowserRead(kind="api", tab_id=tab_id, req_id="req_1", all_pages=True)],
        goals=[Goal(quote="按状态统计", kind="metric", metric=Metric(metric="count", group_column="status", percent_decimals=4))],
    )
    prec_default = TaskIntent(
        route="data",
        full_scope=True,
        sources=[BrowserRead(kind="api", tab_id=tab_id, req_id="req_1", all_pages=True)],
        goals=[Goal(quote="按状态统计", kind="metric", metric=Metric(metric="count", group_column="status"))],
    )
    assert _canonicalize_api_sources_from_catalog(prec_4, catalog).goals[0].metric.percent_decimals == 4
    with pytest.raises(RequirementConflict):
        _compare_requirements(
            _canonicalize_api_sources_from_catalog(prec_4, catalog),
            _canonicalize_api_sources_from_catalog(prec_default, catalog),
        )
    assert _is_field_only_bind_conflict(prec_4, prec_default) is False
    assert detect_single_slot_field_conflict(prec_4, prec_default) is None

    # 4. Staged -> Bound validation enforces non-default percent_decimals on grouped goals while ignoring ungrouped scalar hints
    scalar_dg = DeferredGoal(quote="总记录数", kind="metric", metric_kind="count", percent_decimals=4)
    assert scalar_dg.percent_decimals is None
    staged = TaskIntent(
        route="staged_data",
        full_scope=True,
        navigation=NavigationTarget(menu_path=["证明申请"]),
        deferred_goals=[
            DeferredGoal(quote="按状态统计并保留4位小数", kind="metric", metric_kind="count", group_hint="状态", percent_decimals=4),
        ],
    )
    _validate_bound_against_staged(staged, prec_4)
    with pytest.raises(PlanningFailure):
        _validate_bound_against_staged(staged, prec_default)


@pytest.mark.asyncio
async def test_canonicalize_dom_sources_general_single_multi_table_pure_count_detail_and_bind() -> None:
    """General DOM source canonicalization eliminates cosmetic conflictScope while failing closed on real ambiguity."""
    from types import SimpleNamespace

    from jiuwenswarm.genesis_workbench.task_planning import (
        DeferredGoal,
        NavigationTarget,
        bind_data_intent,
    )

    # 1. Single-table grouped metric: 1-col vs 3-col required_headers + frame_id='main' + table_index=1
    prompt = "打开云视频预约中的 云视频预约待审核菜单，查看数量总数，并共计每个区县的数量，做成图表"
    single_table_ctx = {
        "tab": TAB_ID,
        "apis": [],
        "tables": [
            {
                "table_index": 1,
                "headers": ["操作", "预约单号", "申请人", "所在区县", "审核状态"],
            }
        ],
    }
    dom_p1 = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "context": ["打开云视频预约中的 云视频预约待审核菜单"],
            "sources": [{
                "kind": "dom",
                "tab_id": TAB_ID,
                "all_pages": True,
                "required_headers": ["所在区县"],
            }],
            "goals": [
                {"quote": "查看数量总数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "共计每个区县的数量", "kind": "metric", "metric": {"metric": "count", "group_column": "所在区县"}},
                {"quote": "做成图表", "kind": "chart"},
            ],
        },
    )
    dom_p2 = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "context": ["打开云视频预约中的 云视频预约待审核菜单"],
            "sources": [{
                "kind": "dom",
                "tab_id": TAB_ID,
                "all_pages": True,
                "frame_id": "main",
                "table_index": 1,
                "required_headers": ["审核状态", "所在区县", "预约单号"],
            }],
            "goals": [
                {"quote": "查看数量总数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "共计每个区县的数量", "kind": "metric", "metric": {"metric": "count", "group_column": "所在区县"}},
                {"quote": "做成图表", "kind": "chart"},
            ],
        },
    )
    c1 = _canonicalize_api_sources_from_catalog(dom_p1, single_table_ctx)
    c2 = _canonicalize_api_sources_from_catalog(dom_p2, single_table_ctx)
    _compare_requirements(c1, c2)
    assert c1.sources[0].required_headers == ["所在区县"]
    assert c2.sources[0].required_headers == ["所在区县"]
    assert c2.sources[0].frame_id is None
    assert c2.sources[0].table_index is None

    # 2. Pure count (no group/value/date column): skips action column "操作" and converges deterministically
    count_prompt = "查看待审核预约数量总数"
    cnt_a = TaskIntent.parse(
        count_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["预约单号"]}],
            "goals": [{"quote": count_prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )
    cnt_b = TaskIntent.parse(
        count_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["申请人", "所在区县"]}],
            "goals": [{"quote": count_prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )
    cc_a = _canonicalize_api_sources_from_catalog(cnt_a, single_table_ctx)
    cc_b = _canonicalize_api_sources_from_catalog(cnt_b, single_table_ctx)
    _compare_requirements(cc_a, cc_b)
    assert cc_a.sources[0].required_headers == ["预约单号"]

    # 3. Multi-table frame sharing "所在区县": preserves minimal distinguishing header & fails closed on ambiguity/mismatch
    multi_table_ctx = {
        "tab": TAB_ID,
        "apis": [],
        "tables": [
            {"table_index": 1, "headers": ["预约单号", "所在区县", "审核状态"]},
            {"table_index": 2, "headers": ["审批人", "所在区县", "审核时间"]},
        ],
    }
    mt_a = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "context": ["打开云视频预约中的 云视频预约待审核菜单"],
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["预约单号", "所在区县"]}],
            "goals": [
                {"quote": "查看数量总数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "共计每个区县的数量", "kind": "metric", "metric": {"metric": "count", "group_column": "所在区县"}},
                {"quote": "做成图表", "kind": "chart"},
            ],
        },
    )
    mt_b = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "context": ["打开云视频预约中的 云视频预约待审核菜单"],
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["所在区县", "审核状态", "预约单号"]}],
            "goals": [
                {"quote": "查看数量总数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "共计每个区县的数量", "kind": "metric", "metric": {"metric": "count", "group_column": "所在区县"}},
                {"quote": "做成图表", "kind": "chart"},
            ],
        },
    )
    cmt_a = _canonicalize_api_sources_from_catalog(mt_a, multi_table_ctx)
    cmt_b = _canonicalize_api_sources_from_catalog(mt_b, multi_table_ctx)
    _compare_requirements(cmt_a, cmt_b)
    assert cmt_a.sources[0].required_headers == ["预约单号", "所在区县"]

    # Ambiguous (only shared column "所在区县") vs uniquely matched table 1 MUST fail closed
    with pytest.raises(RequirementConflict, match="conflictScope"):
        _compare_requirements(
            _canonicalize_api_sources_from_catalog(dom_p1, multi_table_ctx),
            cmt_a,
        )

    # Different tables (table 1 vs table 2) MUST fail closed
    mt_tbl2 = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "context": ["打开云视频预约中的 云视频预约待审核菜单"],
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["审批人", "所在区县"]}],
            "goals": [
                {"quote": "查看数量总数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "共计每个区县的数量", "kind": "metric", "metric": {"metric": "count", "group_column": "所在区县"}},
                {"quote": "做成图表", "kind": "chart"},
            ],
        },
    )
    with pytest.raises(RequirementConflict, match="conflictScope"):
        _compare_requirements(
            cmt_a,
            _canonicalize_api_sources_from_catalog(mt_tbl2, multi_table_ctx),
        )

    # 4. Two identical-header tables require table_index: MUST NOT drop table_index
    identical_tables_ctx = {
        "tab": TAB_ID,
        "apis": [],
        "tables": [
            {"table_index": 1, "headers": ["预约单号", "所在区县"]},
            {"table_index": 2, "headers": ["预约单号", "所在区县"]},
        ],
    }
    id_t1 = TaskIntent.parse(
        count_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "table_index": 1, "required_headers": ["预约单号"]}],
            "goals": [{"quote": count_prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )
    id_t2 = TaskIntent.parse(
        count_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "table_index": 2, "required_headers": ["预约单号"]}],
            "goals": [{"quote": count_prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )
    cid_t1 = _canonicalize_api_sources_from_catalog(id_t1, identical_tables_ctx)
    cid_t2 = _canonicalize_api_sources_from_catalog(id_t2, identical_tables_ctx)
    assert cid_t1.sources[0].table_index == 1
    assert cid_t2.sources[0].table_index == 2
    with pytest.raises(RequirementConflict, match="conflictScope"):
        _compare_requirements(cid_t1, cid_t2)

    # 5. Detail task: order is normalized, but extra columns are NOT trimmed (still fail closed)
    detail_prompt = "导出当前待审核列表明细"
    det_a = TaskIntent.parse(
        detail_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["所在区县", "预约单号"]}],
            "goals": [{"quote": detail_prompt, "kind": "detail"}],
        },
    )
    det_b_reordered = TaskIntent.parse(
        detail_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["预约单号", "所在区县"]}],
            "goals": [{"quote": detail_prompt, "kind": "detail"}],
        },
    )
    det_c_extra = TaskIntent.parse(
        detail_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["预约单号", "所在区县", "审核状态"]}],
            "goals": [{"quote": detail_prompt, "kind": "detail"}],
        },
    )
    _compare_requirements(
        _canonicalize_api_sources_from_catalog(det_a, single_table_ctx),
        _canonicalize_api_sources_from_catalog(det_b_reordered, single_table_ctx),
    )
    with pytest.raises(RequirementConflict, match="conflictScope"):
        _compare_requirements(
            _canonicalize_api_sources_from_catalog(det_a, single_table_ctx),
            _canonicalize_api_sources_from_catalog(det_c_extra, single_table_ctx),
        )

    # 6. End-to-end bind_data_intent reproduces cloudvideo DOM 1-col vs 3-col and resolves cleanly
    staged = TaskIntent(
        route="staged_data",
        full_scope=True,
        navigation=NavigationTarget(menu_path=["云视频预约", "云视频预约待审核"]),
        deferred_goals=[
            DeferredGoal(quote="查看数量总数", kind="metric", metric_kind="count"),
            DeferredGoal(quote="共计每个区县的数量", kind="metric", metric_kind="count", group_hint="区县"),
            DeferredGoal(quote="做成图表", kind="chart"),
        ],
    )
    replies = iter([
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["所在区县"]}],
            "goals": [
                {"quote": "查看数量总数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "共计每个区县的数量", "kind": "metric", "metric": {"metric": "count", "group_column": "所在区县"}},
                {"quote": "做成图表", "kind": "chart"},
            ],
        },
        {
            "route": "data",
            "full_scope": True,
            "sources": [{
                "kind": "dom",
                "tab_id": TAB_ID,
                "all_pages": True,
                "required_headers": ["预约单号", "所在区县", "审核状态"],
            }],
            "goals": [
                {"quote": "查看数量总数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "共计每个区县的数量", "kind": "metric", "metric": {"metric": "count", "group_column": "所在区县"}},
                {"quote": "做成图表", "kind": "chart"},
            ],
        },
    ])

    async def _invoke(messages, max_tokens=8192, temperature=0):
        return SimpleNamespace(content=json.dumps(next(replies), ensure_ascii=False))

    bound = await bind_data_intent(SimpleNamespace(invoke=_invoke), prompt, staged, single_table_ctx)
    assert bound.route == "data"
    assert bound.sources[0].kind == "dom"
    assert bound.sources[0].required_headers == ["所在区县"]

    # 7. Ratio metric with denominator_column and unit_column MUST preserve all referenced columns
    ratio_prompt = "按区县统计审核通过金额占比"
    ratio_ctx = {
        "tab": TAB_ID,
        "apis": [],
        "tables": [
            {"table_index": 1, "headers": ["预约单号", "所在区县", "通过金额", "申请总金额", "币种", "操作"]},
        ],
    }
    ratio_plan = TaskIntent.parse(
        ratio_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{
                "kind": "dom",
                "tab_id": TAB_ID,
                "all_pages": True,
                "required_headers": ["预约单号", "所在区县", "通过金额", "申请总金额", "币种", "操作"],
            }],
            "goals": [{
                "quote": ratio_prompt,
                "kind": "metric",
                "metric": {
                    "metric": "ratio",
                    "group_column": "所在区县",
                    "value_column": "通过金额",
                    "denominator_column": "申请总金额",
                    "unit_column": "币种",
                },
            }],
        },
    )
    c_ratio = _canonicalize_api_sources_from_catalog(ratio_plan, ratio_ctx)
    assert c_ratio.sources[0].required_headers == ["所在区县", "通过金额", "申请总金额", "币种"]

    # 8. Skipped empty-header table in the same frame MUST NOT cause table 2 to be inferred as table_index=1
    empty_first_ctx = {
        "tab": TAB_ID,
        "apis": [],
        "tables": [
            {"headers": []},
            {"headers": ["预约单号", "所在区县"]},
        ],
    }
    with_idx_1 = TaskIntent.parse(
        count_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "table_index": 1, "required_headers": ["预约单号"]}],
            "goals": [{"quote": count_prompt, "kind": "metric", "metric": {"metric": "count"}}],
        },
    )
    c_empty_first = _canonicalize_api_sources_from_catalog(with_idx_1, empty_first_ctx)
    assert c_empty_first.sources[0].table_index == 1

    # 9. Same DOM table with conflicting metric columns (e.g. "区县" vs "所在区县") enters bind_arbitrate instead of conflictScope
    ambig_col_ctx = {
        "tab": TAB_ID,
        "apis": [],
        "tables": [
            {"table_index": 1, "headers": ["预约单号", "区县", "所在区县", "审核状态"]},
        ],
    }
    arb_replies = iter([
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["区县"]}],
            "goals": [
                {"quote": "查看数量总数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "共计每个区县的数量", "kind": "metric", "metric": {"metric": "count", "group_column": "区县"}},
                {"quote": "做成图表", "kind": "chart"},
            ],
        },
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["所在区县"]}],
            "goals": [
                {"quote": "查看数量总数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "共计每个区县的数量", "kind": "metric", "metric": {"metric": "count", "group_column": "所在区县"}},
                {"quote": "做成图表", "kind": "chart"},
            ],
        },
        # Layer 2 arbitration selects candidate B ("所在区县")
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "dom", "tab_id": TAB_ID, "all_pages": True, "required_headers": ["所在区县"]}],
            "goals": [
                {"quote": "查看数量总数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "共计每个区县的数量", "kind": "metric", "metric": {"metric": "count", "group_column": "所在区县"}},
                {"quote": "做成图表", "kind": "chart"},
            ],
        },
    ])

    async def _invoke_arb(messages, max_tokens=8192, temperature=0):
        return SimpleNamespace(content=json.dumps(next(arb_replies), ensure_ascii=False))

    resolved_dom = await bind_data_intent(SimpleNamespace(invoke=_invoke_arb), prompt, staged, ambig_col_ctx)
    assert resolved_dom.route == "data"
    assert resolved_dom.sources[0].required_headers == ["所在区县"]
    assert any(m.group_column == "所在区县" for m in resolved_dom.metrics)



