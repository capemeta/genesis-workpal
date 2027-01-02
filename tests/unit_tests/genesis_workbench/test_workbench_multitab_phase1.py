# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for Genesis Workbench Phase 1 multi-tab browser pool and multi-source SQL analysis.

Covers design D-20261226-0340-workbench-multitab-pool-and-multisource MT-V-01..MT-V-09.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

import pytest
from openjiuwen.core.foundation.tool import McpToolResult

from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.browser_pool import (
    WorkbenchBrowserPool,
    classify_slot_error,
    parse_max_secondary_tabs,
    parse_secondary_idle_ttl_s,
)
from jiuwenswarm.genesis_workbench.datasets import load_dataset, save_dataset
from jiuwenswarm.genesis_workbench.execution_contract import permitted_tools
from jiuwenswarm.genesis_workbench.navigation.adapter import run_guided_navigation
from jiuwenswarm.genesis_workbench.navigation.ask import NavTokenStore
from jiuwenswarm.genesis_workbench.navigation.memory import NavFingerprint
from jiuwenswarm.genesis_workbench.runtime_bridge import _authorize_open_tabs
from jiuwenswarm.genesis_workbench.sql_query import query_datasets
from jiuwenswarm.genesis_workbench.tab_opening import (
    TabChoiceOption,
    TabChoiceTokenStore,
    safe_tab_url_path,
    sanitize_open_tabs,
)
from jiuwenswarm.genesis_workbench.task_execution import collect_browser_source
from jiuwenswarm.genesis_workbench.task_planning import (
    BrowserRead,
    TabReadPlan,
    TaskIntent,
    summarize_intent_for_progress,
    try_select_tab_source_deterministically,
)
from jiuwenswarm.genesis_workbench.workbench_toolset import (
    WorkbenchTurnEventCollector,
    build_workbench_host_tools,
)

TAB_A = "tab_" + "a" * 32
TAB_B = "tab_" + "b" * 32
TAB_C = "tab_" + "c" * 32
TAB_D = "tab_" + "d" * 32


@dataclass
class _FakeMcpConfig:
    server_name: str
    command: str = "node"
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)


class _FakeBrowserClient:
    def __init__(self, config: _FakeMcpConfig, *, fail_connect: bool = False) -> None:
        self.config = config
        self.fail_connect = fail_connect
        self.connected = False
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.next_response: Any = None
        self.next_exception: BaseException | None = None

    async def connect(self, *, timeout: float = 15.0) -> bool:
        self.connect_calls += 1
        if self.fail_connect:
            return False
        self.connected = True
        return True

    async def disconnect(self, *, timeout: float = 5.0) -> None:
        self.disconnect_calls += 1
        self.connected = False

    async def call_tool(self, tool_name: str, args: dict[str, Any], *, timeout: Any = None) -> McpToolResult:
        self.calls.append((tool_name, dict(args)))
        if self.next_exception is not None:
            exc = self.next_exception
            self.next_exception = None
            raise exc
        if self.next_response is not None:
            resp = self.next_response
            self.next_response = None
            return resp
        return McpToolResult(
            success=True,
            data={"result": json.dumps({"ok": True, "server": self.config.server_name, "tool": tool_name})},
        )


def _make_collector(tmp_path: Path, *, exec_mode: str = "guided_auto") -> WorkbenchTurnEventCollector:
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="app_a",
        app_name="系统A",
        exec_mode=exec_mode,
        browser_snapshot_available=True,
        allowed_origins=["https://a.example.com"],
        context_tab_id=TAB_A,
        read_targets={
            "app_a": ["https://a.example.com"],
            "app_b": ["https://b.example.com"],
            "app_c": ["https://c.example.com"],
            "app_d": ["https://d.example.com"],
        },
        read_target_tabs={
            TAB_A: "app_a",
            TAB_B: "app_b",
            TAB_C: "app_c",
            TAB_D: "app_d",
        },
        runtime_permissions=frozenset({"inspect_page", "navigate", "read_api_data", "fetch_paginated", "export_excel"}),
    )
    collector.evidence.app_names = {
        "app_a": "系统A",
        "app_b": "系统B",
        "app_c": "系统C",
        "app_d": "系统D",
    }
    collector.evidence.turn_id = "wbt_0123456789ab"
    return collector


# ---------------------------------------------------------------------------
# MT-V-01 & MT-V-02 & MT-V-03: WorkbenchBrowserPool LRU, TTL, drift, faults, locks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mt_v_01_lru_reuse_and_eviction(tmp_path: Path) -> None:
    collector = _make_collector(tmp_path)
    primary = _FakeBrowserClient(_FakeMcpConfig("primary"))
    created: dict[str, list[_FakeBrowserClient]] = {}

    def build_config(tab_id: str, app_id: str, origins: list[str]) -> _FakeMcpConfig:
        return _FakeMcpConfig(server_name=f"wb_{tab_id[-4:]}", env={"APP": app_id, "ORIGINS": ",".join(origins)})

    def factory(cfg: _FakeMcpConfig) -> _FakeBrowserClient:
        cli = _FakeBrowserClient(cfg)
        created.setdefault(cfg.server_name, []).append(cli)
        return cli

    pool = WorkbenchBrowserPool(
        primary,
        collector,
        build_config,
        client_factory=factory,
        max_secondary_tabs=2,
        idle_ttl_s=120.0,
    )

    # Access B -> C -> B -> D: B must be reused (not reconnected), and D must evict C (not B).
    for tid in (TAB_B, TAB_C, TAB_B, TAB_D):
        res = await pool.call_tool("browser_snapshot", {"tab_id": tid})
        assert res.success is True
        assert len(pool.active_secondary_tab_ids) <= 2

    assert len(created[f"wb_{TAB_B[-4:]}"]) == 1
    assert created[f"wb_{TAB_B[-4:]}"][0].connect_calls == 1
    assert created[f"wb_{TAB_B[-4:]}"][0].disconnect_calls == 0
    assert created[f"wb_{TAB_C[-4:]}"][0].disconnect_calls == 1
    assert pool.active_secondary_tab_ids == (TAB_B, TAB_D)

    await pool.close_all_secondary()
    assert pool.active_secondary_tab_ids == ()
    assert created[f"wb_{TAB_B[-4:]}"][0].disconnect_calls == 1
    assert created[f"wb_{TAB_D[-4:]}"][0].disconnect_calls == 1


@pytest.mark.asyncio
async def test_mt_v_02_idle_ttl_config_drift_and_fault_eviction(tmp_path: Path) -> None:
    now = [100.0]
    collector = _make_collector(tmp_path)
    primary = _FakeBrowserClient(_FakeMcpConfig("primary"))
    clients: list[_FakeBrowserClient] = []

    def build_config(tab_id: str, app_id: str, origins: list[str]) -> _FakeMcpConfig:
        return _FakeMcpConfig(
            server_name=f"wb_{tab_id[-4:]}",
            env={"APP": app_id, "MODE": collector.exec_mode, "ORIGINS": ",".join(origins)},
        )

    def factory(cfg: _FakeMcpConfig) -> _FakeBrowserClient:
        cli = _FakeBrowserClient(cfg)
        clients.append(cli)
        return cli

    pool = WorkbenchBrowserPool(
        primary,
        collector,
        build_config,
        client_factory=factory,
        max_secondary_tabs=2,
        idle_ttl_s=60.0,
        clock=lambda: now[0],
    )

    # 1) Connect B, advance clock past 60s -> evict_idle disconnects it.
    res = await pool.call_tool("browser_snapshot", {"tab_id": TAB_B})
    assert res.success is True
    assert len(clients) == 1
    now[0] += 61.0
    evicted = await pool.evict_idle()
    assert evicted == 1
    assert clients[0].disconnect_calls == 1
    assert pool.active_secondary_tab_ids == ()

    # 2) Reconnect B, then change exec_mode -> config_digest drift rebuilds slot & disconnects old.
    await pool.call_tool("browser_snapshot", {"tab_id": TAB_B})
    assert len(clients) == 2
    collector.exec_mode = "read_only"
    await pool.call_tool("browser_snapshot", {"tab_id": TAB_B})
    assert len(clients) == 3
    assert clients[1].disconnect_calls == 1
    assert clients[2].disconnect_calls == 0

    # 3) Fault injection: BrokenPipeError -> TAB_CLOSED, TARGET_ORIGIN_CHANGED, IDENTITY_CHANGED.
    clients[2].next_exception = BrokenPipeError("pipe closed")
    r_closed = await pool.call_tool("browser_snapshot", {"tab_id": TAB_B})
    assert r_closed.success is False
    assert "TAB_CLOSED" in str(r_closed.error)
    assert clients[2].disconnect_calls == 1
    assert TAB_B not in pool.active_secondary_tab_ids

    await pool.call_tool("browser_snapshot", {"tab_id": TAB_C})
    clients[-1].next_response = McpToolResult(
        success=False,
        data={"result": json.dumps({"ok": False, "error": "WORKBENCH_PAGE_OUTSIDE_SCOPE"})},
        error="WORKBENCH_PAGE_OUTSIDE_SCOPE",
    )
    r_origin = await pool.call_tool("browser_snapshot", {"tab_id": TAB_C})
    assert r_origin.success is False
    assert "TARGET_ORIGIN_CHANGED" in str(r_origin.error)
    assert TAB_C not in pool.active_secondary_tab_ids

    await pool.call_tool("browser_snapshot", {"tab_id": TAB_C})
    clients[-1].next_response = McpToolResult(
        success=False,
        data={"result": json.dumps({"ok": False, "error": "WORKBENCH_IDENTITY_CHANGED"})},
        error="WORKBENCH_IDENTITY_CHANGED",
    )
    r_ident = await pool.call_tool("browser_snapshot", {"tab_id": TAB_C})
    assert r_ident.success is False
    assert "IDENTITY_CHANGED" in str(r_ident.error)
    assert TAB_C not in pool.active_secondary_tab_ids

    assert parse_max_secondary_tabs("99") == 4
    assert parse_max_secondary_tabs("0") == 1
    assert parse_secondary_idle_ttl_s("10") == 30.0
    assert parse_secondary_idle_ttl_s("9999") == 600.0
    assert classify_slot_error(exc=EOFError()) == "TAB_CLOSED"


@pytest.mark.asyncio
async def test_mt_v_03_lock_stratification_and_lazy_secondary_read(tmp_path: Path) -> None:
    collector = _make_collector(tmp_path)
    primary = _FakeBrowserClient(_FakeMcpConfig("primary"))

    pool = WorkbenchBrowserPool(
        primary,
        collector,
        lambda tid, aid, origins: _FakeMcpConfig(f"wb_{tid[-4:]}"),
        client_factory=lambda cfg: _FakeBrowserClient(cfg),
    )

    # Must fail loudly if caller forgot to hold browser_read_lock.
    with pytest.raises(RuntimeError):
        await pool.read_tab_unlocked(TAB_B, "workbench_page_profile", {})

    # Holding browser_read_lock lazily connects TAB_B with zero deadlock.
    async with collector.browser_read_lock:
        ok, raw = await pool.read_tab_unlocked(TAB_B, "workbench_page_profile", {})
    assert ok is True
    assert json.loads(raw)["ok"] is True
    assert TAB_B in pool.active_secondary_tab_ids

    # Unauthorized tab is rejected and evicted.
    del collector.read_target_tabs[TAB_B]
    async with collector.browser_read_lock:
        ok_unauth, raw_unauth = await pool.read_tab_unlocked(TAB_B, "workbench_page_profile", {})
    assert ok_unauth is False
    assert json.loads(raw_unauth)["error"] == "TARGET_NOT_AUTHORIZED"
    assert TAB_B not in pool.active_secondary_tab_ids


