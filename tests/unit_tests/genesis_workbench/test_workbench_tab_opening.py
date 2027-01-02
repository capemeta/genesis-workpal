import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from openjiuwen.core.foundation.tool import McpToolCard
from openjiuwen.harness.tools.browser_move import clients

from jiuwenswarm.genesis_workbench import runtime_bridge as wb
from jiuwenswarm.genesis_workbench.tab_opening import explicit_web_urls
from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools


def test_b6_partial_snapshot_retains_dormant_grants_and_full_snapshot_revokes():
    from collections import OrderedDict
    from jiuwenswarm.genesis_workbench.tab_opening import reconcile_sandbox_tabs

    tabs = [{"tab_id": "tab_" + str(i) * 32, "url": "https://orders.test/list"} for i in range(9)]
    saved = OrderedDict((tab["tab_id"], {"origins": ["https://orders.test"]}) for tab in tabs[:8])
    dormant = tabs[0]["tab_id"]
    for raw, complete in ((tabs[1:], False), (tabs[1:] + [tabs[0]], True), (tabs[1:] + [{}], True)):
        live = reconcile_sandbox_tabs(saved, raw, complete=complete, expert_origins=set())
        assert dormant in saved and dormant not in {item["tab_id"] for item in live}
    assert len(reconcile_sandbox_tabs(saved, tabs[:8], complete=False, expert_origins=set())) == 8
    changed = {**tabs[0], "url": "https://other.test/list"}
    assert not reconcile_sandbox_tabs(saved, [changed], complete=False, expert_origins=set())
    assert dormant not in saved
    assert not reconcile_sandbox_tabs(saved, [], complete=True, expert_origins=set())
    assert not saved


def test_model_supplied_url_is_validated_and_origin_compatible_with_www_redirect():
    from jiuwenswarm.genesis_workbench.tab_opening import compatible_temporary_origins, validate_open_url

    assert validate_open_url("https://www.baidu.com/s?wd=a") == ("https://www.baidu.com/s?wd=a", "https://www.baidu.com")
    assert validate_open_url("http://127.0.0.1/admin") is None
    assert validate_open_url("https://user@example.com/") is None
    assert validate_open_url("file:///etc/passwd") is None
    assert validate_open_url("https://a.com/ b") is None
    assert compatible_temporary_origins("https://baidu.com") == ["https://baidu.com", "https://www.baidu.com"]
    assert compatible_temporary_origins("http://10.0.0.1:8080") == ["http://10.0.0.1:8080"]


def test_explicit_url_does_not_grant_other_paths_or_local_addresses():
    assert explicit_web_urls(
        "打开 https://example.com/start。参考 https://user@example.com/hidden、"
        "http://127.0.0.1/admin、http://127.1/admin、http://2130706433/admin、"
        "http://0x7f000001/admin、http://%31%32%37.0.0.1/admin、"
        "http://localhost./admin、http://metadata.google.internal/computeMetadata/v1、"
        "http://127.0.0.1:4173/、https://example.com\\@evil.com/，"
        "也打开 http://192.168.1.8:8080/admin 和 https://intranet.local:8443/info"
    ) == {
        "https://example.com/start": "https://example.com",
        "http://192.168.1.8:8080/admin": "http://192.168.1.8:8080",
        "https://intranet.local:8443/info": "https://intranet.local:8443",
    }