# ---------------------------------------------------------------------------
# MT-V-04: TabChoiceTokenStore, session_pins & zero-trust open_tabs auth
# ---------------------------------------------------------------------------


def test_mt_v_04_tab_choice_tokens_session_pins_and_open_tabs_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    store = TabChoiceTokenStore()
    cands = [
        TabChoiceOption(
            id="",
            tab_id=TAB_B,
            app_id="app_erp",
            app_name="订单系统",
            title="华东订单",
            url_path="https://erp.example.com/orders/east?token=secret123#frag",
        ),
        TabChoiceOption(
            id="",
            tab_id=TAB_C,
            app_id="app_erp",
            app_name="订单系统",
            title="华南订单",
            url_path="https://erp.example.com/orders/south?sid=xyz",
        ),
    ]
    recovery = store.issue(
        session_id="wb_sess_1",
        turn_id="wbt_0123456789ab",
        app_id="app_erp",
        app_name="订单系统",
        original_prompt="汇总订单和发货数据",
        candidates=cands,
    )
    assert recovery is not None
    assert recovery["action"] == "choose_tab"
    assert recovery["tab_token"].startswith("wbtab_")
    assert len(recovery["tab_options"]) == 2
    # Wire payload never leaks tab_id or query strings.
    for opt in recovery["tab_options"]:
        assert "tab_id" not in opt
        assert "secret" not in opt["url_path"]
        assert "sid=" not in opt["url_path"]
        assert opt["url_path"].startswith("/orders/")

    # Wrong session cannot consume.
    assert store.consume(token=recovery["tab_token"], option_id="topt_1", session_id="wb_other") is None

    # Correct session consumes atomically and pins app_erp -> TAB_B.
    resolved = store.consume(token=recovery["tab_token"], option_id="topt_1", session_id="wb_sess_1")
    assert resolved is not None
    assert resolved.tab_id == TAB_B
    assert resolved.app_id == "app_erp"

    # Replay fails immediately.
    assert store.consume(token=recovery["tab_token"], option_id="topt_1", session_id="wb_sess_1") is None

    # Pin stays valid while TAB_B is open, and auto-invalidates when TAB_B closes.
    assert store.lookup_pinned_tab("app_erp", {TAB_A, TAB_B, TAB_C}) == TAB_B
    assert store.lookup_pinned_tab("app_erp", {TAB_A, TAB_C}) is None
    assert store.lookup_pinned_tab("app_erp", {TAB_A, TAB_B, TAB_C}) is None

    # sanitize_open_tabs drops malformed ids & caps cleanly.
    sanitized = sanitize_open_tabs([
        {"tab_id": "bad", "app_id": "app_a", "title": "bad"},
        {"tab_id": TAB_B, "app_id": "app_b", "title": "B页", "url": "https://b.example.com/list?a=1"},
        {"tab_id": TAB_B, "app_id": "app_b", "title": "dup"},
    ])
    assert len(sanitized) == 1
    assert safe_tab_url_path("https://b.example.com/list?token=abc") == "/list"

    # Zero-trust _authorize_open_tabs drops unauthorized apps and spoofed origins.
    import jiuwenswarm.genesis_workbench.runtime_bridge as rb

    monkeypatch.setattr(
        rb,
        "_resolve_read_targets",
        lambda primary_app, refs, agent, require_current_catalog=False: {
            "app_a": ["https://a.example.com"],
            "app_b": ["https://b.example.com"],
        },
    )
    fake_agent = WorkbenchAgentOption(
        agent_id="default-general",
        name="通用",
        description="",
        kind="default",
        default_exec_mode="read_only",
        system_prompt="",
    )
    auth_tabs, _ = _authorize_open_tabs(
        "app_a",
        [
            {"tab_id": TAB_B, "app_id": "app_b", "title": "合法B", "url": "https://b.example.com/orders"},
            {"tab_id": TAB_C, "app_id": "app_b", "title": "越域B", "url": "https://evil.example.com/orders"},
            {"tab_id": TAB_D, "app_id": "app_unauth", "title": "未授权D", "url": "https://d.example.com/x"},
            {"tab_id": "tab_" + "9" * 32, "app_id": "app_b", "title": "空URL次标签"},
        ],
        fake_agent,
        context_tab_id=TAB_A,
    )
    assert [t["tab_id"] for t in auth_tabs] == [TAB_B]


# ---------------------------------------------------------------------------
# MT-V-05 & MT-V-06: NavTokenStore (origin, tab_id) isolation & secondary nav
# ---------------------------------------------------------------------------


def test_mt_v_05_nav_token_store_origin_tab_isolation() -> None:
    store = NavTokenStore()
    rec_b = store.issue(
        session_id="wb_s1",
        turn_id="wbt_0123456789ab",
        action="confirm_menu",
        requested_menu_path=["审批列表"],
        original_prompt="查审批",
        raw_options=[{"label": "待审批列表", "path": ["审批"]}],
        raw_alternatives=[{"label": "已审批列表", "path": ["审批"]}],
        target_tab_id=TAB_B,
        origin="https://b.example.com/home",
    )
    assert rec_b is not None
    assert rec_b["target_tab_id"] == TAB_B

    # User rejects "待审批列表" and chooses "已审批列表" on (origin_B, TAB_B).
    choice = store.consume(token=rec_b["nav_token"], option_id="opt_2", session_id="wb_s1")
    assert choice is not None
    assert choice.target_tab_id == TAB_B
    assert choice.origin == "https://b.example.com"
    store.confirm_alias(["审批列表"], ["审批", "已审批列表"], origin="https://b.example.com", tab_id=TAB_B)

    # Alias and rejection are strictly scoped to (origin_B, TAB_B).
    assert store.lookup_confirmed_alias(["审批列表"], origin="https://b.example.com", tab_id=TAB_B) == ["审批", "已审批列表"]
    assert store.lookup_confirmed_alias(["审批列表"], origin="https://a.example.com", tab_id=TAB_A) is None
    assert store.lookup_confirmed_alias(["审批列表"], origin="https://b.example.com", tab_id=TAB_C) is None
    assert "待审批列表" in store.rejected_labels_for("审批列表", origin="https://b.example.com", tab_id=TAB_B)
    assert store.rejected_labels_for("审批列表", origin="https://a.example.com", tab_id=TAB_A) == frozenset()


@pytest.mark.asyncio
async def test_mt_v_06_secondary_tab_navigation_auth_and_events(tmp_path: Path) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    collector = _make_collector(tmp_path)
    collector.emit = lambda ev, payload: events.append((ev, payload))

    async def fake_read_secondary(tab_id: str, tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
        if tool_name == "workbench_list_apis":
            return True, json.dumps({"ok": True, "apis": [{"seq": 3}]})
        if tool_name == "workbench_nav_scan":
            return True, json.dumps({
                "ok": True,
                "generation": 1,
                "url": "https://b.example.com/home",
                "stats": {"nav_binding_version": 1, "clusters": 1, "candidates": 1, "visible": 1, "collapsed": 0, "frames": 1},
                "candidates": [{
                    "id": "c1",
                    "label": "发货明细",
                    "path": ["物流管理"],
                    "href_path": "/shipping/list",
                    "kind": "link",
                    "frame": "main",
                    "region": "sidebar",
                    "visible": True,
                    "unsafe": False,
                }],
            })
        if tool_name == "workbench_nav_act":
            return True, json.dumps({"action_id": "fixture-action", "ok": True, "via": "click", "url": "https://b.example.com/shipping/list", "effect": {"url_changed": True}})
        if tool_name == "workbench_nav_verify":
            return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
        return False, json.dumps({"error": "UNKNOWN"})

    collector.read_secondary_browser = fake_read_secondary

    # Unattended secondary tab recipe navigation succeeds and stamps tab_id on events.
    fp = NavFingerprint(label="发货明细", path=("物流管理",), href_path="/shipping/list", kind="link", frame="main")
    result = await run_guided_navigation(
        collector,
        ["物流管理", "发货明细"],
        mode="unattended",
        tab_id=TAB_B,
        origin="https://b.example.com",
        expected_fingerprint=fp,
    )
    assert result.ok is True
    tool_starts = [p for ev, p in events if ev == "tool.start"]
    assert tool_starts and all(p.get("tab_id") == TAB_B for p in tool_starts)

    # Revoking TAB_B authorization causes immediate TARGET_NOT_AUTHORIZED rejection.
    del collector.read_target_tabs[TAB_B]
    revoked = await run_guided_navigation(
        collector,
        ["物流管理", "发货明细"],
        mode="unattended",
        tab_id=TAB_B,
        origin="https://b.example.com",
    )
    assert revoked.ok is False
    assert revoked.meta.get("error") == "TARGET_NOT_AUTHORIZED"


# ---------------------------------------------------------------------------
# MT-V-07: multi_source TaskIntent parsing, gaps & permitted_tools
# ---------------------------------------------------------------------------


def test_mt_v_07_multi_source_planning_validation_and_permitted_tools() -> None:
    prompt = "分别从订单系统、发货系统和结算系统采集数据，按订单号关联汇总金额并生成图表"
    valid_raw = {
        "route": "multi_source",
        "goals": [
            {"quote": "按订单号关联汇总金额", "kind": "multi_source"},
            {"quote": "生成图表", "kind": "chart"},
        ],
        "tab_plans": [
            {"alias": "orders", "app_hint": "订单系统", "menu_path": ["订单列表"], "goal_hint": "采集订单与金额"},
            {"alias": "shipping", "app_hint": "发货系统", "menu_path": ["发货列表"], "goal_hint": "采集发货记录"},
            {"alias": "settlement", "app_hint": "结算系统", "goal_hint": "采集结算状态"},
        ],
        "full_scope": True,
    }
    intent = TaskIntent.parse(prompt, valid_raw)
    assert intent.route == "multi_source"
    assert len(intent.tab_plans) == 3
    assert "跨 3 个系统联合分析" in summarize_intent_for_progress(intent)

    # 1 tab_plan invalid
    with pytest.raises(ValueError):
        TaskIntent.parse(prompt, {**valid_raw, "tab_plans": valid_raw["tab_plans"][:1]})

    # 5 tab_plans invalid
    with pytest.raises(ValueError):
        TaskIntent.parse(
            prompt,
            {
                **valid_raw,
                "tab_plans": [
                    *valid_raw["tab_plans"],
                    {"alias": "t4", "app_hint": "系统4", "goal_hint": "4"},
                    {"alias": "t5", "app_hint": "系统5", "goal_hint": "5"},
                ],
            },
        )

    # Case-insensitive duplicate alias invalid
    with pytest.raises(ValueError):
        TaskIntent.parse(
            prompt,
            {
                **valid_raw,
                "tab_plans": [
                    {"alias": "Orders", "app_hint": "订单系统", "goal_hint": "a"},
                    {"alias": "orders", "app_hint": "发货系统", "goal_hint": "b"},
                ],
            },
        )

    # sqlite_ alias forbidden
    with pytest.raises(ValueError):
        TaskIntent.parse(
            prompt,
            {
                **valid_raw,
                "tab_plans": [
                    {"alias": "sqlite_orders", "app_hint": "订单系统", "goal_hint": "a"},
                    {"alias": "shipping", "app_hint": "发货系统", "goal_hint": "b"},
                ],
            },
        )

    # Non-multi_source route with tab_plans forbidden
    with pytest.raises(ValueError):
        TaskIntent.parse(
            "解释一下什么是多源分析",
            {
                "route": "answer",
                "answer": "多源分析指跨系统合并计算。",
                "goals": [{"quote": "解释一下什么是多源分析", "kind": "answer"}],
                "tab_plans": valid_raw["tab_plans"][:2],
            },
        )

    # Tool gating: ONLY compute & deliver (+ optional excel/knowledge), NEVER browser read/write/capture.
    perms = frozenset({
        "inspect_page", "navigate", "click", "fill", "read_api_data", "fetch_paginated", "export_excel", "switch_tab",
    })
    allowed = permitted_tools(perms, guided=True, knowledge=True, route="multi_source", callable_flows=True)
    assert "workbench_query_datasets" in allowed
    assert "workbench_render_chart" in allowed
    assert "workbench_generate_word_report" in allowed
    assert "workbench_export_excel" in allowed
    assert "workbench_deliver_file" in allowed
    assert "search_workbench_knowledge" in allowed
    for forbidden in (
        "browser_snapshot",
        "browser_click",
        "browser_navigate",
        "workbench_open_tab",
        "workbench_capture_api_dataset",
        "workbench_capture_visible_table",
        "run_workbench_automation_skill",
        "workbench_invoke_saved_flow",
    ):
        assert forbidden not in allowed


# ---------------------------------------------------------------------------
# MT-V-08 & MT-V-09: 3-system mixed API + JSP DOM SQL join, sql_summaries & failure guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mt_v_08_and_09_three_system_mixed_sql_join_and_guards(tmp_path: Path) -> None:
    collector = _make_collector(tmp_path)
    prompt = "从订单系统、发货系统和结算系统采集全量数据并按订单号汇总金额"
    intent = TaskIntent.parse(
        prompt,
        {
            "route": "multi_source",
            "goals": [{"quote": "按订单号汇总金额", "kind": "multi_source"}],
            "tab_plans": [
                {"alias": "orders", "app_hint": "订单系统", "menu_path": ["订单管理"], "goal_hint": "订单金额", "full_scope": True},
                {"alias": "shipping", "app_hint": "发货系统", "menu_path": ["发货列表"], "goal_hint": "承运商", "full_scope": True},
                {"alias": "settlement", "app_hint": "结算系统", "goal_hint": "结算状态", "full_scope": True},
            ],
            "full_scope": True,
        },
    )
    collector.evidence.intent = intent
    collector.requested_full_scope = True

    # Source A (API), Source B (API), Source C (classic JSP visible_table with partial coverage)
    meta_a, _, _ = save_dataset(
        tmp_path,
        json.dumps([
            {"order_no": "ORD-001", "dept": "华东", "amount": 100},
            {"order_no": "ORD-002", "dept": "华南", "amount": 250},
        ]),
        name="订单系统（orders）",
        source_app_id="app_a",
        source_url="https://a.example.com/api/orders",
        pages_fetched=1,
        source_kind="api_capture",
        source_tab_id=TAB_A,
        source_app_name="订单系统",
        source_menu_path=["订单管理", "订单列表"],
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 2, "expected_rows": 2, "traversal": "exhausted"},
    )
    meta_b, _, _ = save_dataset(
        tmp_path,
        json.dumps([
            {"order_no": "ORD-001", "carrier": "顺丰"},
            {"order_no": "ORD-002", "carrier": "京东"},
        ]),
        name="发货系统（shipping）",
        source_app_id="app_b",
        source_url="https://b.example.com/api/shipping",
        pages_fetched=1,
        source_kind="api_capture",
        source_tab_id=TAB_B,
        source_app_name="发货系统",
        source_menu_path=["发货列表"],
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 2, "expected_rows": 2, "traversal": "exhausted"},
    )
    meta_c, _, _ = save_dataset(
        tmp_path,
        json.dumps([
            {"order_no": "ORD-001", "settled": "已结算"},
            {"order_no": "ORD-002", "settled": "待结算"},
        ]),
        name="结算系统（settlement）",
        source_app_id="app_c",
        source_url="https://c.example.com/jsp/settlement.jsp",
        pages_fetched=1,
        source_kind="visible_table",
        source_tab_id=TAB_C,
        source_app_name="结算系统",
        coverage={"status": "partial", "channel": "visible_table", "captured_rows": 2, "expected_rows": 20, "reason": "VISIBLE_VIEW_ONLY"},
    )

    # Verify new optional metadata survives disk round-trip & seal check.
    loaded_a, _ = load_dataset(tmp_path, meta_a["dataset_id"])
    assert loaded_a["source_app_name"] == "订单系统"
    assert loaded_a["source_menu_path"] == ["订单管理", "订单列表"]

    # Legacy dataset without source_app_name / source_menu_path still loads cleanly.
    meta_legacy, _, _ = save_dataset(
        tmp_path,
        json.dumps([{"k": 1}]),
        name="legacy",
        source_app_id="app_a",
        source_url="https://a.example.com/legacy",
        pages_fetched=1,
        source_kind="api_capture",
        source_tab_id=TAB_A,
    )
    loaded_legacy, _ = load_dataset(tmp_path, meta_legacy["dataset_id"])
    assert "source_app_name" not in loaded_legacy
    assert "source_menu_path" not in loaded_legacy

    for plan, meta in zip(intent.tab_plans, (meta_a, meta_b, meta_c)):
        slot = collector.collections.plan(meta["source_tab_id"], meta["source_app_id"], plan.alias)
        collector.evidence.planned_inputs.append(slot)
        collector.emit_collection(meta, required_full=True, attempt=collector.collections.begin(slot))

    # Before running SQL, TaskIntent.gaps must flag missing "metric" so empty runs cannot pass.
    assert "metric" in intent.gaps(collector.evidence)
    assert collector.can_deliver_multi_source_observed is False

    # Execute real 3-table SQLite JOIN via query_datasets.
    sql_res = query_datasets(
        tmp_path,
        {
            "orders": meta_a["dataset_id"],
            "shipping": meta_b["dataset_id"],
            "settlement": meta_c["dataset_id"],
        },
        (
            "SELECT o.dept, s.carrier, t.settled, SUM(o.amount) AS total_amount "
            "FROM orders o "
            "JOIN shipping s ON o.order_no = s.order_no "
            "JOIN settlement t ON o.order_no = t.order_no "
            "GROUP BY o.dept, s.carrier, t.settled "
            "ORDER BY total_amount DESC"
        ),
        "跨系统订单结算汇总",
        save_as_dataset=True,
    )
    collector.note_calculation(sql_res, terminal=False)

    # Mixed API + JSP DOM partial coverage allows observed multi-source delivery with warning!
    assert collector.can_deliver_multi_source_observed is True
    assert collector.can_deliver_any_observed_review is True

    verdict = collector.evidence.evaluate(tmp_path, prompt, has_answer=True)
    assert verdict["status"] == "observed"
    assert verdict["candidate"] is None
    assert verdict["missing"] == []
    assert "sql_summaries" in verdict
    assert len(verdict["sql_summaries"]) == 1
    summary = verdict["sql_summaries"][0]
    assert summary["total_records"] == 2
    assert summary["preview_rows"][0]["dept"] == "华南"
    assert summary["preview_rows"][0]["total_amount"] == 250
    notes_by_app = {n["app_name"]: n for n in summary["source_notes"]}
    assert notes_by_app["订单系统"]["menu_path"] == ["订单管理", "订单列表"]
    assert notes_by_app["结算系统"]["coverage_status"] == "partial"
    assert all(n["captured_at"] for n in summary["source_notes"])

    # MT-V-09: hard collection failure must strictly block can_deliver_multi_source_observed.
    collector.fail_collection("COLLECTION_TIMEOUT", required_full=True)
    assert collector.can_deliver_multi_source_observed is False


def test_deterministic_zero_llm_tab_source_selector() -> None:
    plan = TabReadPlan(alias="orders", app_hint="订单系统", goal_hint="采集订单", full_scope=True)

    # Single aligned business list API -> 0-LLM deterministic pick (meta API ignored)
    apis = [
        {"tab_id": TAB_B, "reqId": "r_meta", "urlPath": "/api/getRouters", "itemsPath": "data", "itemCount": 5},
        {
            "tab_id": TAB_B,
            "reqId": "r_orders",
            "urlPath": "/api/orders/list",
            "itemsPath": "rows",
            "itemCount": 20,
            "tableAlignment": {"matchedColumns": 4},
        },
    ]
    picked = try_select_tab_source_deterministically(plan, TAB_B, apis, [], allow_all_pages=True)
    assert isinstance(picked, BrowserRead)
    assert picked.kind == "api"
    assert picked.req_id == "r_orders"
    assert picked.all_pages is True

    # Classic JSP page (no business list APIs, 1 clean HTML table) -> 0-LLM DOM pick
    jsp_tables = [{"tableIndex": 1, "headers": ["订单号", "部门", "金额"]}]
    picked_dom = try_select_tab_source_deterministically(plan, TAB_B, apis[:1], jsp_tables, allow_all_pages=True)
    assert isinstance(picked_dom, BrowserRead)
    assert picked_dom.kind == "dom"
    assert picked_dom.required_headers == ["订单号", "部门", "金额"]

    # Ambiguous two equal-score APIs -> returns None so caller falls back to single-call select_tab_source
    ambiguous_apis = [
        {"tab_id": TAB_B, "reqId": "r1", "urlPath": "/api/a/list", "itemsPath": "rows", "itemCount": 10},
        {"tab_id": TAB_B, "reqId": "r2", "urlPath": "/api/b/list", "itemsPath": "rows", "itemCount": 10},
    ]
    assert try_select_tab_source_deterministically(plan, TAB_B, ambiguous_apis, []) is None