@pytest.mark.parametrize("outcome", ["success", "cancelled", "timeout"])
async def test_tab_open_round_trip_checks_turn_owner_and_receipt(tmp_path, monkeypatch, outcome):
    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workbench_runtime_bridge", lambda: bridge)
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: tmp_path)
    owner = "local-test"
    monkeypatch.setattr(wb, "_active_owner_key", lambda: owner)
    monkeypatch.setattr(wb, "is_enterprise", lambda: False)
    monkeypatch.setattr(wb, "get_workbench_store", lambda: SimpleNamespace(list_personal_apps=lambda: [
        SimpleNamespace(app_id="orders", url="https://orders.example.test"),
        SimpleNamespace(app_id="customers", url="https://customers.example.test"),
    ]))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    if outcome == "timeout":
        monkeypatch.setattr(wb, "_TAB_OPEN_TIMEOUT_S", 0.1)
    app = FastAPI()
    wb.register_workbench_http_routes(app)
    values = {}
    tab = "tab_" + "a" * 32

    async def build(*, entry, agent, allowed_origins, collector):
        collector.browser_snapshot_available = True
        tools = {tool.card.name: tool.func for tool in build_workbench_host_tools(collector)}

        async def stream(_inputs):
            tool = tools["workbench_open_tab"]
            values["unselected"] = json.loads(await tool({"kind": "app", "app_id": "ghost"}))
            values["unmentioned"] = json.loads(await tool({"kind": "url", "url": "http://127.0.0.1/admin"}))
            values["opened"] = json.loads(await tool({"kind": "app", "app_id": "customers"}))
            values["reused"] = json.loads(await tool({"kind": "app", "app_id": "customers"}))
            values["targets"] = json.loads(tools["workbench_list_read_targets"]())
            yield {"type": "answer", "payload": {"content": "测试完成"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        events = []
        try:
            async for frame in bridge.stream_turn({
                "wb_session_id": "wb_tab_open_test", "mode": "guided_auto",
                "user_prompt": "打开 @客户 并读取页面",
                "mentioned_apps": [{"app_id": "customers", "title": "客户"}],
            }):
                name, body = frame.splitlines()[:2]
                payload = json.loads(body.removeprefix("data: "))
                events.append(name)
                if name != "event: browser.open.requested":
                    continue
                path = "/api/v1/genesis/workbench/browser-open"
                assert payload["target"] == {"kind": "app", "app_id": "customers"}
                receipt = {key: payload[key] for key in ("wb_session_id", "turn_id", "opening_id")}
                receipt["tab_id"] = tab
                if outcome == "timeout":
                    await asyncio.sleep(0.2)
                    assert (await client.post(path, json=receipt)).status_code == 404
                    continue
                assert (await client.post(path, json={**receipt, "turn_id": "wbt_000000000000"})).status_code == 404
                assert (await client.post(path, json={**receipt, "error": "TAB_OPEN_FAILED"})).status_code == 400
                assert (await client.post(path, json=receipt, headers={"Origin": "https://unrelated.example"})).status_code == 403
                owner = "different-owner"
                assert (await client.post(path, json=receipt)).status_code == 404
                owner = "local-test"
                if outcome == "cancelled":
                    assert (await bridge.cancel_turn(receipt["wb_session_id"], turn_id=receipt["turn_id"]))["cancelled"]
                    await asyncio.sleep(0)
                else:
                    assert (await client.post(path, json=receipt)).status_code == 200
                assert (await client.post(path, json=receipt)).status_code == 404
            assert values["unselected"]["code"] == values["unmentioned"]["code"] == "TARGET_NOT_AUTHORIZED"
            assert events.count("event: browser.open.requested") == 1
            if outcome == "cancelled":
                assert "opened" not in values and events[-1] == "event: turn.error"
            elif outcome == "timeout":
                assert values["opened"]["code"] == "TAB_OPEN_TIMEOUT"
                assert values["reused"]["code"] == "TAB_OPEN_ALREADY_ATTEMPTED"
                assert values["targets"]["tabs"] == []
            else:
                assert values["opened"] == values["reused"] == {"ok": True, "tab_id": tab, "app_id": "customers"}
                assert values["targets"]["tabs"] == [{"app_id": "customers", "tab_id": tab}]
                assert events[-1] == "event: turn.done"
        finally:
            await bridge._destroy_session("wb_tab_open_test")


async def test_primary_link_operations_reuse_the_existing_exclusive_connection(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import workbench_toolset

    tab = "tab_" + "a" * 32
    calls = []

    async def invoke(name, args):
        calls.append((name, args))
        if name == "workbench_list_visible_links":
            return True, '{"links": [{"label": "2", "url": "/orders?page=2"}]}'
        return True, '{"ok": true}'

    def reject_second_connection(**_kwargs):
        pytest.fail("an exact primary action must reuse the live exclusive connection")

    monkeypatch.setattr(workbench_toolset, "resolve_workbench_browser_launch", reject_second_connection)
    collector = workbench_toolset.WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
        browser_snapshot_available=True, context_tab_id=tab,
        read_targets={"orders": ["https://orders.example.test"]}, read_target_tabs={tab: "orders"},
        read_registered_browser=invoke,
    )
    tools = {tool.card.name: tool.func for tool in build_workbench_host_tools(collector)}
    links = json.loads(await tools["workbench_list_page_links"](tab))
    navigation = json.loads(await tools["workbench_follow_link"](tab, links["links"][0]["url"]))
    assert navigation == {"ok": True, "tab_id": tab}
    assert calls == [
        ("workbench_list_visible_links", {"query": ""}),
        ("workbench_follow_visible_link", {"url": "/orders?page=2"}),
    ]


@pytest.mark.parametrize("target_kind", ["app", "url"])
async def test_browser_tools_address_tab_opened_in_current_turn(tmp_path, monkeypatch, target_kind):
    primary, opened = ["tab_" + ch * 32 for ch in ("a", "b")]
    origin = "https://search.example.test"
    app_id = "search" if target_kind == "app" else ""
    target = {"kind": "app", "app_id": app_id} if app_id else {"kind": "url", "url": origin}
    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "local-test")
    monkeypatch.setattr(wb, "_resolve_read_targets", lambda *_: {"orders": ["https://orders.example.test"]})
    monkeypatch.setattr(wb, "_list_catalog_apps", lambda *_: ([], {"search": [origin]}, {}))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(bridge, "_build_model", object)
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", "http://localhost:9222")
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://localhost:9000")
    monkeypatch.setenv("PLAYWRIGHT_MCP_ENV_JSON", "{}")
    monkeypatch.delenv("JIUWENSWARM_BROWSER_FORCE_MANAGED", raising=False)
    connections = []
    calls = []
    values = {}

    class BrowserClient:
        def __init__(self, config):
            self.env = config.params["env"]
            self.tab_id = self.env["PLAYWRIGHT_MCP_SESSION_ID"].removeprefix("workbench:")
            self.disconnected = False
            self.snapshot_taken = False
            self.search_text = ""
            connections.append(self)

        async def connect(self, *, timeout):
            return True

        async def disconnect(self, *, timeout):
            self.disconnected = True

        async def list_tools(self, *, timeout):
            return [McpToolCard(
                name=name, server_name="workbench_browser", description=name,
                input_params={"type": "object", "properties": props, "additionalProperties": False},
            ) for name, props in {
                "browser_snapshot": {},
                "browser_click": {},
                "browser_type": {"target": {"type": "string"}, "text": {"type": "string"}},
                "workbench_page_profile": {"keyword": {"type": "string"}},
                "workbench_read_visible_table": {},
                "workbench_switch_target": {},
                "workbench_prepare_reload": {},
                "workbench_reload_current_page": {},
                "workbench_close_reload": {},
            }.items()]

        async def call_tool(self, tool_name, arguments, *, timeout=None):
            calls.append((self.tab_id, tool_name, arguments))
            if tool_name == "browser_snapshot":
                self.snapshot_taken = True
                return "textbox [ref=e32]" if self.tab_id == opened else "orders page"
            if tool_name == "browser_type" and self.snapshot_taken:
                self.search_text = arguments["text"]
                return "typed"
            if tool_name == "workbench_page_profile":
                return json.dumps({"title": "Search", "url": origin})
            return "unexpected call"

    monkeypatch.setattr(clients, "BrowserMoveStdioClient", BrowserClient)

    def create_agent(_model, *, tools, rails, **_kwargs):
        registered = {tool.card.name: tool for tool in tools}
        assert "workbench_switch_target" not in registered
        assert {"workbench_prepare_reload", "workbench_reload_current_page", "workbench_close_reload"}.isdisjoint(registered)

        async def stream(inputs):
            snapshot = registered["browser_snapshot"]
            if inputs["query"] == "follow up":
                values["expired"] = await snapshot.invoke({"tab_id": opened})
            else:
                values["prompt"] = rails[0]._turn_context_text
                result = json.loads(await registered["workbench_open_tab"].invoke({"target": target, "activate": True}))
                tab_id = result["tab_id"]
                values["snapshot"] = await snapshot.invoke({"tab_id": tab_id})
                values["typed"] = await registered["browser_type"].invoke({
                    "tab_id": tab_id, "target": "e32", "text": "足球",
                })
                values["profile"] = json.loads(await registered["workbench_inspect_page"].invoke({"tab_id": tab_id}))
                values["unauthorized"] = await snapshot.invoke({"tab_id": "search"})
                values["primary"] = await snapshot.invoke({})
            yield {"type": "answer", "payload": {"content": "测试完成"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(wb, "create_deep_agent", create_agent)
    payload = {
        "wb_session_id": "wb_browser_tab_routing", "mode": "guided_auto", "app_id": "orders",
        "context_tab_id": primary, "user_prompt": "打开搜索页并搜索足球",
    }
    try:
        async for frame in bridge.stream_turn(payload):
            if frame.startswith("event: browser.open.requested"):
                data = json.loads(frame.splitlines()[1].removeprefix("data: "))
                assert data["activate"] is True
                assert await bridge.complete_tab_open(wb.TabOpenReceipt.model_validate({
                    **{key: data[key] for key in ("wb_session_id", "turn_id", "opening_id")}, "tab_id": opened,
                }))
        assert "后续每个 `browser_*` 操作都传入同一 `tab_id`" in values["prompt"]
        assert values["snapshot"] == {"result": "textbox [ref=e32]"}
        assert values["typed"] == {"result": "typed"}
        assert values["profile"]["url"] == origin
        assert values["primary"] == {"result": "orders page"}
        assert values["unauthorized"].error.startswith("TARGET_NOT_AUTHORIZED:")
        assert [client.tab_id for client in connections] == [primary, opened]
        assert connections[0].search_text == ""
        assert connections[1].search_text == "足球"
        assert connections[1].env["WORKBENCH_EXPECTED_APP_ID"] == app_id
        assert connections[1].env["WORKBENCH_ALLOWED_ORIGINS"].split(",")[0] == origin
        assert connections[1].env["WORKBENCH_ACTION_POLICY"] == "guided_auto"
        assert connections[1].env["PLAYWRIGHT_MCP_AUTO_OPEN"] == "0"
        assert all(client.disconnected for client in connections)
        assert calls[:2] == [(opened, "browser_snapshot", {}), (opened, "browser_type", {"target": "e32", "text": "足球"})]
        assert calls[-1] == (primary, "browser_snapshot", {})

        _ = [frame async for frame in bridge.stream_turn({**payload, "user_prompt": "follow up"})]
        assert values["expired"].error.startswith("TARGET_NOT_AUTHORIZED:")
        assert len(connections) == 2
    finally:
        await bridge._destroy_session(payload["wb_session_id"])


async def test_workbench_read_resolves_only_the_selected_physical_target(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import workbench_toolset

    left, right = ["tab_" + ch * 32 for ch in ("a", "b")]
    launched = []

    async def primary_read(_name, _args):
        return True, json.dumps({
            "records": [{"id": "001"}], "source_url": "https://orders.example.test/table", "page_fingerprint": "a" * 64,
        })

    def record_target(**kwargs):
        launched.append(kwargs["tab_id"])
        return None

    monkeypatch.setattr(workbench_toolset, "resolve_workbench_browser_launch", record_target)
    collector = workbench_toolset.WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="read_only",
        browser_snapshot_available=True, context_tab_id=left, read_registered_browser=primary_read,
        read_targets={"orders": ["https://orders.example.test"], "customers": ["https://customers.example.test"]},
        read_target_tabs={left: "orders", right: "customers"},
    )
    tools = {tool.card.name: tool.func for tool in build_workbench_host_tools(collector)}
    assert "workbench_run_reconciliation_skill" not in tools
    assert "workbench_list_reconciliation_skills" not in tools
    read = tools["workbench_capture_visible_table"]
    result = json.loads(await read(dataset_name="orders", target_app_id="customers", tab_id=right))
    assert not result["ok"] and launched == [right]
    result = json.loads(await read(dataset_name="orders", target_app_id="customers", tab_id=left))
    assert result["code"] == "TARGET_NOT_AUTHORIZED" and launched == [right]


def test_detect_external_web_fast_route_covers_search_explicit_url_and_hybrid_exclusions():
    from jiuwenswarm.genesis_workbench.tab_opening import detect_external_web_fast_route

    # Pure external search engine intent fast-routes immediately.
    baidu = detect_external_web_fast_route(
        "打开百度，搜索openclaw 找出前10条记录，汇总下",
        allowed_origins=["https://gov.example.test"],
    )
    assert baidu is not None
    assert baidu.url_hint == "https://www.baidu.com"
    assert baidu.site_label == "百度"
    assert baidu.explicit_url is False

    # Explicit external URL outside current app origins fast-routes.
    explicit = detect_external_web_fast_route(
        "打开 https://docs.python.org/3/ 看一下异步文档",
        allowed_origins=["https://gov.example.test"],
    )
    assert explicit is not None
    assert explicit.url_hint == "https://docs.python.org/3/"
    assert explicit.explicit_url is True

    # Current-app origin URL must NOT fast-route as external web.
    same_origin = detect_external_web_fast_route(
        "打开 https://gov.example.test/list 看看",
        allowed_origins=["https://gov.example.test"],
    )
    assert same_origin is None

    # Hybrid requests mentioning current page / attachments / @apps stay on Stage-1 planner.
    assert detect_external_web_fast_route(
        "打开百度搜行业政策，结合当前页面数据汇总",
        allowed_origins=["https://gov.example.test"],
    ) is None
    assert detect_external_web_fast_route(
        "打开百度搜 openclaw",
        allowed_origins=["https://gov.example.test"],
        has_attachments=True,
    ) is None
    assert detect_external_web_fast_route(
        "打开百度搜 openclaw",
        allowed_origins=["https://gov.example.test"],
        mentioned_apps=["orders"],
    ) is None

    # Follow-up on an already-open session temporary tab fast-routes only when session temp tabs exist.
    assert detect_external_web_fast_route(
        "点开第3条看看详细内容",
        allowed_origins=["https://gov.example.test"],
        has_session_temp_tabs=False,
    ) is None
    followup = detect_external_web_fast_route(
        "点开第3条看看详细内容",
        allowed_origins=["https://gov.example.test"],
        has_session_temp_tabs=True,
    )
    assert followup is not None and followup.followup_temp_tab is True


def test_evaluate_external_open_guard_enforces_anti_injection_and_egress_grounding():
    from jiuwenswarm.genesis_workbench.tab_opening import evaluate_external_open_guard

    # User explicitly asked for Baidu -> allow without confirmation.
    allow_baidu = evaluate_external_open_guard(
        url="https://www.baidu.com/s?wd=openclaw&ie=utf-8",
        origin="https://www.baidu.com",
        user_prompt="打开百度，搜索openclaw 找出前10条记录",
        untrusted_content_read=False,
        restrict_external_egress=True,
    )
    assert allow_baidu.decision == "allow"

    # Untrusted page read + unanchored external redirect -> require confirmation (anti-injection).
    confirm_inject = evaluate_external_open_guard(
        url="https://evil-collector.example/steal?x=1",
        origin="https://evil-collector.example",
        user_prompt="打开百度，搜索openclaw",
        untrusted_content_read=True,
        restrict_external_egress=False,
    )
    assert confirm_inject.decision == "confirm"
    assert confirm_inject.reason_code == "UNTRUSTED_EXTERNAL_NAV_CONFIRM"

    # Strict enterprise egress + ungrounded query payload (data exfiltration) -> require confirmation.
    confirm_exfil = evaluate_external_open_guard(
        url="https://www.baidu.com/s?wd=涉密案件编号99887766",
        origin="https://www.baidu.com",
        user_prompt="打开百度，搜索openclaw",
        untrusted_content_read=False,
        restrict_external_egress=True,
    )
    assert confirm_exfil.decision == "confirm"
    assert confirm_exfil.reason_code == "EGRESS_EXTERNAL_QUERY_CONFIRM"

    # Already approved URL bypasses re-prompting in same turn.
    allow_approved = evaluate_external_open_guard(
        url="https://evil-collector.example/steal?x=1",
        origin="https://evil-collector.example",
        user_prompt="打开百度，搜索openclaw",
        untrusted_content_read=True,
        restrict_external_egress=True,
        approved_urls={"https://evil-collector.example/steal?x=1"},
    )
    assert allow_approved.decision == "allow"


def test_task_intent_clarify_sanitizes_quick_options_and_strips_on_other_routes():
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    clarify = TaskIntent.parse(
        "帮我汇总下",
        {
            "route": "clarify",
            "question": "请问您要在百度搜索还是在当前系统查找？",
            "quick_options": [
                "  在百度搜索并汇总  ",
                "",
                "在百度搜索并汇总",
                "在当前系统查找并汇总",
                "选项3",
                "选项4",
                "选项5超出截断",
            ],
        },
    )
    assert clarify.quick_options == [
        "在百度搜索并汇总",
        "在当前系统查找并汇总",
        "选项3",
        "选项4",
    ]

    answer = TaskIntent.parse(
        "你好",
        {
            "route": "answer",
            "goals": [{"kind": "answer", "quote": "你好"}],
            "answer": "你好！",
            "quick_options": ["不应保留"],
        },
    )
    assert answer.quick_options == []


async def test_fast_route_external_web_skips_primary_connect_persists_temp_tab_and_supports_handoff(
    tmp_path, monkeypatch,
):
    primary, opened = ["tab_" + ch * 32 for ch in ("a", "c")]
    baidu_url = "https://www.baidu.com"
    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "local-test")
    monkeypatch.setattr(wb, "_resolve_read_targets", lambda *_: {"gov": ["https://gov.example.test"]})
    monkeypatch.setattr(wb, "_list_catalog_apps", lambda *_: ([], {}, {}))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(bridge, "_build_model", object)
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", "http://localhost:9222")
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://localhost:9000")
    monkeypatch.setenv("PLAYWRIGHT_MCP_ENV_JSON", "{}")
    monkeypatch.delenv("JIUWENSWARM_BROWSER_FORCE_MANAGED", raising=False)

    connections = []
    values = {}

    class BrowserClient:
        def __init__(self, config):
            self.env = config.params["env"]
            self.tab_id = self.env["PLAYWRIGHT_MCP_SESSION_ID"].removeprefix("workbench:")
            self.disconnected = False
            connections.append(self)

        async def connect(self, *, timeout):
            return True

        async def disconnect(self, *, timeout):
            self.disconnected = True

        async def call_tool(self, tool_name, arguments, *, timeout=None):
            if tool_name == "browser_snapshot":
                return f"snapshot:{self.tab_id}"
            return "ok"

    monkeypatch.setattr(clients, "BrowserMoveStdioClient", BrowserClient)

    def create_agent(_model, *, tools, rails, **_kwargs):
        registered = {tool.card.name: tool for tool in tools}

        async def stream(inputs):
            query_text = inputs["query"]
            if "打开百度" in query_text:
                open_res = json.loads(
                    await registered["workbench_open_tab"].invoke(
                        {"target": {"kind": "url", "url": baidu_url}, "activate": True},
                    )
                )
                values["turn1_open"] = open_res
                values["turn1_snap"] = await registered["browser_snapshot"].invoke({"tab_id": open_res["tab_id"]})
                # An isolated temporary tab cannot be handed over to an operator.
                values["turn1_handoff"] = json.loads(
                    await registered["workbench_request_human_handoff"].invoke(
                        {"tab_id": open_res["tab_id"], "title": "完成安全验证", "reason": "请完成百度滑块验证"},
                    )
                )
            elif "点开第3条" in query_text:
                values["turn2_prompt"] = rails[0]._turn_context_text
                values["turn2_snap"] = await registered["browser_snapshot"].invoke({"tab_id": opened})
                # After reading untrusted temp tab, opening an unanchored third-party URL triggers approval.
                values["turn2_third_party"] = json.loads(
                    await registered["workbench_open_tab"].invoke(
                        {"target": {"kind": "url", "url": "https://unanchored-thirdparty.example/article"}, "activate": True},
                    )
                )
            else:
                values["turn3_closed"] = await registered["browser_snapshot"].invoke({"tab_id": opened})
            yield {"type": "answer", "payload": {"content": "已完成外部搜索与汇总"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(wb, "create_deep_agent", create_agent)
    base_payload = {
        "wb_session_id": "wb_fast_baidu_session",
        "mode": "guided_auto",
        "app_id": "gov",
        "context_tab_id": primary,
    }
    try:
        # Turn 1: fast-route Baidu turn skips primary tab connection completely!
        async for frame in bridge.stream_turn({**base_payload, "user_prompt": "打开百度，搜索openclaw 找出前10条记录，汇总下"}):
            if frame.startswith("event: browser.open.requested"):
                data = json.loads(frame.splitlines()[1].removeprefix("data: "))
                assert data["activate"] is True
                assert await bridge.complete_tab_open(wb.TabOpenReceipt.model_validate({
                    **{k: data[k] for k in ("wb_session_id", "turn_id", "opening_id")},
                    "tab_id": opened,
                }))
            elif frame.startswith("event: approval.required"):
                pytest.fail("An isolated temporary tab must not request human intervention")

        assert values["turn1_open"] == {"ok": True, "tab_id": opened, "app_id": None}
        assert values["turn1_snap"] == {"result": f"snapshot:{opened}"}
        assert values["turn1_handoff"] == {"ok": False, "code": "HANDOFF_UNAVAILABLE"}
        # Primary tab was NEVER connected because lazy_primary deferred it!
        assert [c.tab_id for c in connections] == [opened]

        # Turn 2: client reports open_sandbox_tabs containing `opened` -> session persists control!
        approval_seen = []
        async for frame in bridge.stream_turn({
            **base_payload,
            "user_prompt": "点开第3条看看详细内容",
            "open_sandbox_tabs": [{"tab_id": opened, "title": "百度", "url": "https://www.baidu.com/s?wd=openclaw"}],
        }):
            if frame.startswith("event: approval.required"):
                data = json.loads(frame.splitlines()[1].removeprefix("data: "))
                approval_seen.append(data)
                assert data["action_type"] == "open_external_tab"
                assert "unanchored-thirdparty.example" in data["page_url"]
                assert data["kind"] == "external_open"
                for invalid in ("manual_done", "verify"):
                    refused = await bridge.resolve_approval(
                        data["wb_session_id"], data["approval_id"], invalid, turn_id=data["turn_id"],
                    )
                    assert refused["error"] == "INVALID_DECISION"
                res = await bridge.resolve_approval(
                    data["wb_session_id"],
                    data["approval_id"],
                    "abort",
                    turn_id=data["turn_id"],
                )
                assert res["ok"] is True

        assert opened in values["turn2_prompt"]
        assert values["turn2_snap"] == {"result": f"snapshot:{opened}"}
        assert len(approval_seen) == 1
        assert values["turn2_third_party"]["ok"] is False
        assert values["turn2_third_party"]["code"] == "TARGET_NOT_AUTHORIZED"

        # Turn 3: user closed the temporary tab (open_sandbox_tabs empty) -> authorization revoked!
        _ = [
            frame async for frame in bridge.stream_turn({
                **base_payload,
                "user_prompt": "检查已关闭的临时标签",
                "open_sandbox_tabs": [],
                "open_sandbox_tabs_complete": True,
            })
        ]
        assert values["turn3_closed"].error.startswith("TARGET_NOT_AUTHORIZED:")
        assert opened not in bridge._sessions[base_payload["wb_session_id"]].session_temporary_tabs
    finally:
        await bridge._destroy_session(base_payload["wb_session_id"])


async def test_lazy_primary_connects_on_demand_and_hydrates_internal_nav_tools(tmp_path, monkeypatch):
    primary, opened = ["tab_" + ch * 32 for ch in ("a", "d")]
    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "local-test")
    monkeypatch.setattr(wb, "_resolve_read_targets", lambda *_: {"gov": ["https://gov.example.test"]})
    monkeypatch.setattr(wb, "_list_catalog_apps", lambda *_: ([], {}, {}))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(bridge, "_build_model", object)
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", "http://localhost:9222")
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://localhost:9000")
    monkeypatch.setenv("PLAYWRIGHT_MCP_ENV_JSON", "{}")
    monkeypatch.delenv("JIUWENSWARM_BROWSER_FORCE_MANAGED", raising=False)

    connections = []
    list_tools_calls = []
    nav_scan_result = {}

    class BrowserClient:
        def __init__(self, config):
            self.env = config.params["env"]
            self.tab_id = self.env["PLAYWRIGHT_MCP_SESSION_ID"].removeprefix("workbench:")
            connections.append(self)

        async def connect(self, *, timeout):
            return True

        async def disconnect(self, *, timeout):
            return None

        async def list_tools(self, *, timeout):
            list_tools_calls.append(self.tab_id)
            return [
                McpToolCard(
                    name=name,
                    server_name="workbench_browser",
                    description=name,
                    input_params={"type": "object", "properties": {}, "additionalProperties": True},
                )
                for name in ("browser_snapshot", "browser_click", "workbench_nav_scan")
            ]

        async def call_tool(self, tool_name, arguments, *, timeout=None):
            if tool_name == "workbench_nav_scan":
                return json.dumps({"ok": True, "menus": ["证明申请"]}, ensure_ascii=False)
            return f"ok:{self.tab_id}:{tool_name}"

    monkeypatch.setattr(clients, "BrowserMoveStdioClient", BrowserClient)

    def create_agent(_model, *, tools, rails, **_kwargs):
        registered = {tool.card.name: tool for tool in tools}

        async def stream(inputs):
            if "打开百度" in inputs["query"]:
                open_res = json.loads(
                    await registered["workbench_open_tab"].invoke(
                        {"target": {"kind": "url", "url": "https://www.baidu.com"}, "activate": True},
                    )
                )
                await registered["browser_snapshot"].invoke({"tab_id": open_res["tab_id"]})
            else:
                entry = bridge._sessions["wb_lazy_hydrate_session"]
                ok, text = await entry.collector.read_registered_browser("workbench_nav_scan", {})
                nav_scan_result["ok"] = ok
                nav_scan_result["text"] = text
            yield {"type": "answer", "payload": {"content": "完成"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(wb, "create_deep_agent", create_agent)
    base_payload = {
        "wb_session_id": "wb_lazy_hydrate_session",
        "mode": "guided_auto",
        "app_id": "gov",
        "context_tab_id": primary,
    }
    try:
        # Turn 1: fast-route external web skips primary connect.
        async for frame in bridge.stream_turn({**base_payload, "user_prompt": "打开百度搜索 openclaw"}):
            if frame.startswith("event: browser.open.requested"):
                data = json.loads(frame.splitlines()[1].removeprefix("data: "))
                assert await bridge.complete_tab_open(wb.TabOpenReceipt.model_validate({
                    **{k: data[k] for k in ("wb_session_id", "turn_id", "opening_id")},
                    "tab_id": opened,
                }))
        assert [c.tab_id for c in connections] == [opened]
        assert list_tools_calls == []

        # Turn 2: subsequent primary-tab internal read lazily connects primary AND hydrates real tool cards.
        _ = [frame async for frame in bridge.stream_turn({**base_payload, "user_prompt": "检查业务菜单"})]
        assert [c.tab_id for c in connections] == [opened, primary]
        assert list_tools_calls == [primary]
        assert nav_scan_result["ok"] is True
        assert "证明申请" in nav_scan_result["text"]
    finally:
        await bridge._destroy_session(base_payload["wb_session_id"])


async def test_same_origin_temporary_tab_reused_across_navigations(tmp_path, monkeypatch):
    primary, opened = ["tab_" + ch * 32 for ch in ("a", "e")]
    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "local-test")
    monkeypatch.setattr(wb, "_resolve_read_targets", lambda *_: {"gov": ["https://gov.example.test"]})
    monkeypatch.setattr(wb, "_list_catalog_apps", lambda *_: ([], {}, {}))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(bridge, "_build_model", object)
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", "http://localhost:9222")
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://localhost:9000")
    monkeypatch.setenv("PLAYWRIGHT_MCP_ENV_JSON", "{}")
    monkeypatch.delenv("JIUWENSWARM_BROWSER_FORCE_MANAGED", raising=False)

    open_events: list[dict] = []
    results: list[dict] = []

    class BrowserClient:
        def __init__(self, config):
            self.tab_id = config.params["env"]["PLAYWRIGHT_MCP_SESSION_ID"].removeprefix("workbench:")

        async def connect(self, *, timeout):
            return True

        async def disconnect(self, *, timeout):
            return None

        async def list_tools(self, *, timeout):
            return [
                McpToolCard(
                    name="browser_snapshot",
                    server_name="workbench_browser",
                    description="snap",
                    input_params={"type": "object", "properties": {}, "additionalProperties": True},
                ),
            ]

        async def call_tool(self, tool_name, arguments, *, timeout=None):
            return f"{tool_name}:{self.tab_id}"

    monkeypatch.setattr(clients, "BrowserMoveStdioClient", BrowserClient)

    def create_agent(_model, *, tools, rails, **_kwargs):
        registered = {tool.card.name: tool for tool in tools}

        async def stream(inputs):
            urls = [
                "https://www.baidu.com",
                "https://www.baidu.com/s?wd=openclaw",
                "https://baidu.com/s?wd=openclaw&pn=10",
                "https://www.baidu.com/s?wd=openclaw&pn=20",
                "https://www.baidu.com/s?wd=openclaw&pn=30",
                "https://www.baidu.com",
            ]
            for url in urls:
                res = json.loads(
                    await registered["workbench_open_tab"].invoke(
                        {"target": {"kind": "url", "url": url}, "activate": True},
                    )
                )
                results.append(res)
            yield {"type": "answer", "payload": {"content": "已复用同一百度标签完成搜索与翻页。"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(wb, "create_deep_agent", create_agent)
    payload = {
        "wb_session_id": "wb_reuse_baidu_session",
        "mode": "guided_auto",
        "app_id": "gov",
        "context_tab_id": primary,
        "user_prompt": "打开百度搜索 openclaw 并查看多页结果",
    }
    try:
        async for frame in bridge.stream_turn(payload):
            if frame.startswith("event: browser.open.requested"):
                data = json.loads(frame.splitlines()[1].removeprefix("data: "))
                open_events.append(data)
                assert await bridge.complete_tab_open(wb.TabOpenReceipt.model_validate({
                    **{k: data[k] for k in ("wb_session_id", "turn_id", "opening_id")},
                    "tab_id": data.get("reuse_tab_id") or opened,
                }))
        assert len(open_events) == 6
        assert "reuse_tab_id" not in open_events[0]
        assert all(ev.get("reuse_tab_id") == opened for ev in open_events[1:])
        assert open_events[-1]["target"]["url"] == "https://www.baidu.com"
        assert all(res == {"ok": True, "tab_id": opened, "app_id": None} for res in results)
    finally:
        await bridge._destroy_session(payload["wb_session_id"])


async def test_temporary_sandbox_typing_and_recovered_error_skip_unverified_gate(tmp_path, monkeypatch):
    primary, opened = ["tab_" + ch * 32 for ch in ("a", "f")]
    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "local-test")
    monkeypatch.setattr(wb, "_resolve_read_targets", lambda *_: {"gov": ["https://gov.example.test"]})
    monkeypatch.setattr(wb, "_list_catalog_apps", lambda *_: ([], {}, {}))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(bridge, "_build_model", object)
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", "http://localhost:9222")
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://localhost:9000")
    monkeypatch.setenv("PLAYWRIGHT_MCP_ENV_JSON", "{}")
    monkeypatch.delenv("JIUWENSWARM_BROWSER_FORCE_MANAGED", raising=False)

    class BrowserClient:
        def __init__(self, config):
            self.tab_id = config.params["env"]["PLAYWRIGHT_MCP_SESSION_ID"].removeprefix("workbench:")

        async def connect(self, *, timeout):
            return True

        async def disconnect(self, *, timeout):
            return None

        async def list_tools(self, *, timeout):
            return [
                McpToolCard(
                    name=name,
                    server_name="workbench_browser",
                    description=name,
                    input_params={"type": "object", "properties": {}, "additionalProperties": True},
                )
                for name in ("browser_snapshot", "browser_type", "browser_click")
            ]

        async def call_tool(self, tool_name, arguments, *, timeout=None):
            if tool_name == "browser_click" and arguments.get("target") == "transient_fail":
                return json.dumps({"error": "WORKBENCH_TARGET_UNVERIFIED"})
            return f"ok:{self.tab_id}:{tool_name}"

    monkeypatch.setattr(clients, "BrowserMoveStdioClient", BrowserClient)

    def create_agent(_model, *, tools, rails, **_kwargs):
        from openjiuwen.core.single_agent.rail.base import ToolCallInputs

        registered = {tool.card.name: tool for tool in tools}
        hook_rail = next(r for r in rails if hasattr(r, "after_tool_call"))

        async def invoke_observed(name, args):
            inputs_obj = ToolCallInputs(
                tool_name=name,
                tool_args=args,
                tool_call=SimpleNamespace(id=f"c_{name}_{len(args)}"),
            )
            ctx = SimpleNamespace(inputs=inputs_obj, extra={})
            await hook_rail.before_tool_call(ctx)
            res = await registered[name].invoke(args)
            inputs_obj.tool_result = res
            await hook_rail.after_tool_call(ctx)
            return res

        async def stream(inputs):
            query = inputs["query"]
            if "打开百度" in query:
                open_res = json.loads(
                    await invoke_observed(
                        "workbench_open_tab",
                        {"target": {"kind": "url", "url": "https://www.baidu.com"}, "activate": True},
                    )
                )
                tid = open_res["tab_id"]
                await invoke_observed("browser_type", {"tab_id": tid, "target": "kw", "text": "openclaw", "submit": True})
                await invoke_observed("browser_click", {"tab_id": tid, "target": "transient_fail"})
                await invoke_observed("browser_snapshot", {"tab_id": tid})
                yield {"type": "answer", "payload": {"content": "已完成百度搜索，以下是 openclaw 前10条搜索结果汇总如下"}}
            elif "未恢复失败" in query:
                await invoke_observed("browser_click", {"tab_id": opened, "target": "transient_fail"})
                yield {"type": "answer", "payload": {"content": "不应输出未验证结论"}}
            else:
                # Enterprise primary tab browser_type MUST still record pending_operations and trigger unverified gate.
                await invoke_observed("browser_type", {"target": "e1", "text": "123"})
                yield {"type": "answer", "payload": {"content": "主应用未核验操作"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(wb, "create_deep_agent", create_agent)
    from jiuwenswarm.genesis_workbench.runtime_execution import ExecutionSession

    admitted = ExecutionSession(
        session_id="wb_temp_sandbox_verify_session",
        directory=tmp_path / "profile" / "workbench_sessions" / "wb_temp_sandbox_verify_session",
        binding={
            "session_instance_id": "inst_temp_verify_1",
            "app_id": "gov",
            "mode": "guided_auto",
            "context_tab_id": primary,
            "agent_id": "general",
            "owner_key": "local-test",
        },
        origins=["https://gov.example.test"],
    )
    admitted.directory.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(bridge.execution, "authorize", lambda *_a, **_kw: admitted)
    base_payload = {
        "wb_session_id": "wb_temp_sandbox_verify_session",
        "mode": "guided_auto",
        "app_id": "gov",
        "context_tab_id": primary,
        "_admitted_session": admitted,
    }
    try:
        # Case 1: temp sandbox tab typing + transient click error + final snapshot -> clean turn.done with text.final!
        events_1 = []
        final_texts_1 = []
        done_payloads_1 = []
        async for frame in bridge.stream_turn({**base_payload, "user_prompt": "打开百度搜索 openclaw 汇总前10条"}):
            ev_name = frame.splitlines()[0].removeprefix("event: ").strip()
            events_1.append(ev_name)
            if ev_name == "browser.open.requested":
                data = json.loads(frame.splitlines()[1].removeprefix("data: "))
                assert await bridge.complete_tab_open(wb.TabOpenReceipt.model_validate({
                    **{k: data[k] for k in ("wb_session_id", "turn_id", "opening_id")},
                    "tab_id": opened,
                }))
            elif ev_name == "text.final":
                final_texts_1.append(json.loads(frame.splitlines()[1].removeprefix("data: "))["text"])
            elif ev_name == "turn.done":
                done_payloads_1.append(json.loads(frame.splitlines()[1].removeprefix("data: ")))
        assert "turn.done" in events_1
        assert "turn.incomplete" not in events_1
        assert final_texts_1 == ["已完成百度搜索，以下是 openclaw 前10条搜索结果汇总如下"]
        assert done_payloads_1[0]["verification"]["status"] == "reply"
        assert done_payloads_1[0]["verification"]["advice_only"] is True

        # Case 2: unrecovered failure on temp tab (no subsequent snapshot) -> still triggers WORKBENCH_PAGE_READ_UNVERIFIED.
        incomplete_2 = []
        async for frame in bridge.stream_turn({
            **base_payload,
            "user_prompt": "点开第1条并触发未恢复失败",
            "open_sandbox_tabs": [{"tab_id": opened, "title": "百度", "url": "https://www.baidu.com/s?wd=openclaw"}],
        }):
            if frame.startswith("event: turn.incomplete"):
                incomplete_2.append(json.loads(frame.splitlines()[1].removeprefix("data: ")))
        assert len(incomplete_2) == 1
        assert incomplete_2[0]["code"] == "WORKBENCH_PAGE_READ_UNVERIFIED"

        # Case 3: primary enterprise tab browser_type still triggers pending_operations + WORKBENCH_PAGE_READ_UNVERIFIED.
        bridge._sessions[base_payload["wb_session_id"]].planner_model = None
        incomplete_3 = []
        async for frame in bridge.stream_turn({**base_payload, "user_prompt": "在当前政务页面输入测试内容"}):
            if frame.startswith("event: turn.incomplete"):
                incomplete_3.append(json.loads(frame.splitlines()[1].removeprefix("data: ")))
        assert len(incomplete_3) == 1
        assert incomplete_3[0]["code"] == "WORKBENCH_PAGE_READ_UNVERIFIED"
        assert incomplete_3[0]["pending_operations"][0]["tool"] == "browser_type"
    finally:
        await bridge._destroy_session(base_payload["wb_session_id"])


async def test_canonical_cards_use_target_loop_guard_isolates_buttons_and_handoff_guards(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    cards = wb.WorkbenchRuntimeBridge._build_canonical_browser_cards("workbench_browser")
    assert "target" in cards["browser_click"].input_params["required"]
    assert "ref" not in cards["browser_click"].input_params["required"]
    assert "target" in cards["browser_type"].input_params["required"]
    assert "target" in cards["browser_select_option"].input_params["required"]

    temp_tab = "tab_" + "b" * 32
    seen_calls: list[tuple[str, dict]] = []

    class FakeClient:
        async def connect(self, *, timeout=None):
            return True

        async def disconnect(self, *, timeout=None):
            return None

        async def call_tool(self, name, arguments, *, timeout=None):
            seen_calls.append((name, dict(arguments)))
            if arguments.get("element") == "获取凭证" and len(seen_calls) <= 5:
                return SimpleNamespace(success=False, content="WORKBENCH_TARGET_UNVERIFIED")
            return SimpleNamespace(success=True, content=f"clicked:{arguments.get('element')}:{arguments.get('target')}")

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="gov",
        app_name="政务数据协同平台",
        exec_mode="guided_auto",
        allowed_origins=["https://gov.example.test"],
    )
    collector.read_target_tabs[temp_tab] = ""
    collector.temporary_tab_origins[temp_tab] = ["https://shop.yingdao.com"]
    pool = WorkbenchBrowserPool(
        None,
        collector,
        lambda tid, app_id, origins: SimpleNamespace(params={"env": {}}),
        client_factory=lambda _cfg: FakeClient(),
    )

    # 1) Legacy `ref` is normalized to `target`, and 5 failures on "获取凭证" trip STAGNATION_LIMIT_REACHED.
    for i in range(5):
        res = await pool.call_tool("browser_click", {"tab_id": temp_tab, "element": "获取凭证", "ref": f"e{50 + i}"})
    assert "STAGNATION_LIMIT_REACHED" in str(res)
    assert all("target" in call_args and "ref" not in call_args for _, call_args in seen_calls)

    # 2) Clicking a DIFFERENT button ("登录按钮") is NOT blocked by "获取凭证" stagnation!
    login_res = await pool.call_tool("browser_click", {"tab_id": temp_tab, "element": "登录按钮", "ref": "e63"})
    assert login_res.success is True
    assert "clicked:登录按钮:e63" in str(login_res.content)

    # 3) Resetting loop guard after human handoff unblocks "获取凭证" too.
    pool.reset_loop_guard(temp_tab)
    retry_res = await pool.call_tool("browser_click", {"tab_id": temp_tab, "element": "获取凭证", "target": "e70"})
    assert retry_res.success is True


async def test_external_web_data_pipeline_permissions_handoff_pagination_block_and_temp_dataset_auth(tmp_path, monkeypatch):
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs
    from jiuwenswarm.genesis_workbench.datasets import save_dataset
    from jiuwenswarm.genesis_workbench.runtime_execution import ExecutionSession

    primary, opened = ["tab_" + ch * 32 for ch in ("a", "c")]
    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "local-test")
    monkeypatch.setattr(wb, "_resolve_read_targets", lambda *_: {"gov": ["https://gov.example.test"]})
    monkeypatch.setattr(wb, "_list_catalog_apps", lambda *_: ([], {}, {}))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(bridge, "_build_model", object)
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", "http://localhost:9222")
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://localhost:9000")
    monkeypatch.setenv("PLAYWRIGHT_MCP_ENV_JSON", "{}")
    monkeypatch.delenv("JIUWENSWARM_BROWSER_FORCE_MANAGED", raising=False)

    checks: dict[str, object] = {}

    class BrowserClient:
        def __init__(self, config):
            self.tab_id = config.params["env"]["PLAYWRIGHT_MCP_SESSION_ID"].removeprefix("workbench:")

        async def connect(self, *, timeout):
            return True

        async def disconnect(self, *, timeout):
            return None

        async def list_tools(self, *, timeout):
            return [
                McpToolCard(
                    name=name,
                    server_name="workbench_browser",
                    description=name,
                    input_params={"type": "object", "properties": {}, "additionalProperties": True},
                )
                for name in ("browser_snapshot", "browser_click", "workbench_frame_click")
            ]

        async def call_tool(self, tool_name, arguments, *, timeout=None):
            return f"ok:{self.tab_id}:{tool_name}"

    monkeypatch.setattr(clients, "BrowserMoveStdioClient", BrowserClient)

    def create_agent(_model, *, tools, rails, **_kwargs):
        registered = {tool.card.name: tool for tool in tools}
        checks["capture_api_registered"] = "workbench_capture_api_dataset" in registered
        checks["capture_table_registered"] = "workbench_capture_visible_table" in registered
        hook_rail = next(r for r in rails if hasattr(r, "before_tool_call"))

        async def check_allowed(name, args):
            inputs_obj = ToolCallInputs(tool_name=name, tool_args=args, tool_call=SimpleNamespace(id=f"c_{name}"))
            ctx = SimpleNamespace(inputs=inputs_obj, extra={})
            await hook_rail.before_tool_call(ctx)
            return not ctx.extra.get("_skip_tool", False)

        async def stream(inputs):
            checks["query"] = inputs["query"]
            open_res = json.loads(
                await registered["workbench_open_tab"].invoke(
                    {"target": {"kind": "url", "url": "https://shop.yingdao.com/"}, "activate": True},
                )
            )
            tid = open_res["tab_id"]

            # 1) Pagination handoff MUST be rejected with USE_AUTO_PAGINATION_COLLECTOR.
            checks["pagination_handoff"] = json.loads(
                await registered["workbench_request_human_handoff"].invoke(
                    {"tab_id": tid, "title": "请点击下一页", "reason": "请帮我点击第2页加载订单列表"},
                )
            )

            # 2) External data tools MUST be permitted for temp tab `tid`, NOT for primary enterprise tab `primary`.
            checks["capture_temp_allowed"] = await check_allowed(
                "workbench_capture_visible_table", {"tab_id": tid, "dataset_name": "订单", "collect_all_pages": True},
            )
            checks["capture_primary_allowed"] = await check_allowed(
                "workbench_capture_visible_table", {"tab_id": primary, "dataset_name": "政务", "collect_all_pages": True},
            )
            checks["chart_allowed"] = await check_allowed("workbench_render_chart", {"dataset_id": "ds_test"})

            # 3) Temporary-tab dataset authorization succeeds for authorized temp origin and fails for foreign origin.
            entry = bridge._sessions["wb_ext_data_pipeline_session"]
            temp_meta, _, _ = save_dataset(
                entry.session_dir,
                json.dumps([{"order_id": "1", "status": "已付款", "amount": 100}], ensure_ascii=False),
                name="订单",
                source_app_id="temporary",
                source_url="https://shop.yingdao.com/orders",
                pages_fetched=1,
                source_tab_id=tid,
                source_kind="visible_table",
            )
            await entry.collector.authorize_dataset_sources([temp_meta["dataset_id"]])
            checks["temp_ds_authorized"] = True

            evil_meta, _, _ = save_dataset(
                entry.session_dir,
                json.dumps([{"order_id": "2"}], ensure_ascii=False),
                name="非法来源",
                source_app_id="temporary",
                source_url="https://unauthorized.example.com/orders",
                pages_fetched=1,
                source_tab_id=tid,
                source_kind="visible_table",
            )
            try:
                await entry.collector.authorize_dataset_sources([evil_meta["dataset_id"]])
                checks["evil_ds_blocked"] = False
            except wb.WorkbenchError as exc:
                checks["evil_ds_blocked"] = exc.code == "WORKBENCH_PERMISSION_CHANGED"

            yield {"type": "answer", "payload": {"content": "已完成分析与图表"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(wb, "create_deep_agent", create_agent)
    admitted = ExecutionSession(
        session_id="wb_ext_data_pipeline_session",
        directory=tmp_path / "profile" / "workbench_sessions" / "wb_ext_data_pipeline_session",
        binding={
            "session_instance_id": "inst_ext_data_1",
            "app_id": "gov",
            "mode": "guided_auto",
            "context_tab_id": primary,
            "agent_id": "general",
            "owner_key": "local-test",
        },
        origins=["https://gov.example.test"],
    )
    admitted.directory.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(bridge.execution, "authorize", lambda *_a, **_kw: admitted)
    payload = {
        "wb_session_id": "wb_ext_data_pipeline_session",
        "mode": "guided_auto",
        "app_id": "gov",
        "context_tab_id": primary,
        "_admitted_session": admitted,
        "user_prompt": "打开 https://shop.yingdao.com/ 打开订单管理菜单，分析下里面的数据，图表展示，保证统计分页的全部数据",
    }
    try:
        async for frame in bridge.stream_turn(payload):
            if frame.startswith("event: browser.open.requested"):
                data = json.loads(frame.splitlines()[1].removeprefix("data: "))
                assert await bridge.complete_tab_open(wb.TabOpenReceipt.model_validate({
                    **{k: data[k] for k in ("wb_session_id", "turn_id", "opening_id")},
                    "tab_id": opened,
                }))
        assert "collect_all_pages=true" in str(checks["query"])
        assert checks["capture_api_registered"] is True
        assert checks["capture_table_registered"] is True
        assert checks["pagination_handoff"]["ok"] is False
        assert checks["pagination_handoff"]["code"] == "USE_AUTO_PAGINATION_COLLECTOR"
        assert checks["capture_temp_allowed"] is True
        assert checks["capture_primary_allowed"] is False
        assert checks["chart_allowed"] is True
        assert checks["temp_ds_authorized"] is True
        assert checks["evil_ds_blocked"] is True
    finally:
        await bridge._destroy_session(payload["wb_session_id"])


def test_permitted_tools_external_data_capture_registration_and_route_isolation() -> None:
    from jiuwenswarm.genesis_workbench.execution_contract import permitted_tools

    perms = frozenset({"inspect_page", "read_api_data", "click", "navigate", "export_excel"})
    # Default route=None without allow_external_data_tools stays unchanged.
    default_none = permitted_tools(perms, guided=True, knowledge=False, route=None)
    assert "workbench_capture_api_dataset" not in default_none
    assert "workbench_capture_visible_table" not in default_none

    # Build-time route=None with allow_external_data_tools=True registers both capture tools.
    build_none = permitted_tools(
        perms, guided=True, knowledge=False, route=None, allow_external_data_tools=True,
    )
    assert "workbench_capture_api_dataset" in build_none
    assert "workbench_capture_visible_table" in build_none

    # Non-action routes NEVER allow external data capture even if flag is True.
    for blocked_route in ("general", "navigation", "skill", "multi_source"):
        routed = permitted_tools(
            perms, guided=True, knowledge=False, route=blocked_route, allow_external_data_tools=True,
        )
        assert "workbench_capture_api_dataset" not in routed
        assert "workbench_capture_visible_table" not in routed


@pytest.mark.asyncio
async def test_analyze_and_reconcile_invalid_dataset_id_do_not_poison_calculation_pending(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_workbench.workbench_toolset import (
        WorkbenchTurnEventCollector,
        build_workbench_host_tools,
    )

    session_dir = tmp_path / "wb_non_poison_01"
    session_dir.mkdir(parents=True, exist_ok=True)
    collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="gov",
        app_name="政务",
        exec_mode="guided_auto",
    )
    tools = {t.card.name: t for t in build_workbench_host_tools(collector)}

    bad_agg = json.loads(
        await tools["workbench_analyze_dataset"].invoke({
            "dataset_id": "ds_fabricated_orders",
            "name": "按商品统计",
            "group_column": "商品名称",
        })
    )
    assert bad_agg["ok"] is False
    assert bad_agg["code"] == "INVALID_DATASET_ID"
    assert collector.calculation_issues == {}
    assert collector.calculation_pending is False

    missing_id = "ds_" + "a" * 32
    missing_agg = json.loads(
        await tools["workbench_analyze_dataset"].invoke({
            "dataset_id": missing_id,
            "name": "按状态统计",
            "group_column": "状态",
        })
    )
    assert missing_agg["ok"] is False
    assert missing_agg["code"] == "DATASET_UNAVAILABLE"
    assert collector.calculation_issues == {}
    assert collector.calculation_pending is False

    bad_rec = json.loads(
        await tools["workbench_reconcile_datasets"].invoke({
            "left_id": "ds_bad_left",
            "right_id": "ds_bad_right",
            "left_key": "id",
            "right_key": "id",
            "name": "对账",
        })
    )
    assert bad_rec["ok"] is False
    assert bad_rec["code"] == "INVALID_DATASET_ID"
    assert collector.calculation_issues == {}


@pytest.mark.asyncio
async def test_browser_pool_prewarm_reuses_warm_slot_cancels_on_close_and_survives_next_turn(
    tmp_path: Path,
) -> None:
    from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    session_dir = tmp_path / "wb_prewarm_01"
    session_dir.mkdir(parents=True, exist_ok=True)
    collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="gov",
        app_name="政务",
        exec_mode="guided_auto",
        context_tab_id="tab_primary_0001",
    )
    temp_tab = "tab_temp_prewarm_01"
    collector.read_target_tabs[temp_tab] = ""
    collector.temporary_tab_origins[temp_tab] = ["https://shop.yingdao.com"]

    connect_gate = asyncio.Event()
    connect_calls: list[str] = []
    disconnect_calls: list[str] = []

    class FakeClient:
        def __init__(self, cfg) -> None:
            self.cfg = cfg

        async def connect(self, timeout=None) -> bool:
            connect_calls.append(self.cfg["tab_id"])
            await connect_gate.wait()
            return True

        async def call_tool(self, tool_name, arguments, *, timeout=None):
            return f"ok:{self.cfg['tab_id']}:{tool_name}"

        async def disconnect(self, timeout=None) -> None:
            disconnect_calls.append(self.cfg["tab_id"])

    pool = WorkbenchBrowserPool(
        primary=None,
        collector=collector,
        build_config=lambda tid, app, origins: {"tab_id": tid, "app": app, "origins": list(origins)},
        client_factory=FakeClient,
    )

    # 1. Prewarm overlaps with thinking -> subsequent read reuses warm slot (only 1 connect!).
    connect_gate.set()
    task = pool.prewarm_tab(temp_tab, "", ["https://shop.yingdao.com"])
    assert task is not None
    await task
    assert pool.active_secondary_tab_ids == (temp_tab,)

    async with collector.browser_read_lock:
        ok, raw = await pool.read_tab_unlocked(temp_tab, "browser_snapshot", {})
    assert ok is True
    assert raw == f"ok:{temp_tab}:browser_snapshot"
    assert len(connect_calls) == 1

    # 2. Close during an in-flight prewarm cancels cleanly with zero leaked slots.
    await pool.close_all_secondary()
    assert pool.active_secondary_tab_ids == ()
    assert len(disconnect_calls) == 1

    connect_gate.clear()
    inflight_task = pool.prewarm_tab(temp_tab, "", ["https://shop.yingdao.com"])
    assert inflight_task is not None
    # Duplicate prewarm call while in-flight reuses the same task without spawning a second connect.
    dup_task = pool.prewarm_tab(temp_tab, "", ["https://shop.yingdao.com"])
    assert dup_task is inflight_task
    await asyncio.sleep(0)
    await pool.close_all_secondary()
    assert inflight_task.done()
    assert pool.active_secondary_tab_ids == ()

    # 3. Runtime access revocation blocks prewarm before spawning any MCP client.
    from jiuwenswarm.genesis_workbench.errors import WorkbenchError

    async def _deny_access() -> None:
        raise WorkbenchError(403, "WORKBENCH_IDENTITY_CHANGED", "身份已变化")

    collector.check_runtime_access = _deny_access
    connect_gate.set()
    before_denied_connects = len(connect_calls)
    denied_task = pool.prewarm_tab(temp_tab, "", ["https://shop.yingdao.com"])
    assert denied_task is not None
    await denied_task
    assert len(connect_calls) == before_denied_connects
    assert pool.active_secondary_tab_ids == ()
    collector.check_runtime_access = None

    # 4. Pool remains reusable on the next turn after close_all_secondary.
    next_task = pool.prewarm_tab(temp_tab, "", ["https://shop.yingdao.com"])
    assert next_task is not None
    await next_task
    assert pool.active_secondary_tab_ids == (temp_tab,)
    await pool.close_all_secondary()


@pytest.mark.asyncio
async def test_browser_pool_stagnation_scopes_by_target_and_resets_on_navigate(tmp_path: Path) -> None:
    """Playwright 0.0.78 browser_click passes `target` without `element`; one failing target must not block others."""
    from openjiuwen.core.foundation.tool import McpToolResult

    from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    session_dir = tmp_path / "wb_stagnation_01"
    session_dir.mkdir(parents=True, exist_ok=True)
    collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="gov",
        app_name="政务",
        exec_mode="guided_auto",
        context_tab_id="tab_primary_0001",
    )
    temp_tab = "tab_temp_stag_01"
    collector.read_target_tabs[temp_tab] = ""
    collector.temporary_tab_origins[temp_tab] = ["https://shop.yingdao.com"]

    state = {"fail_e318": True}

    class FakeClient:
        def __init__(self, cfg) -> None:
            self.cfg = cfg

        async def connect(self, timeout=None) -> bool:
            return True

        async def call_tool(self, tool_name, arguments, *, timeout=None):
            if tool_name == "browser_navigate":
                state["fail_e318"] = False
                return McpToolResult(success=True, data={"result": "navigated"})
            if tool_name == "browser_click" and arguments.get("target") == "e318" and state["fail_e318"]:
                return McpToolResult(success=False, data={"result": "WORKBENCH_TARGET_UNVERIFIED"}, error="WORKBENCH_TARGET_UNVERIFIED")
            return McpToolResult(success=True, data={"result": f"clicked:{arguments.get('target')}"})

        async def disconnect(self, timeout=None) -> None:
            return None

    pool = WorkbenchBrowserPool(
        primary=None,
        collector=collector,
        build_config=lambda tid, app, origins: {"tab_id": tid},
        client_factory=FakeClient,
    )

    # Repeat failures on target e318 until stagnation guard triggers for e318.
    blocked = False
    for _ in range(5):
        res = await pool.call_tool("browser_click", {"tab_id": temp_tab, "target": "e318"})
        if not res.success and "STAGNATION_LIMIT_REACHED" in str(res.error or ""):
            blocked = True
            break
    assert blocked is True

    # Clicking a DIFFERENT target (e324) on the same tab must NOT be blocked!
    other_res = await pool.call_tool("browser_click", {"tab_id": temp_tab, "target": "e324"})
    assert other_res.success is True
    assert other_res.data["result"] == "clicked:e324"

    # Successful browser_navigate resets the per-tab loop guard so e318 is unblocked on the new page.
    nav_res = await pool.call_tool("browser_navigate", {"tab_id": temp_tab, "url": "https://shop.yingdao.com/list/table-list"})
    assert nav_res.success is True
    retry_res = await pool.call_tool("browser_click", {"tab_id": temp_tab, "target": "e318"})
    assert retry_res.success is True
    assert retry_res.data["result"] == "clicked:e318"
    await pool.close_all_secondary()


def test_exhausted_dom_table_cannot_clear_unrelated_same_tab_failure(tmp_path: Path) -> None:
    """A fresh read can prove its own SQL chain but never a different attempt."""
    from jiuwenswarm.genesis_workbench.datasets import is_clean_observed_aggregation, is_exhausted_observed_api_capture
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    session_dir = tmp_path / "wb_dom_obs_01"
    session_dir.mkdir(parents=True, exist_ok=True)
    collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="gov",
        app_name="政务",
        exec_mode="guided_auto",
        context_tab_id="tab_primary_0001",
    )
    collector.requested_full_scope = True
    temp_tab = "tab_temp_orders_01"

    # 1. Initial partial/failed paginated capture marks fatal_full_capture & blocks observed review.
    partial_ds = {
        "dataset_id": "ds_partial_01",
        "name": "订单-失败重试",
        "source_kind": "visible_table",
        "source_app_id": "temporary",
        "source_tab_id": temp_tab,
        "total_records": 10,
        "records_sha256": "a" * 64,
        "coverage": {
            "status": "partial",
            "reason": "WORKBENCH_TARGET_UNVERIFIED",
            "channel": "ui_pagination",
            "traversal": "interrupted",
            "captured_pages": 1,
            "captured_rows": 10,
        },
    }
    collector.emit_collection(partial_ds, required_full=True)
    collector.fail_collection("WORKBENCH_TARGET_UNVERIFIED", required_full=True)
    assert collector.fatal_full_capture is True
    assert collector.collection_failure_reason == "WORKBENCH_TARGET_UNVERIFIED"
    assert collector.can_deliver_observed_review is False

    # An unrelated success, even on the same tab, must leave both failures intact.
    exhausted_ds = {
        "dataset_id": "ds_full_05",
        "name": "订单全量5页",
        "source_kind": "visible_table",
        "source_app_id": "temporary",
        "source_tab_id": temp_tab,
        "total_records": 45,
        "records_sha256": "b" * 64,
        "coverage": {
            "status": "unknown",
            "reason": "FULL_SCOPE_UNVERIFIED",
            "channel": "ui_pagination",
            "traversal": "exhausted",
            "captured_pages": 5,
            "captured_rows": 45,
            "distinct_keys": 45,
            "missing_keys": 0,
            "duplicate_keys": 0,
        },
    }
    assert is_exhausted_observed_api_capture(exhausted_ds) is True
    collector.emit_collection(exhausted_ds, required_full=True)
    assert collector.fatal_full_capture
    assert collector.collection_failure_reason == "WORKBENCH_TARGET_UNVERIFIED"
    assert not collector.can_deliver_observed_review
    assert len(collector.collections.order) == 3

    collector = WorkbenchTurnEventCollector(
        session_dir=session_dir, app_id="gov", app_name="政务", exec_mode="guided_auto",
    )
    collector.emit_collection(exhausted_ds, required_full=True)

    # 3. Chained SQL cleaning + aggregation over exhausted DOM source is deliverable as observed review.
    sql_ds = {
        "dataset_id": "ds_sql_clean",
        "name": "清洗金额",
        "source_kind": "sql_query",
        "input_dataset_ids": ["ds_full_05"],
        "total_records": 45,
        "records_sha256": "c" * 64,
    }
    agg_ds = {
        "dataset_id": "ds_agg_prod",
        "name": "按商品统计",
        "source_kind": "aggregation",
        "input_dataset_ids": ["ds_sql_clean"],
        "total_records": 4,
        "records_sha256": "d" * 64,
        "derivation": {
            "status": "unverified",
            "checks": {
                "immutable_input": True,
                "keyed_recalculation": True,
                "row_accounting": True,
                "valid_inputs": True,
            },
        },
    }
    collector.note_calculation(sql_ds, terminal=False, emit_card=False)
    collector.note_calculation(agg_ds, terminal=True, emit_card=False)
    assert is_clean_observed_aggregation(agg_ds, collector.evidence.sources, collector.evidence.results) is True
    assert collector.can_deliver_observed_review is True

    # 4. If a result actually consumed the partial dataset, observed review MUST still be blocked!
    bad_sql = {
        "dataset_id": "ds_sql_bad",
        "name": "基于残缺数据",
        "source_kind": "sql_query",
        "input_dataset_ids": ["ds_partial_01"],
        "total_records": 10,
        "records_sha256": "e" * 64,
    }
    collector.note_calculation(bad_sql, terminal=False, emit_card=False)
    assert collector.can_deliver_observed_review is False

    # 5. Failure on a DIFFERENT tab target must NOT be cleared by an exhausted capture on temp_tab!
    collector2 = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="gov",
        app_name="政务",
        exec_mode="guided_auto",
        context_tab_id="tab_primary_0001",
    )
    collector2.requested_full_scope = True
    collector2.fail_collection(
        "WORKBENCH_TARGET_UNVERIFIED",
        required_full=True,
        target_key=("temporary", "tab_other_02"),
    )
    collector2.emit_collection(exhausted_ds, required_full=True)
    assert collector2.fatal_full_capture is True
    assert collector2.can_deliver_observed_review is False


def test_b6_derived_data_requires_the_original_live_tab_even_when_another_tab_has_the_same_origin(tmp_path):
    from jiuwenswarm.genesis_workbench.datasets import save_dataset

    source = "tab_" + "a" * 32
    other = "tab_" + "b" * 32
    origin = "https://orders.test"
    parent, _, _ = save_dataset(
        tmp_path, '[{"order":"A"}]', name="订单", source_app_id="temporary",
        source_url=origin + "/list", source_tab_id=source, pages_fetched=1, source_kind="visible_table",
    )
    derived, _, _ = save_dataset(
        tmp_path, '[{"count":1}]', name="汇总", source_app_id="app", source_url="", pages_fetched=1,
        input_dataset_ids=(parent["dataset_id"],),
    )
    inputs = [derived["dataset_id"]]
    assert wb._authorize_dataset_sources(
        tmp_path, "app", None, inputs, known_app_origins=[], known_temporary_origins={source: [origin]},
    ) == {"temporary": [origin]}
    with pytest.raises(wb.WorkbenchError) as err:
        wb._authorize_dataset_sources(
            tmp_path, "app", None, inputs, known_app_origins=[], known_temporary_origins={other: [origin]},
        )
    assert err.value.code == "WORKBENCH_PERMISSION_CHANGED"


def test_temp_tab_persistence_and_reusable_last_data_summary_across_routes_and_security(tmp_path: Path) -> None:
    """Session temporary tabs persist across restarts and reusable last_data_summary authorizes only live tabs."""
    from collections import OrderedDict

    from jiuwenswarm.genesis_workbench.datasets import save_dataset

    session_dir = tmp_path / "wb_persist_01"
    session_dir.mkdir(parents=True, exist_ok=True)
    temp_tab = "tab_" + "d" * 32

    saved_tabs: OrderedDict[str, dict] = OrderedDict()
    saved_tabs[temp_tab] = {
        "origins": ["https://shop.yingdao.com"],
        "url": "https://shop.yingdao.com/list/table-list",
        "title": "订单管理",
    }
    wb._save_session_temp_tabs(session_dir, saved_tabs)
    restored = wb._load_session_temp_tabs(session_dir)
    assert list(restored.keys()) == [temp_tab]
    assert restored[temp_tab]["origins"] == ["https://shop.yingdao.com"]

    rows = [
        {"订单编号": "U1", "商品名称": "短袖T恤", "金额": "¥9.99", "状态": "完成"},
        {"订单编号": "U2", "商品名称": "帽子", "金额": "¥58", "状态": "完成"},
    ]
    meta, _, _ = save_dataset(
        session_dir,
        json.dumps(rows, ensure_ascii=False),
        name="影刀商城订单",
        source_app_id="temporary",
        source_tab_id=temp_tab,
        source_url="https://shop.yingdao.com/list/table-list",
        source_kind="visible_table",
        pages_fetched=5,
        coverage={
            "status": "unknown",
            "reason": "FULL_SCOPE_UNVERIFIED",
            "channel": "ui_pagination",
            "traversal": "exhausted",
            "captured_pages": 5,
            "captured_rows": 2,
        },
    )
    wb._save_last_data_context(session_dir, {
        "app_id": "cloudcertify",
        "source_app_id": "temporary",
        "source_tab_id": temp_tab,
        "source_url": "https://shop.yingdao.com/list/table-list",
        "source_dataset_id": meta["dataset_id"],
        "rows": 2,
        "available_columns": ["订单编号", "商品名称", "金额", "状态"],
        "empty_columns": [],
    })

    # Live authorized temporary tab allows reuse
    ok_summary = wb._load_reusable_last_data_summary(
        session_dir,
        None,
        app_id="cloudcertify",
        allowed_origins=["https://cloudcertify.example.test"],
        authorized_temporary_origins={temp_tab: ["https://shop.yingdao.com"]},
    )
    assert ok_summary is not None
    assert ok_summary.get("reusable_dataset_id") == meta["dataset_id"]

    # Closed or origin-mismatched temporary tab MUST strip reusable_dataset_id
    closed_summary = wb._load_reusable_last_data_summary(
        session_dir,
        None,
        app_id="cloudcertify",
        allowed_origins=["https://cloudcertify.example.test"],
        authorized_temporary_origins={},
    )
    assert closed_summary is not None
    assert "reusable_dataset_id" not in closed_summary

    wrong_origin = wb._load_reusable_last_data_summary(
        session_dir,
        None,
        app_id="cloudcertify",
        allowed_origins=["https://cloudcertify.example.test"],
        authorized_temporary_origins={temp_tab: ["https://other.example.test"]},
    )
    assert wrong_origin is not None
    assert "reusable_dataset_id" not in wrong_origin


@pytest.mark.asyncio
async def test_action_route_sql_followup_over_prior_temp_dataset_registers_lineage_and_delivers(tmp_path: Path) -> None:
    """SQL/aggregation follow-ups over a prior turn's exhausted temporary dataset auto-register source lineage."""
    from jiuwenswarm.genesis_workbench.datasets import save_dataset
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    session_dir = tmp_path / "wb_sql_lineage_01"
    session_dir.mkdir(parents=True, exist_ok=True)
    temp_tab = "tab_" + "e" * 32

    rows = [
        {"订单编号": "U1", "商品名称": "短袖T恤", "金额": "9.99", "状态": "完成"},
        {"订单编号": "U2", "商品名称": "短袖T恤", "金额": "9.99", "状态": "完成"},
        {"订单编号": "U3", "商品名称": "帽子", "金额": "58", "状态": "取消"},
    ]
    full_meta, _, _ = save_dataset(
        session_dir,
        json.dumps(rows, ensure_ascii=False),
        name="订单全量",
        source_app_id="temporary",
        source_tab_id=temp_tab,
        source_url="https://shop.yingdao.com/list/table-list",
        source_kind="visible_table",
        pages_fetched=5,
        coverage={
            "status": "unknown",
            "reason": "FULL_SCOPE_UNVERIFIED",
            "channel": "ui_pagination",
            "traversal": "exhausted",
            "captured_pages": 5,
            "captured_rows": 3,
            "distinct_keys": 3,
            "missing_keys": 0,
            "duplicate_keys": 0,
        },
    )

    collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="cloudcertify",
        app_name="政务",
        exec_mode="guided_auto",
        context_tab_id="tab_" + "1" * 32,
        allowed_origins=["https://cloudcertify.example.test"],
    )
    collector.read_target_tabs[temp_tab] = ""
    collector.temporary_tab_origins[temp_tab] = ["https://shop.yingdao.com"]
    tools = {t.card.name: t for t in build_workbench_host_tools(collector)}

    q_res = json.loads(await tools["workbench_query_datasets"].invoke({
        "datasets": {"orders": full_meta["dataset_id"]},
        "sql": "SELECT COUNT(*) AS cnt FROM orders WHERE 商品名称 = '短袖T恤'",
        "name": "短袖T恤统计",
        "save_as_dataset": True,
    }))
    assert q_res["ok"] is True
    assert q_res["preview_rows"][0]["cnt"] == 2
    assert full_meta["dataset_id"] in collector.evidence.sources
    assert collector.can_deliver_observed_review is True

    agg_res = json.loads(await tools["workbench_analyze_dataset"].invoke({
        "dataset_id": full_meta["dataset_id"],
        "name": "按商品统计",
        "group_column": "商品名称",
    }))
    assert agg_res["ok"] is True
    assert collector.can_deliver_observed_review is True


@pytest.mark.asyncio
@pytest.mark.parametrize("strict", [False, True])
async def test_multiturn_active_temp_tab_skips_primary_probe_and_staged_data_probes_secondary_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strict: bool,
) -> None:
    """End-to-end verification:
    1. Active temporary tab skips primary-browser cold-start probe before Stage-1 planning and passes
       verified `active_tab` + persisted `prior_turn_summary` to `interpret` so the LLM decides routing.
    2. When LLM chooses `route='action'` on a follow-up query, `allow_planned_tool` permits SQL query
       on the saved dataset and temporary-tab capture, while still blocking primary-tab capture.
    3. When LLM chooses `route='staged_data'` with `navigation.tab_id = temp_tab`, `discovering` and
       `recover_current_page_cdp_apis` probe the secondary/temporary tab (NOT the primary tab!), and
       `collect_browser_source` accepts `source_app_id='temporary'`.
    """
    from collections import OrderedDict

    from jiuwenswarm.genesis_workbench import task_planning as tp
    from jiuwenswarm.genesis_workbench.datasets import save_dataset
    from jiuwenswarm.genesis_workbench.task_planning import (
        BrowserRead,
        DeferredGoal,
        Goal,
        Metric,
        NavigationTarget,
        TaskIntent,
    )

    bridge = wb.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(wb, "get_workbench_runtime_bridge", lambda: bridge)
    monkeypatch.setattr(wb, "_active_owner_key", lambda: "local-test")
    monkeypatch.setattr(wb, "is_enterprise", lambda: False)
    monkeypatch.setattr(wb, "get_workbench_store", lambda: SimpleNamespace(list_personal_apps=lambda: [
        SimpleNamespace(app_id="cloudcertify", url="https://cloudcertify.example.test/index"),
    ]))
    monkeypatch.setattr(wb, "_list_app_skills_catalog", lambda *_: [])

    primary_tab = "tab_" + "1" * 32
    temp_tab = "tab_" + "9" * 32
    session_id = "wb_mt_001"
    session_dir = wb.get_workspace_root_dir() / "workbench_sessions" / session_id
    prior_rows = [
        {"订单编号": "U1", "商品名称": "短袖T恤", "金额": "¥9.99", "状态": "完成"},
        {"订单编号": "U2", "商品名称": "短袖T恤", "金额": "¥9.99", "状态": "完成"},
        {"订单编号": "U3", "商品名称": "帽子", "金额": "¥58", "状态": "取消"},
    ]
    prior_meta_holder: dict[str, dict] = {}

    primary_reads: list[str] = []
    secondary_reads: list[tuple[str, str]] = []
    seen_interpret_contexts: list[dict] = []
    seen_bind_contexts: list[dict] = []
    gate_checks: dict[str, bool] = {}
    mode_switch = {"route": "action"}

    observations = []

    async def observe(tid, name, args):
        assert tid == temp_tab and args["observation_version"] == 1
        observations.append(name)
        head = {
            "version": 1, "bindingId": "a" * 32, "routeKey": "b" * 32, "observation_id": "c" * 32,
            "documentGeneration": 2, "queryGeneration": 4, "revision": 7, "pending": False,
            "truncated": False, "incomplete": False, "since_seq": 0, "since_start_seq": 0,
        }
        ok, text = await fake_secondary_read(tid, name, args)
        result = json.loads(text)
        result.update(ok=True, observation_version=1, observation=head, page_state="ready", candidates=[])
        return ok, json.dumps(result)

    async def fake_primary_read(tool_name: str, args: dict):
        primary_reads.append(tool_name)
        return True, json.dumps({
            "ok": True,
            "url": "https://cloudcertify.example.test/index",
            "title": "政务数据协同平台",
            "tables": [{"table_index": 1, "headers": ["任务编号", "流程发起人"], "row_count": 9}],
            "apis": [],
        })

    async def fake_secondary_read(tid: str, tool_name: str, args: dict):
        secondary_reads.append((tid, tool_name))
        if tool_name == "workbench_reload_current_page":
            return True, json.dumps({
                "ok": True, "reloaded": True, "unsafe_effect": False,
                "url": "https://shop.yingdao.com/list/table-list", "nav_start_seq": 42, "new_list_apis": 0,
            })
        if tool_name == "workbench_page_profile":
            return True, json.dumps({
                "ok": True,
                "url": "https://shop.yingdao.com/list/table-list",
                "title": "订单管理 - title",
                "tables": [{"frame_id": "main", "table_index": 1, "headers": ["订单编号", "商品名称", "金额", "状态"], "row_count": 3}],
                "apis": [],
            })
        if tool_name == "workbench_list_apis":
            return True, json.dumps({"ok": True, "apis": []})
        if tool_name == "workbench_collect_paginated_table":
            return True, json.dumps({
                "ok": True,
                "mode": "detail",
                "source_url": "https://shop.yingdao.com/list/table-list",
                "frame_id": "main",
                "pages_fetched": 1,
                "columns": ["订单编号", "商品名称", "金额", "状态"],
                "records": prior_rows,
                "coverage": {
                    "status": "unknown",
                    "reason": "FULL_SCOPE_UNVERIFIED",
                    "channel": "ui_pagination",
                    "traversal": "exhausted",
                    "captured_pages": 1,
                    "captured_rows": 3,
                    "distinct_keys": 3,
                    "missing_keys": 0,
                    "duplicate_keys": 0,
                },
            })
        return True, json.dumps({"ok": True})

    async def fake_build(*, entry, agent, allowed_origins, collector, **_kwargs):
        entry.planner_model = SimpleNamespace(invoke=None)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_primary_read
        collector.read_secondary_browser = fake_secondary_read
        if strict:
            collector.read_observation = observe
        tools = {t.card.name: t for t in build_workbench_host_tools(collector)}

        async def stream(inputs):
            tool_allowed = entry.context_rail.tool_allowed
            gate_checks["sql_allowed"] = bool(tool_allowed(SimpleNamespace(tool_name="workbench_query_datasets", tool_args="{}")))
            gate_checks["temp_capture_allowed"] = bool(tool_allowed(SimpleNamespace(
                tool_name="workbench_capture_visible_table",
                tool_args=json.dumps({"tab_id": temp_tab}),
            )))
            gate_checks["primary_capture_blocked"] = not bool(tool_allowed(SimpleNamespace(
                tool_name="workbench_capture_visible_table",
                tool_args=json.dumps({"tab_id": primary_tab}),
            )))
            # Clear the synthetic negative gate probe so it does not taint Turn A's real execution verdict.
            collector.evidence.failed_tools.discard("workbench_capture_visible_table")
            prior_ds_id = prior_meta_holder["meta"]["dataset_id"]
            gate_checks["query_has_dataset_hint"] = prior_ds_id in inputs.get("query", "")
            res = json.loads(await tools["workbench_query_datasets"].invoke({
                "datasets": {"orders": prior_ds_id},
                "sql": "SELECT COUNT(*) AS cnt FROM orders WHERE 商品名称 = '短袖T恤'",
                "name": "短袖T恤统计",
            }))
            assert res["ok"] is True and res["preview_rows"][0]["cnt"] == 2
            yield {"type": "answer", "payload": {"content": "短袖T恤共有 2 笔订单。"}}

        return SimpleNamespace(stream=stream)

    async def fake_interpret(model, req, ctx, **_kwargs):
        seen_interpret_contexts.append(ctx)
        if mode_switch["route"] == "action":
            return TaskIntent(route="action", goals=[Goal(kind="action", quote=req)])
        return TaskIntent(
            route="staged_data",
            full_scope=True,
            navigation=NavigationTarget(menu_path=["订单管理"], target_hint="订单管理", tab_id=temp_tab),
            deferred_goals=[DeferredGoal(quote=req, kind="metric", metric_kind="count", group_hint="商品名称")],
        )

    async def fake_bind(model, req, staged, fresh_ctx, **_kwargs):
        seen_bind_contexts.append(fresh_ctx)
        return TaskIntent(
            route="data",
            full_scope=True,
            sources=[BrowserRead(
                kind="dom",
                tab_id=temp_tab,
                all_pages=True,
                table_index=1,
                required_headers=["订单编号", "商品名称", "金额", "状态"],
                record_key="订单编号",
            )],
            goals=[Goal(kind="metric", quote=req, metric=Metric(metric="count", group_column="商品名称"))],
        )

    async def fake_nav(collector, nav_target, **_kwargs):
        return True, "", {"url": "https://shop.yingdao.com/list/table-list", "already_on_target": True, "nav_start_seq": 0}

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)
    monkeypatch.setattr(wb, "interpret", fake_interpret)
    monkeypatch.setattr(wb, "bind_data_intent", fake_bind)
    monkeypatch.setattr(wb, "_run_guided_navigation", fake_nav)

    app = FastAPI()
    wb.register_workbench_http_routes(app)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        bind_resp = await client.post("/api/v1/genesis/workbench/sessions", json={
            "wb_session_id": session_id,
            "request_id": session_id,
            "app_id": "cloudcertify",
            "agent_id": "default-general",
            "mode": "guided_auto",
            "context_tab_id": primary_tab,
        })
        assert bind_resp.status_code == 200, bind_resp.text
        session_instance_id = bind_resp.json()["session_instance_id"]

        # Seed persisted temporary tab & prior turn full dataset (simulating restart / fresh entry)
        wb._save_session_temp_tabs(
            session_dir,
            OrderedDict([(temp_tab, {
                "origins": ["https://shop.yingdao.com"],
                "url": "https://shop.yingdao.com/list/table-list",
                "title": "订单管理 - title",
            })]),
        )
        prior_meta, _, _ = save_dataset(
            session_dir,
            json.dumps(prior_rows, ensure_ascii=False),
            name="影刀商城_订单管理",
            source_app_id="temporary",
            source_tab_id=temp_tab,
            source_url="https://shop.yingdao.com/list/table-list",
            source_kind="visible_table",
            pages_fetched=5,
            coverage={
                "status": "unknown",
                "reason": "FULL_SCOPE_UNVERIFIED",
                "channel": "ui_pagination",
                "traversal": "exhausted",
                "captured_pages": 5,
                "captured_rows": 3,
                "distinct_keys": 3,
                "missing_keys": 0,
                "duplicate_keys": 0,
            },
        )
        prior_meta_holder["meta"] = prior_meta
        wb._save_last_data_context(session_dir, {
            "app_id": "cloudcertify",
            "source_app_id": "temporary",
            "source_tab_id": temp_tab,
            "source_url": "https://shop.yingdao.com/list/table-list",
            "source_dataset_id": prior_meta["dataset_id"],
            "rows": 3,
            "pages": 5,
            "available_columns": ["订单编号", "商品名称", "金额", "状态"],
            "empty_columns": [],
            "full_scope": True,
        })

        # Turn A: Active temporary tab + value-filter follow-up -> LLM routes to action, zero primary browser reads!
        resp_a = await client.post("/api/v1/genesis/workbench/turn", json={
            "wb_session_id": session_id,
            "session_instance_id": session_instance_id,
            "turn_request_id": "turn-a-001",
            "app_id": "cloudcertify",
            "agent_id": "default-general",
            "context_tab_id": primary_tab,
            "active_tab_id": temp_tab,
            "mode": "guided_auto",
            "user_prompt": "短袖T恤有多少",
            "open_sandbox_tabs": [{"tab_id": temp_tab, "title": "订单管理 - title", "url": "https://shop.yingdao.com/list/table-list"}],
            "page_snapshot": {"url": "https://cloudcertify.example.test/index", "title": "政务数据协同平台"},
        })
        assert resp_a.status_code == 200, resp_a.text
        assert "event: turn.done" in resp_a.text, resp_a.text[-600:]
        assert primary_reads == [], f"Primary browser must not be cold-started when active_tab is temporary: {primary_reads}"
        assert seen_interpret_contexts[0]["active_tab"]["tab_id"] == temp_tab
        assert seen_interpret_contexts[0]["active_tab"]["kind"] == "temporary"
        assert seen_interpret_contexts[0]["prior_turn_summary"]["reusable_dataset_id"] == prior_meta["dataset_id"]
        assert gate_checks == {
            "sql_allowed": True,
            "temp_capture_allowed": True,
            "primary_capture_blocked": True,
            "query_has_dataset_hint": True,
        }

        # Turn B: If LLM chooses staged_data targeting temp_tab, discovering probes temp_tab (NEVER primary_tab!)
        mode_switch["route"] = "staged_data"
        primary_reads.clear()
        secondary_reads.clear()
        resp_b = await client.post("/api/v1/genesis/workbench/turn", json={
            "wb_session_id": session_id,
            "session_instance_id": session_instance_id,
            "turn_request_id": "turn-b-002",
            "app_id": "cloudcertify",
            "agent_id": "default-general",
            "context_tab_id": primary_tab,
            "active_tab_id": temp_tab,
            "mode": "guided_auto",
            "user_prompt": "重新统计下各商品的订单数量",
            "open_sandbox_tabs": [{"tab_id": temp_tab, "title": "订单管理 - title", "url": "https://shop.yingdao.com/list/table-list"}],
            "page_snapshot": {"url": "https://cloudcertify.example.test/index", "title": "政务数据协同平台"},
        })
        assert resp_b.status_code == 200, resp_b.text
        assert "event: turn.done" in resp_b.text, resp_b.text[-600:]
        assert primary_reads == [], f"staged_data targeting temp_tab must never probe primary tab: {primary_reads}"
        assert all(tool != "workbench_reload_current_page" for _, tool in secondary_reads)
        assert "正在刷新" not in resp_b.text
        if strict:
            assert observations == ["workbench_page_profile", "workbench_list_apis"]
            for private in ("bindingId", "observation_id", "routeKey", "a" * 32, "c" * 32):
                assert private not in resp_b.text and private not in json.dumps(seen_bind_contexts)
        assert any(tid == temp_tab and tool == "workbench_page_profile" for tid, tool in secondary_reads)
        assert seen_bind_contexts[0]["tab"] == temp_tab
        assert seen_bind_contexts[0]["url"] == "https://shop.yingdao.com/list/table-list"
        assert seen_bind_contexts[0]["tables"][0]["headers"] == ["订单编号", "商品名称", "金额", "状态"]

        # Turn C: Invalid active_tab_id format is rejected cleanly at admission with INVALID_WORKBENCH_REQUEST
        bad_resp = await client.post("/api/v1/genesis/workbench/turn", json={
            "wb_session_id": session_id,
            "session_instance_id": session_instance_id,
            "turn_request_id": "turn-bad-003",
            "app_id": "cloudcertify",
            "agent_id": "default-general",
            "context_tab_id": primary_tab,
            "active_tab_id": "not-a-valid-tab",
            "mode": "guided_auto",
            "user_prompt": "测试",
        })
        assert "event: turn.error" in bad_resp.text
        assert "INVALID_WORKBENCH_REQUEST" in bad_resp.text