@pytest.mark.asyncio
async def test_collect_browser_source_primitive_captures_api_with_metadata(tmp_path: Path) -> None:
    collector = _make_collector(tmp_path)

    async def fake_read_secondary(tab_id: str, tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
        assert tab_id == TAB_B
        assert tool_name == "workbench_capture_api"
        return True, json.dumps({
            "ok": True,
            "source_url": "https://b.example.com/api/shipping",
            "pages_fetched": 1,
            "records": [{"order_no": "ORD-1", "carrier": "顺丰"}],
            "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1, "expected_rows": 1, "traversal": "exhausted"},
        })

    collector.read_secondary_browser = fake_read_secondary
    src = BrowserRead(kind="api", tab_id=TAB_B, req_id="req_b1", all_pages=False, items_path="rows")
    res = await collect_browser_source(
        src,
        collector,
        [{"tab_id": TAB_B, "reqId": "req_b1", "totalCount": 1, "itemCount": 1}],
        dataset_name="发货系统（shipping）",
        source_app_name="发货系统",
        source_menu_path=["物流", "发货列表"],
    )
    loaded, rows = load_dataset(tmp_path, res["dataset_id"])
    assert len(rows) == 1
    assert loaded["source_tab_id"] == TAB_B
    assert loaded["source_app_id"] == "app_b"
    assert loaded["source_app_name"] == "发货系统"
    assert loaded["source_menu_path"] == ["物流", "发货列表"]


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    event_name = ""
    for line in text.splitlines():
        if line.startswith("event:"):
            event_name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            raw = line[len("data:"):].strip()
            try:
                frames.append((event_name, json.loads(raw)))
            except ValueError:
                pass
    return frames


@pytest.mark.asyncio
async def test_mt_v_04_08_09_sse_choose_tab_and_three_system_multi_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real FastAPI SSE end-to-end test:
    1. Turn 1: `open_tabs` has 2 tabs for `app_b` -> server emits `turn.incomplete(action='choose_tab')`
       with one-time `tab_token` and sanitized `url_path` (no raw query string or `tab_id`).
    2. Turn 2: `tab_choice` resolves `app_b`, host navigates secondary tab B, collects A (API),
       B (API), C (JSP DOM), runs `workbench_query_datasets` in `_COMPUTE_AND_DELIVER` sandbox,
       and emits `turn.done` with `verification.status == 'observed'`, `sql_summaries` (including
       C's partial coverage note), and suppresses unverified model `text.final`.
    3. Turn 3: Tab C fails -> emits `turn.incomplete` clearly naming system C without running SQL.
    """
    from fastapi import FastAPI
    import httpx
    from jiuwenswarm.genesis_workbench import history_store, runtime_bridge
    from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption

    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "owner-ms-1")
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(
        runtime_bridge,
        "_resolve_read_targets",
        lambda primary, refs, agent, require_current_catalog=False: {
            "app_a": ["https://a.example.com"],
            "app_b": ["https://b.example.com"],
            "app_c": ["https://c.example.com"],
        },
    )
    monkeypatch.setattr(
        runtime_bridge,
        "_list_catalog_apps",
        lambda *_: (
            [],
            {"app_a": ["https://a.example.com"], "app_b": ["https://b.example.com"], "app_c": ["https://c.example.com"]},
            {"app_a": "订单系统", "app_b": "发货系统", "app_c": "结算系统"},
        ),
    )
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(
        runtime_bridge,
        "resolve_workbench_agent",
        lambda _: WorkbenchAgentOption(agent_id="default-general", name="通用 AI 助手", kind="default"),
    )

    tab_b2 = "tab_" + "e" * 32
    fail_tab_c = {"enabled": False}
    sql_stage_invocations = {"count": 0}
    nav_tabs_called: list[str] = []

    ms_plan = {
        "route": "multi_source",
        "full_scope": True,
        "goals": [{"quote": "按订单号联合统计金额", "kind": "multi_source"}],
        "tab_plans": [
            {"alias": "orders", "app_hint": "订单系统", "goal_hint": "订单与金额", "full_scope": True},
            {"alias": "shipping", "app_hint": "发货系统", "menu_path": ["发货列表"], "goal_hint": "发货承运商", "full_scope": True},
            {"alias": "settlement", "app_hint": "结算系统", "goal_hint": "结算状态", "full_scope": True},
        ],
    }

    async def fake_interpret(model, prompt, context, **kwargs):
        return TaskIntent.parse(prompt, ms_plan)

    monkeypatch.setattr(runtime_bridge, "interpret", fake_interpret)

    bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", bridge)

    class _FakeDeepAgent:
        def __init__(self, collector: WorkbenchTurnEventCollector) -> None:
            self.collector = collector

        async def stream(self, inputs: dict[str, Any]):
            sql_stage_invocations["count"] += 1
            tools = {t.card.name: t for t in build_workbench_host_tools(self.collector)}
            # Verify permitted_tools blocks browser tools during multi_source compute!
            allowed = permitted_tools(
                self.collector.runtime_permissions,
                guided=True,
                knowledge=False,
                route="multi_source",
                callable_flows=False,
            )
            assert "workbench_query_datasets" in allowed
            assert "workbench_capture_api_dataset" not in allowed
            assert "browser_click" not in allowed

            src_ids = list(self.collector.evidence.sources.keys())
            assert len(src_ids) == 3
            raw_sql = await tools["workbench_query_datasets"].invoke({
                "datasets": {"orders": src_ids[0], "shipping": src_ids[1], "settlement": src_ids[2]},
                "sql": (
                    "SELECT o.dept, s.carrier, t.settled, SUM(o.amount) AS total_amount "
                    "FROM orders o JOIN shipping s ON o.order_no = s.order_no "
                    "JOIN settlement t ON o.order_no = t.order_no "
                    "GROUP BY o.dept, s.carrier, t.settled ORDER BY total_amount DESC"
                ),
                "name": "三系统联合汇总",
                "save_as_dataset": True,
            })
            parsed_sql = json.loads(raw_sql)
            assert parsed_sql["ok"] is True
            yield {"type": "answer", "payload": {"content": "Model text that must NOT override host sql_summaries"}}

    async def fake_build_deep_agent(self_bridge, *, entry, agent, allowed_origins, collector):
        collector.browser_snapshot_available = True
        entry.planner_model = object()

        async def read_primary(tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
            if tool_name == "workbench_page_profile":
                return True, json.dumps({"ok": True, "url": "https://a.example.com/orders", "tables": []})
            if tool_name == "workbench_list_apis":
                return True, json.dumps({
                    "ok": True,
                    "apis": [{
                        "reqId": "req_a1",
                        "method": "GET",
                        "urlPath": "/api/orders/list",
                        "itemsPath": "rows",
                        "totalCount": 2,
                        "itemCount": 2,
                        "sampleKeys": ["order_no", "dept", "amount"],
                    }],
                })
            if tool_name == "workbench_capture_api":
                return True, json.dumps({
                    "ok": True,
                    "source_url": "https://a.example.com/api/orders/list",
                    "pages_fetched": 1,
                    "records": [
                        {"order_no": "O1", "dept": "华东", "amount": 120},
                        {"order_no": "O2", "dept": "华南", "amount": 380},
                    ],
                    "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 2, "expected_rows": 2, "traversal": "exhausted"},
                })
            return False, json.dumps({"error": "UNEXPECTED_PRIMARY_TOOL"})

        async def read_secondary(tab_id: str, tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
            if tab_id == TAB_B:
                if tool_name == "workbench_nav_scan":
                    nav_tabs_called.append(tab_id)
                    return True, json.dumps({
                        "ok": True,
                        "generation": 1,
                        "url": "https://b.example.com/home",
                        "stats": {"nav_binding_version": 1, "clusters": 1, "candidates": 1, "visible": 1, "collapsed": 0, "frames": 1},
                        "candidates": [{
                            "id": "b1",
                            "label": "发货列表",
                            "path": [],
                            "href_path": "/shipping/list",
                            "kind": "link",
                            "frame": "main",
                            "region": "sidebar",
                            "visible": True,
                            "unsafe": False,
                        }],
                    })
                if tool_name == "workbench_nav_act":
                    return True, json.dumps({"action_id": "fixture-action", "ok": True, "via": "click", "url": "https://b.example.com/shipping/list", "effect": {"url_changed": True}})
                if tool_name == "workbench_nav_verify":
                    return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
                if tool_name == "workbench_page_profile":
                    return True, json.dumps({"ok": True, "url": "https://b.example.com/shipping/list", "tables": []})
                if tool_name == "workbench_list_apis":
                    return True, json.dumps({
                        "ok": True,
                        "seq": 5,
                        "apis": [{
                            "reqId": "req_b1",
                            "method": "GET",
                            "urlPath": "/api/shipping/list",
                            "itemsPath": "rows",
                            "totalCount": 2,
                            "itemCount": 2,
                            "sampleKeys": ["order_no", "carrier"],
                        }],
                    })
                if tool_name == "workbench_capture_api":
                    return True, json.dumps({
                        "ok": True,
                        "source_url": "https://b.example.com/api/shipping/list",
                        "pages_fetched": 1,
                        "records": [
                            {"order_no": "O1", "carrier": "顺丰"},
                            {"order_no": "O2", "carrier": "京东"},
                        ],
                        "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 2, "expected_rows": 2, "traversal": "exhausted"},
                    })
            if tab_id == TAB_C:
                if fail_tab_c["enabled"]:
                    return False, json.dumps({"ok": False, "error": "TAB_CLOSED"})
                if tool_name == "workbench_page_profile":
                    return True, json.dumps({
                        "ok": True,
                        "url": "https://c.example.com/jsp/settlement.jsp",
                        "tables": [{"tableIndex": 1, "headers": ["order_no", "settled"]}],
                    })
                if tool_name == "workbench_list_apis":
                    return True, json.dumps({"ok": True, "apis": []})
                if tool_name == "workbench_collect_paginated_table":
                    return True, json.dumps({
                        "ok": True,
                        "source_url": "https://c.example.com/jsp/settlement.jsp",
                        "headers": ["order_no", "settled"],
                        "pages_fetched": 1,
                        "records": [
                            {"order_no": "O1", "settled": "已结算"},
                            {"order_no": "O2", "settled": "待结算"},
                        ],
                        "coverage": {
                            "status": "partial",
                            "channel": "ui_pagination",
                            "captured_pages": 1,
                            "captured_rows": 2,
                            "expected_rows": 20,
                            "reason": "VISIBLE_VIEW_ONLY",
                        },
                    })
                if tool_name == "workbench_read_visible_table":
                    return True, json.dumps({
                        "ok": True,
                        "source_url": "https://c.example.com/jsp/settlement.jsp",
                        "headers": ["order_no", "settled"],
                        "records": [
                            {"order_no": "O1", "settled": "已结算"},
                            {"order_no": "O2", "settled": "待结算"},
                        ],
                        "page_evidence": {"page": 1, "total_pages": 3, "total_rows": 20, "scope": "a" * 64},
                        "page_fingerprint": "b" * 64,
                    })
            return False, json.dumps({"error": "TAB_NOT_FOUND"})

        collector.read_registered_browser = read_primary
        collector.read_secondary_browser = read_secondary
        return _FakeDeepAgent(collector)

    monkeypatch.setattr(runtime_bridge.WorkbenchRuntimeBridge, "_build_deep_agent", fake_build_deep_agent)

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    transport = httpx.ASGITransport(app=app)
    prompt = "从订单系统、发货系统和结算系统采集全量数据，按订单号联合统计金额"
    open_tabs_payload = [
        {"tab_id": TAB_A, "app_id": "app_a", "title": "订单列表", "url": "https://a.example.com/orders"},
        {"tab_id": TAB_B, "app_id": "app_b", "title": "发货华东", "url": "https://b.example.com/east?token=secret"},
        {"tab_id": tab_b2, "app_id": "app_b", "title": "发货华南", "url": "https://b.example.com/south?token=secret2"},
        {"tab_id": TAB_C, "app_id": "app_c", "title": "结算台账", "url": "https://c.example.com/jsp/settlement.jsp"},
    ]

    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        sess_resp = await client.post(
            "/api/v1/genesis/workbench/sessions",
            json={
                "wb_session_id": "wb_ms_e2e_1",
                "request_id": "wb_ms_e2e_1",
                "app_id": "app_a",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
            },
        )
        assert sess_resp.status_code == 200
        inst_id = sess_resp.json()["session_instance_id"]

        # Turn 1: app_b has 2 open tabs -> AMBIGUOUS_TAB choose_tab card
        t1 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_ms_e2e_1",
                "session_instance_id": inst_id,
                "turn_request_id": "req_ms_turn_1",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单列表"},
                "open_tabs": open_tabs_payload,
            },
        )
        assert t1.status_code == 200
        f1 = _parse_sse(t1.text)
        inc1 = next(data for ev, data in f1 if ev == "turn.incomplete")
        assert inc1["detail_key"] == "workbenchPlan.ambiguousTab"
        rec = inc1["recovery"]
        assert rec["action"] == "choose_tab"
        assert rec["tab_token"].startswith("wbtab_")
        assert len(rec["tab_options"]) == 2
        assert all("secret" not in opt["url_path"] and "tab_id" not in opt for opt in rec["tab_options"])
        assert sql_stage_invocations["count"] == 0

        # Turn 2: user picks option 1 (TAB_B) -> full 3-system nav + collect + SQLite join -> observed + sql_summaries
        t2 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_ms_e2e_1",
                "session_instance_id": inst_id,
                "turn_request_id": "req_ms_turn_2",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单列表"},
                "open_tabs": open_tabs_payload,
                "tab_choice": {"token": rec["tab_token"], "option_id": rec["tab_options"][0]["id"]},
            },
        )
        assert t2.status_code == 200
        f2 = _parse_sse(t2.text)
        assert not any(ev == "text.final" for ev, _ in f2), "observed multi_source must withhold unverified model text"
        done2 = next(data for ev, data in f2 if ev == "turn.done")
        ver2 = done2["verification"]
        assert ver2["status"] == "observed"
        assert ver2["candidate"] is None
        assert ver2["missing"] == []
        assert nav_tabs_called == [TAB_B]
        assert sql_stage_invocations["count"] == 1
        assert len(ver2["sql_summaries"]) == 1
        s0 = ver2["sql_summaries"][0]
        assert s0["total_records"] == 2
        assert s0["preview_rows"][0]["total_amount"] == 380
        notes = {n["app_name"]: n for n in s0["source_notes"]}
        assert notes["结算系统"]["coverage_status"] == "partial"

        # Turn 3 (MT-V-09): Tab C closes -> fast-fails with TAB_CLOSED without entering SQL stage
        fail_tab_c["enabled"] = True
        t3 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_ms_e2e_1",
                "session_instance_id": inst_id,
                "turn_request_id": "req_ms_turn_3",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单列表"},
                "open_tabs": open_tabs_payload,
            },
        )
        assert t3.status_code == 200
        f3 = _parse_sse(t3.text)
        inc3 = next(data for ev, data in f3 if ev == "turn.incomplete")
        assert "结算系统" in str(inc3.get("question") or "")
        assert "TAB_CLOSED" in str(inc3.get("question") or "")
        assert sql_stage_invocations["count"] == 1


@pytest.mark.asyncio
async def test_preflight_two_ambiguous_apps_and_exact_match_priority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify:
    1. Exact match ("订单系统") beats substring peer ("海外订单系统") without false AMBIGUOUS_TAB.
    2. When both B and C have 2 open tabs, Phase 2A preflight resolves B then C with ZERO wasted
       browser reads before all tabs are bound, and session_pins avoids any disambiguation loop.
    """
    from fastapi import FastAPI
    import httpx
    from jiuwenswarm.genesis_workbench import history_store, runtime_bridge
    from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption

    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "owner-ms-2")
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(
        runtime_bridge,
        "_resolve_read_targets",
        lambda primary, refs, agent, require_current_catalog=False: {
            "app_a": ["https://a.example.com"],
            "app_a_overseas": ["https://ao.example.com"],
            "app_b": ["https://b.example.com"],
            "app_c": ["https://c.example.com"],
        },
    )
    monkeypatch.setattr(
        runtime_bridge,
        "_list_catalog_apps",
        lambda *_: (
            [],
            {},
            {
                "app_a": "订单系统",
                "app_a_overseas": "海外订单系统",
                "app_b": "发货系统",
                "app_c": "结算系统",
            },
        ),
    )
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(
        runtime_bridge,
        "resolve_workbench_agent",
        lambda _: WorkbenchAgentOption(agent_id="default-general", name="通用 AI 助手", kind="default"),
    )

    browser_reads = {"count": 0}
    ms_plan = {
        "route": "multi_source",
        "goals": [{"quote": "联合统计三系统", "kind": "multi_source"}],
        "tab_plans": [
            {"alias": "orders", "app_hint": "订单系统", "goal_hint": "订单"},
            {"alias": "shipping", "app_hint": "发货系统", "goal_hint": "发货"},
            {"alias": "settlement", "app_hint": "结算系统", "goal_hint": "结算"},
        ],
    }

    async def fake_interpret(model, prompt, context, **kwargs):
        return TaskIntent.parse(prompt, ms_plan)

    monkeypatch.setattr(runtime_bridge, "interpret", fake_interpret)
    bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", bridge)

    async def fake_build_deep_agent(self_bridge, *, entry, agent, allowed_origins, collector):
        collector.browser_snapshot_available = True
        entry.planner_model = object()

        async def count_primary(tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
            browser_reads["count"] += 1
            return False, json.dumps({"ok": False, "error": "TAB_CLOSED"})

        async def count_secondary(tab_id: str, tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
            browser_reads["count"] += 1
            return False, json.dumps({"ok": False, "error": "TAB_CLOSED"})

        collector.read_registered_browser = count_primary
        collector.read_secondary_browser = count_secondary
        return object()

    monkeypatch.setattr(runtime_bridge.WorkbenchRuntimeBridge, "_build_deep_agent", fake_build_deep_agent)

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    transport = httpx.ASGITransport(app=app)
    tab_ao = "tab_" + "1" * 32
    tab_b2 = "tab_" + "2" * 32
    tab_c2 = "tab_" + "3" * 32
    open_tabs_payload = [
        {"tab_id": TAB_A, "app_id": "app_a", "title": "订单系统", "url": "https://a.example.com/orders"},
        {"tab_id": tab_ao, "app_id": "app_a_overseas", "title": "海外订单系统", "url": "https://ao.example.com/orders"},
        {"tab_id": TAB_B, "app_id": "app_b", "title": "发货华东", "url": "https://b.example.com/east"},
        {"tab_id": tab_b2, "app_id": "app_b", "title": "发货华南", "url": "https://b.example.com/south"},
        {"tab_id": TAB_C, "app_id": "app_c", "title": "结算A", "url": "https://c.example.com/a"},
        {"tab_id": tab_c2, "app_id": "app_c", "title": "结算B", "url": "https://c.example.com/b"},
    ]
    prompt = "联合统计三系统：订单系统、发货系统、结算系统"

    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        sess_resp = await client.post(
            "/api/v1/genesis/workbench/sessions",
            json={
                "wb_session_id": "wb_ms_preflight_2",
                "request_id": "wb_ms_preflight_2",
                "app_id": "app_a",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
            },
        )
        assert sess_resp.status_code == 200
        inst_id = sess_resp.json()["session_instance_id"]

        # Turn 1: "订单系统" exact-matches app_a; asks choose_tab for app_b with 0 browser reads!
        t1 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_ms_preflight_2",
                "session_instance_id": inst_id,
                "turn_request_id": "req_pf_1",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单系统"},
                "open_tabs": open_tabs_payload,
            },
        )
        inc1 = next(data for ev, data in _parse_sse(t1.text) if ev == "turn.incomplete")
        assert inc1.get("phase") == "preflight"
        assert inc1["recovery"]["target_app_id"] == "app_b"
        assert browser_reads["count"] == 0

        # Turn 2: choose B -> B is pinned, immediately asks choose_tab for app_c with 0 browser reads!
        t2 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_ms_preflight_2",
                "session_instance_id": inst_id,
                "turn_request_id": "req_pf_2",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单系统"},
                "open_tabs": open_tabs_payload,
                "tab_choice": {
                    "token": inc1["recovery"]["tab_token"],
                    "option_id": inc1["recovery"]["tab_options"][0]["id"],
                },
            },
        )
        inc2 = next(data for ev, data in _parse_sse(t2.text) if ev == "turn.incomplete")
        assert inc2.get("phase") == "preflight"
        assert inc2["recovery"]["target_app_id"] == "app_c"
        assert browser_reads["count"] == 0

        # TOCTOU check (#3): if chosen tab_c closed before tab_choice arrives, reject with expired & unpin!
        open_tabs_without_c = [item for item in open_tabs_payload if item["tab_id"] != TAB_C]
        t3 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_ms_preflight_2",
                "session_instance_id": inst_id,
                "turn_request_id": "req_pf_3",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单系统"},
                "open_tabs": open_tabs_without_c,
                "tab_choice": {
                    "token": inc2["recovery"]["tab_token"],
                    "option_id": inc2["recovery"]["tab_options"][0]["id"],
                },
            },
        )
        inc3 = next(data for ev, data in _parse_sse(t3.text) if ev == "turn.incomplete")
        assert inc3["detail_key"] == "workbenchPlan.expired"
        entry = bridge._sessions["wb_ms_preflight_2"]
        assert entry.get_tab_tokens().lookup_pinned_tab("app_c", {TAB_C, tab_c2}) is None


@pytest.mark.asyncio
async def test_p0_p1_secondary_nav_choice_force_save_and_column_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify P0/P1 fixes end-to-end:
    - #2: Secondary tab ``nav_choice`` (``already_open=True``) does NOT pollute primary Stage-1 context
      and skips redundant re-navigation on Tab B while recording NavMemory under app_b (not app_a).
    - #4: ``workbench_query_datasets`` forces ``save_as_dataset=True`` on ``route='multi_source'``
      even if the model passes ``save_as_dataset=False``.
    - #6: Desensitized ``column_labels`` from host ``tableAlignment`` flow into ``collected_catalog``.
    """
    from fastapi import FastAPI
    import httpx
    from jiuwenswarm.genesis_workbench import history_store, runtime_bridge
    from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
    from jiuwenswarm.genesis_workbench.navigation.memory import NavMemoryStore

    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "owner-ms-nav-1")
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(
        runtime_bridge,
        "_resolve_read_targets",
        lambda primary, refs, agent, require_current_catalog=False: {
            "app_a": ["https://a.example.com"],
            "app_b": ["https://b.example.com"],
        },
    )
    monkeypatch.setattr(
        runtime_bridge,
        "_list_catalog_apps",
        lambda *_: (
            [],
            {"app_a": ["https://a.example.com"], "app_b": ["https://b.example.com"]},
            {"app_a": "订单系统", "app_b": "发货系统"},
        ),
    )
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(
        runtime_bridge,
        "resolve_workbench_agent",
        lambda _: WorkbenchAgentOption(agent_id="default-general", name="通用 AI 助手", kind="default"),
    )

    seen_contexts: list[dict[str, Any]] = []
    seen_queries: list[str] = []
    nav_b_scans = {"count": 0}
    ms_plan = {
        "route": "multi_source",
        "goals": [{"quote": "关联订单和发货统计", "kind": "multi_source"}],
        "tab_plans": [
            {"alias": "orders", "app_hint": "订单系统", "goal_hint": "订单与金额"},
            {"alias": "shipping", "app_hint": "发货系统", "menu_path": ["发货查询"], "goal_hint": "发货承运商"},
        ],
    }

    async def fake_interpret(model, prompt, context, **kwargs):
        seen_contexts.append(dict(context))
        return TaskIntent.parse(prompt, ms_plan)

    monkeypatch.setattr(runtime_bridge, "interpret", fake_interpret)
    bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", bridge)

    class _FakeComputeAgent:
        def __init__(self, collector: WorkbenchTurnEventCollector) -> None:
            self.collector = collector

        async def stream(self, inputs: dict[str, Any]):
            seen_queries.append(str(inputs.get("query") or ""))
            tools = {t.card.name: t for t in build_workbench_host_tools(self.collector)}
            src_ids = list(self.collector.evidence.sources.keys())
            # Deliberately pass save_as_dataset=False to verify server-side forced save (#4)!
            raw_sql = await tools["workbench_query_datasets"].invoke({
                "datasets": {"orders": src_ids[0], "shipping": src_ids[1]},
                "sql": "SELECT o.ordNo, s.carrier, o.amt FROM orders o JOIN shipping s ON o.ordNo = s.ordNo",
                "name": "订单发货关联",
                "save_as_dataset": False,
            })
            parsed = json.loads(raw_sql)
            assert parsed["ok"] is True
            assert str(parsed.get("dataset_id") or "").startswith("ds_")
            yield {"type": "answer", "payload": {"content": "done"}}

    async def fake_build_deep_agent(self_bridge, *, entry, agent, allowed_origins, collector):
        collector.browser_snapshot_available = True
        entry.planner_model = object()

        async def read_primary(tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
            if tool_name == "workbench_page_profile":
                return True, json.dumps({
                    "ok": True,
                    "url": "https://a.example.com/orders",
                    "tables": [],
                    "apis": [{
                        "reqId": "req_a1",
                        "tableAlignment": {
                            "matchedColumns": 3,
                            "columns": [
                                {"header": "订单编号", "field": "ordNo", "match": "exact_value"},
                                {"header": "订单金额", "field": "amt", "match": "exact_value"},
                                {"header": "手机号", "field": "phone_token", "match": "exact_value"},
                            ],
                        },
                    }],
                })
            if tool_name == "workbench_list_apis":
                return True, json.dumps({
                    "ok": True,
                    "apis": [{
                        "reqId": "req_a1",
                        "method": "GET",
                        "urlPath": "/api/orders",
                        "itemsPath": "rows",
                        "totalCount": 1,
                        "itemCount": 1,
                        "sampleKeys": ["ordNo", "amt"],
                    }],
                })
            if tool_name == "workbench_capture_api":
                return True, json.dumps({
                    "ok": True,
                    "source_url": "https://a.example.com/api/orders",
                    "pages_fetched": 1,
                    "records": [{"ordNo": "O1", "amt": 500}],
                    "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1, "expected_rows": 1, "traversal": "exhausted"},
                })
            return False, json.dumps({"error": "UNEXPECTED"})

        async def read_secondary(tab_id: str, tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
            if tab_id == TAB_B:
                if tool_name == "workbench_nav_scan":
                    nav_b_scans["count"] += 1
                    # Tier B near-match with weak landing -> triggers confirmMenu on secondary tab B!
                    return True, json.dumps({
                        "ok": True,
                        "generation": 1,
                        "url": "https://b.example.com/home",
                        "stats": {"nav_binding_version": 1, "clusters": 1, "candidates": 1, "visible": 1, "collapsed": 0, "frames": 1},
                        "candidates": [{
                            "id": "b1",
                            "label": "发货查询台账",
                            "path": ["物流中心"],
                            "href_path": "/shipping/ledger",
                            "kind": "link",
                            "frame": "main",
                            "region": "sidebar",
                            "visible": True,
                            "unsafe": False,
                        }],
                    })
                if tool_name == "workbench_nav_act":
                    return True, json.dumps({"action_id": "fixture-action", "ok": True, "via": "click", "url": "https://b.example.com/shipping/ledger", "effect": {"url_changed": True}})
                if tool_name == "workbench_nav_verify":
                    return True, json.dumps({"action_id": "fixture-action", "signals": [], "contradictions": []})
                if tool_name == "workbench_page_profile":
                    return True, json.dumps({"ok": True, "url": "https://b.example.com/shipping/ledger", "tables": []})
                if tool_name == "workbench_list_apis":
                    return True, json.dumps({
                        "ok": True,
                        "apis": [{
                            "reqId": "req_b1",
                            "method": "GET",
                            "urlPath": "/api/shipping",
                            "itemsPath": "rows",
                            "totalCount": 1,
                            "itemCount": 1,
                            "sampleKeys": ["ordNo", "carrier"],
                        }],
                    })
                if tool_name == "workbench_capture_api":
                    return True, json.dumps({
                        "ok": True,
                        "source_url": "https://b.example.com/api/shipping",
                        "pages_fetched": 1,
                        "records": [{"ordNo": "O1", "carrier": "顺丰"}],
                        "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1, "expected_rows": 1, "traversal": "exhausted"},
                    })
            return False, json.dumps({"error": "TAB_NOT_FOUND"})

        collector.read_registered_browser = read_primary
        collector.read_secondary_browser = read_secondary
        return _FakeComputeAgent(collector)

    monkeypatch.setattr(runtime_bridge.WorkbenchRuntimeBridge, "_build_deep_agent", fake_build_deep_agent)

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    transport = httpx.ASGITransport(app=app)
    open_tabs_payload = [
        {"tab_id": TAB_A, "app_id": "app_a", "title": "订单系统", "url": "https://a.example.com/orders"},
        {"tab_id": TAB_B, "app_id": "app_b", "title": "发货系统", "url": "https://b.example.com/home"},
    ]
    prompt = "从订单系统和发货系统关联订单和发货统计"

    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        sess_resp = await client.post(
            "/api/v1/genesis/workbench/sessions",
            json={
                "wb_session_id": "wb_ms_nav_fix",
                "request_id": "wb_ms_nav_fix",
                "app_id": "app_a",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
            },
        )
        inst_id = sess_resp.json()["session_instance_id"]

        # Turn 1: Tab B pauses with confirm_menu carrying target_tab_id=TAB_B & target_app_name="发货系统"
        t1 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_ms_nav_fix",
                "session_instance_id": inst_id,
                "turn_request_id": "req_nav_fix_1",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单系统"},
                "open_tabs": open_tabs_payload,
            },
        )
        inc1 = next(data for ev, data in _parse_sse(t1.text) if ev == "turn.incomplete")
        assert inc1["detail_key"] == "workbenchPlan.confirmMenu"
        nav_rec = inc1["recovery"]
        assert nav_rec["target_tab_id"] == TAB_B
        assert nav_rec["target_app_name"] == "发货系统"
        assert nav_b_scans["count"] == 1

        # Turn 2: User confirms already_open on Tab B -> must NOT pollute primary context, must skip re-scanning Tab B,
        # must force-save SQL dataset, must include sanitized column_labels, and must save nav memory ONLY in app_b!
        t2 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_ms_nav_fix",
                "session_instance_id": inst_id,
                "turn_request_id": "req_nav_fix_2",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单系统"},
                "open_tabs": open_tabs_payload,
                "nav_choice": {"token": nav_rec["nav_token"], "option_id": nav_rec["options"][0]["id"]},
            },
        )
        done2 = next(data for ev, data in _parse_sse(t2.text) if ev == "turn.done")
        assert done2["verification"]["status"] == "observed"
        assert len(done2["verification"]["sql_summaries"]) == 1
        # Secondary nav_choice did NOT taint primary Stage-1 context
        assert "nav_target_override" not in seen_contexts[-1]
        assert "user_confirmed_on_target_page" not in seen_contexts[-1]
        # Tab B was NOT re-scanned/re-clicked after user confirmed already_open
        assert nav_b_scans["count"] == 1
        # Column labels flowed into SQL stage query and sensitive fields were stripped (#6)
        assert "订单编号" in seen_queries[-1]
        assert "订单金额" in seen_queries[-1]
        assert "phone_token" not in seen_queries[-1]
        # NavMemory persisted strictly under app_b, NOT app_a
        mem_b = NavMemoryStore(tmp_path, owner_key="owner-ms-nav-1", app_id="app_b")
        mem_a = NavMemoryStore(tmp_path, owner_key="owner-ms-nav-1", app_id="app_a")
        assert mem_b.lookup("https://b.example.com", ["发货查询"]) is not None
        assert mem_a.lookup("https://a.example.com", ["发货查询"]) is None


@pytest.mark.asyncio
async def test_final_pass_chained_sql_provenance_and_same_tab_single_nav_consume(
    tmp_path: Path,
) -> None:
    """Verify:
    1. Chained SQL (ds_sql_2 -> ds_sql_1 -> [ds_a, ds_b]) transitively preserves leaf source_notes
       (captured_at + partial coverage warning) in TurnEvidence.evaluate().
    2. When two TabReadPlans target the SAME tab, a single chosen_nav_choice(already_open=True)
       applies ONLY to the matching plan and still navigates the second plan.
    """
    from jiuwenswarm.genesis_workbench.datasets import save_dataset
    from jiuwenswarm.genesis_workbench.multi_source import MultiSourceContext, run_multi_source_collection
    from jiuwenswarm.genesis_workbench.navigation.ask import NavOption, ResolvedNavChoice
    from jiuwenswarm.genesis_workbench.sql_query import query_datasets
    from jiuwenswarm.genesis_workbench.tab_opening import TabChoiceTokenStore
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent
    from jiuwenswarm.genesis_workbench.verification import TurnEvidence
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    # --- Part 1: Chained SQL transitive provenance ---
    session_dir = tmp_path / "sess_chained_sql"
    session_dir.mkdir(parents=True, exist_ok=True)
    meta_a, _, _ = save_dataset(
        session_dir,
        json.dumps([{"id": 1, "dept": "华东", "amt": 100}, {"id": 2, "dept": "华南", "amt": 200}], ensure_ascii=False),
        name="订单",
        source_app_id="app_a",
        source_url="https://a.example.com/api/orders",
        pages_fetched=1,
        source_kind="api_capture",
        source_tab_id=TAB_A,
        source_app_name="订单系统",
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 2},
    )
    meta_b, _, _ = save_dataset(
        session_dir,
        json.dumps([{"id": 1, "status": "已结算"}, {"id": 2, "status": "待结算"}], ensure_ascii=False),
        name="结算",
        source_app_id="app_b",
        source_url="https://b.example.com/jsp/settle.jsp",
        pages_fetched=1,
        source_kind="visible_table",
        source_tab_id=TAB_B,
        source_app_name="结算系统",
        coverage={"status": "partial", "channel": "visible_table", "captured_pages": 1, "captured_rows": 2},
    )
    sql1 = query_datasets(
        session_dir,
        {"o": meta_a["dataset_id"], "s": meta_b["dataset_id"]},
        "SELECT o.dept, s.status, o.amt FROM o JOIN s ON o.id = s.id",
        "第一步关联明细",
        save_as_dataset=True,
    )
    sql2 = query_datasets(
        session_dir,
        {"joined": sql1["dataset_id"]},
        "SELECT status, SUM(amt) AS total_amt FROM joined GROUP BY status ORDER BY total_amt DESC",
        "第二步状态汇总",
        save_as_dataset=True,
    )
    prompt = "从订单系统和结算系统关联后按状态汇总金额"
    ms_intent = TaskIntent.parse(prompt, {
        "route": "multi_source",
        "full_scope": False,
        "tab_plans": [
            {"alias": "o", "app_hint": "订单系统", "menu_path": [], "goal_hint": "订单"},
            {"alias": "s", "app_hint": "结算系统", "menu_path": [], "goal_hint": "结算"},
        ],
        "goals": [{"kind": "multi_source", "quote": "按状态汇总金额"}],
    })
    ev = TurnEvidence(
        intent=ms_intent,
        turn_id="wbt_chained_1",
        sources={meta_a["dataset_id"]: meta_a, meta_b["dataset_id"]: meta_b},
        results={sql1["dataset_id"]: sql1, sql2["dataset_id"]: sql2},
        app_names={"app_a": "订单系统", "app_b": "结算系统"},
    )
    from jiuwenswarm.genesis_workbench.collection_state import CollectionState

    positions = CollectionState()
    assert "scope" in ms_intent.gaps(ev)
    for plan, meta in zip(ms_intent.tab_plans, (meta_a, meta_b)):
        slot = positions.plan(meta["source_tab_id"], meta["source_app_id"], plan.alias)
        positions.bind(slot, [meta])
        ev.planned_inputs.append(slot)
    receipt = ev.evaluate(session_dir, prompt, has_answer=True)
    assert receipt["status"] == "observed"
    summaries = {item["dataset_id"]: item for item in receipt["sql_summaries"]}
    assert sql2["dataset_id"] in summaries
    chained_notes = {n["app_name"]: n for n in summaries[sql2["dataset_id"]]["source_notes"]}
    assert set(chained_notes.keys()) == {"订单系统", "结算系统"}
    assert chained_notes["结算系统"]["coverage_status"] == "partial"

    # --- Part 2: Same-tab multi-plan single-consumption guard ---
    collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="app_a",
        app_name="订单系统",
        exec_mode="guided_auto",
        allowed_origins=["https://a.example.com"],
        browser_snapshot_available=True,
        context_tab_id=TAB_A,
        read_target_tabs={TAB_A: "app_a"},
        read_targets={"app_a": ["https://a.example.com"]},
        runtime_permissions=frozenset({"read_api_data", "inspect_page", "fetch_paginated", "navigate"}),
    )
    nav_calls: list[tuple[list[str], bool]] = []

    async def fake_nav(nav_target, *, target_tab_id=None, target_app_id=None, allow_nav_override=True):
        nav_calls.append((list(nav_target.menu_path), bool(allow_nav_override)))
        return True, {"nav_start_seq": 0, "resolved_menu_path": list(nav_target.menu_path)}, ""

    async def fake_read_primary(tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
        if tool_name == "workbench_page_profile":
            return True, json.dumps({"ok": True, "url": "https://a.example.com/list", "tables": []})
        if tool_name == "workbench_list_apis":
            return True, json.dumps({
                "ok": True,
                "apis": [{
                    "reqId": "req_same_1",
                    "method": "GET",
                    "urlPath": "/api/items",
                    "itemsPath": "rows",
                    "totalCount": 1,
                    "itemCount": 1,
                    "sampleKeys": ["id", "val"],
                }],
            })
        if tool_name == "workbench_capture_api":
            return True, json.dumps({
                "ok": True,
                "source_url": "https://a.example.com/api/items",
                "pages_fetched": 1,
                "records": [{"id": 1, "val": 10}],
                "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1, "expected_rows": 1, "traversal": "exhausted"},
            })
        return False, "{}"

    collector.read_registered_browser = fake_read_primary

    class _DummyTracker:
        def start(self, *args, **kwargs): ...
        def finish(self, *args, **kwargs): ...

    same_tab_prompt = "从订单系统的订单菜单和客户菜单分别采集后汇总"
    same_tab_intent = TaskIntent.parse(same_tab_prompt, {
        "route": "multi_source",
        "full_scope": False,
        "tab_plans": [
            {"alias": "orders", "app_hint": "订单系统", "tab_id": TAB_A, "menu_path": ["订单菜单"], "goal_hint": "订单"},
            {"alias": "customers", "app_hint": "订单系统", "tab_id": TAB_A, "menu_path": ["客户菜单"], "goal_hint": "客户"},
        ],
        "goals": [{"kind": "multi_source", "quote": "分别采集后汇总"}],
    })
    chosen_nav = ResolvedNavChoice(
        action="confirm_menu",
        selected=NavOption(id="opt_1", label="订单菜单", path=("业务",)),
        requested_menu_path=("订单菜单",),
        already_open=True,
        target_tab_id=TAB_A,
        origin="https://a.example.com",
    )
    ctx = MultiSourceContext(
        wb_session_id="wb_same_tab",
        turn_id="wbt_same_tab",
        owner_key="owner_same",
        app_id="app_a",
        app_name="订单系统",
        context_tab_id=TAB_A,
        exec_mode="guided_auto",
        user_prompt=same_tab_prompt,
        page_snapshot={"url": "https://a.example.com/orders", "title": "订单系统"},
        authorized_open_tabs=[{"tab_id": TAB_A, "app_id": "app_a", "title": "订单系统", "url": "https://a.example.com/orders"}],
        authorized_open_origins={"app_a": ["https://a.example.com"]},
        read_targets={"app_a": ["https://a.example.com"]},
        open_app_targets={},
        catalog_titles={"app_a": "订单系统"},
        collector=collector,
        tab_tokens=TabChoiceTokenStore(),
        planner_model=None,
        diag_ctx={},
        stage_tracker=_DummyTracker(),
        chosen_nav_choice=chosen_nav,
        stop_plan=lambda *a, **k: (_ for _ in ()).throw(AssertionError(f"unexpected stop_plan: {a}")),
        execute_guided_nav_stage=fake_nav,
        open_tab=None,
        parse_browser_json=lambda raw: json.loads(raw) if raw else {},
        merge_profile_api_alignments=lambda a, b: a,
        workspace_root=tmp_path,
        settle_max_retries=0,
        settle_interval_s=0.0,
    )
    ok, catalog = await run_multi_source_collection(ctx, same_tab_intent)
    assert ok is True
    assert len(catalog) == 2
    # Plan 1 ("订单菜单") skipped nav via already_open=True; Plan 2 ("客户菜单") STILL navigated with allow_nav_override=False!
    assert nav_calls == [(["客户菜单"], False)]


def test_multi_source_sql_empty_join_diagnostic_hint_and_superseded_zero_row_filter(
    tmp_path: Path,
) -> None:
    """Verify:
    1. Multi-table SQL returning 0 rows on non-empty inputs returns a desensitized empty_result_hint
       with safe samples, whitespace flags, and PII shape redaction (no raw 18-digit ID / sensitive fields).
    2. Empty input table reports reason='empty_input_table' and empty_tables.
    3. When a subsequent non-empty SQL succeeds, TurnEvidence.evaluate() filters out the superseded
       0-row SQL summary; if all SQL results legitimately return 0 rows, they are preserved honestly.
    """
    from jiuwenswarm.genesis_workbench.datasets import save_dataset
    from jiuwenswarm.genesis_workbench.sql_query import query_datasets
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent
    from jiuwenswarm.genesis_workbench.verification import TurnEvidence

    session_dir = tmp_path / "sess_empty_hint"
    session_dir.mkdir(parents=True, exist_ok=True)
    meta_a, _, _ = save_dataset(
        session_dir,
        json.dumps([
            {"order_no": "ORD-001", "dept": "华东 ", "biz_code": "360724199001011234 ", "id_card": "110101199001011234", "amt": 100},
            {"order_no": "ORD-002", "dept": "华南", "biz_code": "360724199002025678", "id_card": "110101199002025678", "amt": 200},
        ], ensure_ascii=False),
        name="订单",
        source_app_id="app_a",
        source_url="https://a.example.com/api/orders",
        pages_fetched=1,
        source_kind="api_capture",
        source_tab_id=TAB_A,
        source_app_name="订单系统",
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 2},
    )
    meta_b, _, _ = save_dataset(
        session_dir,
        json.dumps([
            {"order_no": "001", "dept": "华东", "biz_code": "360724199001011234", "carrier": "顺丰"},
            {"order_no": "002", "dept": "华南", "biz_code": "360724199002025678", "carrier": "京东"},
        ], ensure_ascii=False),
        name="发货",
        source_app_id="app_b",
        source_url="https://b.example.com/api/shipping",
        pages_fetched=1,
        source_kind="api_capture",
        source_tab_id=TAB_B,
        source_app_name="发货系统",
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 2},
    )
    meta_empty, _, _ = save_dataset(
        session_dir,
        json.dumps([], ensure_ascii=False),
        name="空结算",
        source_app_id="app_c",
        source_url="https://c.example.com/api/settlement",
        pages_fetched=1,
        source_kind="api_capture",
        source_tab_id=TAB_C,
        source_app_name="结算系统",
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 0},
    )

    # Case 1: Empty join on non-empty inputs (prefix + whitespace + PII shape check)
    sql_zero = query_datasets(
        session_dir,
        {"o": meta_a["dataset_id"], "s": meta_b["dataset_id"]},
        "SELECT o.order_no, o.dept, o.biz_code, s.carrier FROM o JOIN s ON o.order_no = s.order_no AND o.dept = s.dept AND o.biz_code = s.biz_code",
        "首次关联尝试",
        save_as_dataset=True,
    )
    assert sql_zero["total_records"] == 0
    hint = sql_zero.get("empty_result_hint")
    assert isinstance(hint, dict)
    assert hint["reason"] == "zero_rows_on_non_empty_inputs"
    assert hint["input_row_counts"] == {"o": 2, "s": 2}
    o_prof = hint["column_profiles"]["o"]
    s_prof = hint["column_profiles"]["s"]
    assert o_prof["order_no"]["samples"] == ["ORD-001", "ORD-002"]
    assert s_prof["order_no"]["samples"] == ["001", "002"]
    assert o_prof["dept"].get("has_whitespace_padding") is True
    # Sensitive field name excluded completely
    assert "id_card" not in o_prof
    # Non-sensitive column carrying 18-digit PII must NOT leak raw value; emits shape instead
    assert "samples" not in o_prof["biz_code"]
    assert "360724199001011234" not in json.dumps(hint, ensure_ascii=False)
    assert "digits(18)+space" in o_prof["biz_code"]["shapes"]
    assert o_prof["biz_code"].get("has_whitespace_padding") is True

    # Case 2: Empty input table reports reason='empty_input_table'
    sql_empty_in = query_datasets(
        session_dir,
        {"o": meta_a["dataset_id"], "c": meta_empty["dataset_id"]},
        "SELECT o.order_no FROM o JOIN c ON o.order_no = c._raw_json",
        "含空表关联",
        save_as_dataset=False,
    )
    assert sql_empty_in["empty_result_hint"]["reason"] == "empty_input_table"
    assert sql_empty_in["empty_result_hint"]["empty_tables"] == ["c"]

    # Case 3: LLM corrects SQL after reading hint -> non-empty result has NO empty_result_hint
    sql_fixed = query_datasets(
        session_dir,
        {"o": meta_a["dataset_id"], "s": meta_b["dataset_id"]},
        "SELECT TRIM(o.dept) AS dept, s.carrier, SUM(o.amt) AS total_amt FROM o JOIN s ON REPLACE(o.order_no, 'ORD-', '') = s.order_no GROUP BY TRIM(o.dept), s.carrier ORDER BY total_amt DESC",
        "修正后关联汇总",
        save_as_dataset=True,
    )
    assert sql_fixed["total_records"] == 2
    assert "empty_result_hint" not in sql_fixed

    # Case 4: TurnEvidence.evaluate() filters superseded 0-row SQL summary when a later non-empty SQL exists
    prompt = "从订单系统和发货系统按订单号关联汇总金额"
    ms_intent = TaskIntent.parse(prompt, {
        "route": "multi_source",
        "full_scope": False,
        "tab_plans": [
            {"alias": "o", "app_hint": "订单系统", "menu_path": [], "goal_hint": "订单"},
            {"alias": "s", "app_hint": "发货系统", "menu_path": [], "goal_hint": "发货"},
        ],
        "goals": [{"kind": "multi_source", "quote": "按订单号关联汇总金额"}],
    })
    ev_both = TurnEvidence(
        intent=ms_intent,
        turn_id="wbt_hint_both",
        sources={meta_a["dataset_id"]: meta_a, meta_b["dataset_id"]: meta_b},
        results={sql_zero["dataset_id"]: sql_zero, sql_fixed["dataset_id"]: sql_fixed},
        app_names={"app_a": "订单系统", "app_b": "发货系统"},
    )
    rec_both = ev_both.evaluate(session_dir, prompt, has_answer=True)
    assert [s["dataset_id"] for s in rec_both["sql_summaries"]] == [sql_fixed["dataset_id"]]

    # When ONLY a 0-row SQL exists, keep it honestly
    ev_zero_only = TurnEvidence(
        intent=ms_intent,
        turn_id="wbt_hint_zero_only",
        sources={meta_a["dataset_id"]: meta_a, meta_b["dataset_id"]: meta_b},
        results={sql_zero["dataset_id"]: sql_zero},
        app_names={"app_a": "订单系统", "app_b": "发货系统"},
    )
    rec_zero_only = ev_zero_only.evaluate(session_dir, prompt, has_answer=True)
    assert [s["dataset_id"] for s in rec_zero_only["sql_summaries"]] == [sql_zero["dataset_id"]]
    assert rec_zero_only["sql_summaries"][0]["total_records"] == 0


# ---------------------------------------------------------------------------
# A11 (A-5): Multi-source full-scope intent across JSP DOM, LLM DOM, recipe,
# permission denied, and current-page reverse controls (0 cross-page calls).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_name",
    [
        "jsp_single_table_full_scope",
        "second_read_failed",
        "model_select_dom_full_scope",
        "recipe_hit_full_scope",
        "permission_denied_read_only",
        "permission_denied_no_fetch_paginated",
        "current_page_wide_recipe_zero_cross_page",
        "current_page_model_widening_zero_cross_page",
    ],
)
async def test_a11_multi_source_full_scope_all_four_paths_and_current_page_controls(
    tmp_path: Path,
    case_name: str,
) -> None:
    from types import SimpleNamespace
    from jiuwenswarm.genesis_workbench.multi_source import MultiSourceContext, run_multi_source_collection
    from jiuwenswarm.genesis_workbench.observed_recipes import ObservedRecipeStore, SaveObservedRecipeRequest
    from jiuwenswarm.genesis_workbench.tab_opening import TabChoiceTokenStore
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent
    from jiuwenswarm.genesis_workbench.verification import Metric

    is_full_req = case_name in {
        "jsp_single_table_full_scope",
        "second_read_failed",
        "model_select_dom_full_scope",
        "recipe_hit_full_scope",
        "permission_denied_read_only",
        "permission_denied_no_fetch_paginated",
    }
    exec_mode = "read_only" if case_name == "permission_denied_read_only" else "guided_auto"
    perms = frozenset({"inspect_page", "read_api_data", "navigate", "switch_tab"})
    if case_name != "permission_denied_no_fetch_paginated":
        perms = perms | {"fetch_paginated"}

    session_dir = tmp_path / f"sess_{case_name}"
    session_dir.mkdir(parents=True, exist_ok=True)
    collector = _make_collector(session_dir)
    collector.exec_mode = exec_mode
    collector.runtime_permissions = perms
    collector.requested_full_scope = is_full_req

    # Save a wide ObservedRecipe (full_scope=True) on app_a for recipe cases
    if case_name in {"recipe_hit_full_scope", "current_page_wide_recipe_zero_cross_page"}:
        store = ObservedRecipeStore(tmp_path, owner_key="owner_a11", app_id="app_a")
        store.save(
            SaveObservedRecipeRequest(
                name="订单全量配方",
                app_id="app_a",
                app_name="订单系统",
                original_prompt="统计所有订单",
                menu_path=[],
                api_url_path="/api/orders/list",
                items_path="rows",
                full_scope=True,
                metrics=[Metric(metric="count")],
            ),
        )

    bridge_calls: list[tuple[str, str, dict[str, Any]]] = []
    stops: list[tuple[str, str]] = []
    recovery_actions = []

    async def handle_browser(tab_id: str, tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
        bridge_calls.append((tab_id, tool_name, dict(args)))
        if tool_name == "workbench_page_profile":
            if tab_id == TAB_A:
                if case_name == "jsp_single_table_full_scope":
                    return True, json.dumps({
                        "ok": True,
                        "url": "https://a.example.com/jsp/orders.jsp",
                        "tables": [{"tableIndex": 1, "headers": ["订单号", "金额"]}],
                    })
                if case_name in {"model_select_dom_full_scope", "current_page_model_widening_zero_cross_page"}:
                    return True, json.dumps({
                        "ok": True,
                        "url": "https://a.example.com/jsp/multi.jsp",
                        "tables": [
                            {"tableIndex": 1, "headers": ["汇总项", "值"]},
                            {"tableIndex": 2, "headers": ["订单号", "金额"]},
                        ],
                    })
            return True, json.dumps({"ok": True, "url": f"https://{'a' if tab_id == TAB_A else 'b'}.example.com/list", "tables": []})
        if tool_name == "workbench_list_apis":
            if tab_id == TAB_A and case_name in {
                "jsp_single_table_full_scope",
                "model_select_dom_full_scope",
                "current_page_model_widening_zero_cross_page",
            }:
                return True, json.dumps({"ok": True, "apis": []})
            return True, json.dumps({
                "ok": True,
                "apis": [{
                    "reqId": f"req_{'a' if tab_id == TAB_A else 'b'}",
                    "method": "GET",
                    "urlPath": "/api/orders/list" if tab_id == TAB_A else "/api/shipping/list",
                    "itemsPath": "rows",
                    "totalCount": 2,
                    "itemCount": 2,
                    "sampleKeys": ["order_no", "val"],
                }],
            })
        if tool_name == "workbench_capture_api":
            if case_name == "second_read_failed" and tab_id == TAB_B:
                return False, json.dumps({"error": "COLLECTION_TIMEOUT"})
            return True, json.dumps({
                "ok": True,
                "source_url": f"https://{'a' if tab_id == TAB_A else 'b'}.example.com/api/orders/list",
                "pages_fetched": 2 if args.get("fetch_all_pages") else 1,
                "records": [{"order_no": "ORD-1", "val": 100}, {"order_no": "ORD-2", "val": 200}],
                "coverage": {
                    "status": "complete",
                    "channel": "api_capture",
                    "captured_pages": 2 if args.get("fetch_all_pages") else 1,
                    "captured_rows": 2,
                    "expected_rows": 2,
                    "traversal": "exhausted",
                },
            })
        if tool_name == "workbench_collect_paginated_table":
            return True, json.dumps({
                "ok": True,
                "source_url": "https://a.example.com/jsp/orders.jsp",
                "pages_fetched": 2,
                "records": [{"订单号": "ORD-1", "金额": "100"}, {"订单号": "ORD-2", "金额": "200"}],
                "coverage": {
                    "status": "unknown",
                    "channel": "ui_pagination",
                    "captured_pages": 2,
                    "captured_rows": 2,
                    "traversal": "exhausted",
                    "reason": "FULL_SCOPE_UNVERIFIED",
                },
            })
        if tool_name == "workbench_read_visible_table":
            return True, json.dumps({
                "ok": True,
                "source_url": "https://a.example.com/jsp/multi.jsp",
                "records": [{"订单号": "ORD-1", "金额": "100"}],
                "coverage": {
                    "status": "partial",
                    "channel": "visible_table",
                    "captured_pages": 1,
                    "captured_rows": 1,
                    "reason": "VISIBLE_VIEW_ONLY",
                },
            })
        return False, "{}"

    collector.read_registered_browser = lambda tool_name, args: handle_browser(TAB_A, tool_name, args)
    collector.read_secondary_browser = lambda tab_id, tool_name, args: handle_browser(tab_id, tool_name, args)

    class _FakeModel:
        async def invoke(self, messages, **_kwargs):
            # Model deliberately returns wrong all_pages to test server-side enforcement!
            wrong_all_pages = False if is_full_req else True
            return SimpleNamespace(content=json.dumps({
                "action": "select",
                "source": {
                    "kind": "dom",
                    "tab_id": TAB_A,
                    "all_pages": wrong_all_pages,
                    "required_headers": ["订单号", "金额"],
                    "table_index": 2,
                },
            }, ensure_ascii=False))

    class _DummyTracker:
        def start(self, *args, **kwargs): ...
        def finish(self, *args, **kwargs): ...

    prompt = "从订单系统和发货系统采集全部数据汇总" if is_full_req else "仅查看当前页订单系统和发货系统汇总"
    # Note: deliberately omit tab_plans[0].full_scope (defaults to False) to prove inheritance from ms_intent.full_scope!
    ms_intent = TaskIntent.parse(prompt, {
        "route": "multi_source",
        "full_scope": is_full_req,
        "tab_plans": [
            {"alias": "orders", "app_hint": "订单系统", "tab_id": TAB_A, "menu_path": [], "goal_hint": "订单"},
            {"alias": "shipping", "app_hint": "发货系统", "tab_id": TAB_B, "menu_path": [], "goal_hint": "发货"},
        ],
        "goals": [{"kind": "multi_source", "quote": "汇总"}],
    })
    collector.evidence.intent = ms_intent

    ctx = MultiSourceContext(
        wb_session_id=f"wb_{case_name}",
        turn_id=f"wbt_{case_name}",
        owner_key="owner_a11",
        app_id="app_a",
        app_name="订单系统",
        context_tab_id=TAB_A,
        exec_mode=exec_mode,
        user_prompt=prompt,
        page_snapshot={"url": "https://a.example.com/list", "title": "订单系统"},
        authorized_open_tabs=[
            {"tab_id": TAB_A, "app_id": "app_a", "title": "订单系统", "url": "https://a.example.com/list"},
            {"tab_id": TAB_B, "app_id": "app_b", "title": "发货系统", "url": "https://b.example.com/list"},
        ],
        authorized_open_origins={"app_a": ["https://a.example.com"], "app_b": ["https://b.example.com"]},
        read_targets={"app_a": ["https://a.example.com"], "app_b": ["https://b.example.com"]},
        open_app_targets={},
        catalog_titles={"app_a": "订单系统", "app_b": "发货系统"},
        collector=collector,
        tab_tokens=TabChoiceTokenStore(),
        planner_model=_FakeModel(),
        diag_ctx={},
        stage_tracker=_DummyTracker(),
        chosen_nav_choice=None,
        stop_plan=lambda key, msg, **kw: (stops.append((key, msg)), recovery_actions.append(kw.get("recovery"))),
        execute_guided_nav_stage=lambda *_a, **_k: asyncio.sleep(0, result=(True, {"nav_start_seq": 0}, "")),
        open_tab=None,
        parse_browser_json=lambda raw: json.loads(raw) if raw else {},
        merge_profile_api_alignments=lambda a, b: a,
        workspace_root=tmp_path,
        settle_max_retries=0,
        settle_interval_s=0.0,
    )

    ok, catalog = await run_multi_source_collection(ctx, ms_intent)

    capture_calls = [
        (tid, name, args)
        for tid, name, args in bridge_calls
        if name in {"workbench_capture_api", "workbench_collect_paginated_table", "workbench_read_visible_table"}
    ]
    cross_page_calls = [
        c for c in capture_calls
        if c[1] == "workbench_collect_paginated_table" or (c[1] == "workbench_capture_api" and c[2].get("fetch_all_pages") is True)
    ]

    if case_name == "second_read_failed":
        assert not ok and len(catalog) == 1 and len(stops) == 1
        assert [tab for tab, _, _ in capture_calls] == [TAB_A, TAB_B]
        assert collector.inputs_blocked and recovery_actions == [None]
        return
    if case_name in {"permission_denied_read_only", "permission_denied_no_fetch_paginated"}:
        assert ok is False
        assert stops and stops[0][0] == "policyBlocked"
        assert capture_calls == []  # Zero bridge collection calls when full scope permission is missing!
        assert collector.hard_collection_failure is True
        assert collector.can_deliver_multi_source_observed is False
    elif case_name in {"jsp_single_table_full_scope", "model_select_dom_full_scope"}:
        assert ok is True
        assert len(catalog) == 2
        dom_calls = [c for c in capture_calls if c[0] == TAB_A]
        assert len(dom_calls) == 1 and dom_calls[0][1] == "workbench_collect_paginated_table"
        assert len(cross_page_calls) == 2  # Both TAB_A (DOM) and TAB_B (API) used cross-page!
    elif case_name == "recipe_hit_full_scope":
        assert ok is True
        assert len(catalog) == 2
        assert len(cross_page_calls) == 2
        assert all(c[1] == "workbench_capture_api" and c[2].get("fetch_all_pages") is True for c in capture_calls)
    else:
        # Current-page reverse controls: ZERO cross-page requests even with wide recipe or model widening!
        assert ok is True
        assert len(catalog) == 2
        assert cross_page_calls == []
        if case_name == "current_page_model_widening_zero_cross_page":
            assert any(c[0] == TAB_A and c[1] == "workbench_read_visible_table" for c in capture_calls)
        else:
            assert all(c[1] == "workbench_capture_api" and c[2].get("fetch_all_pages") is False for c in capture_calls)






