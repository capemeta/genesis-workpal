import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from openjiuwen.core.foundation.tool import McpToolCard
from openjiuwen.harness.tools.browser_move import clients

from jiuwenswarm.genesis_workbench import runtime_bridge as wb
from jiuwenswarm.genesis_workbench.tab_opening import explicit_web_urls
from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools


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


async def test_saved_reconciliation_resolves_the_selected_physical_target(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import workbench_toolset

    left, right = ["tab_" + ch * 32 for ch in ("a", "b")]
    launched = []
    monkeypatch.setattr(workbench_toolset, "load_reconciliation_skill", lambda *_args: {
        "name": "核对", "inputs": [
            {"app_id": "orders", "columns": ["id"], "field": "id"},
            {"app_id": "customers", "columns": ["id"], "field": "id"},
        ],
        "formats": ["xlsx"], "cardinality": "one_to_one",
    })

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
    result = json.loads(await tools["workbench_run_reconciliation_skill"]("saved"))
    assert result["failed_source"] == 2
    assert launched == [right]
    collector.read_target_tabs["tab_" + "c" * 32] = "customers"
    result = json.loads(await tools["workbench_run_reconciliation_skill"]("saved"))
    assert result["code"] == "TARGET_AMBIGUOUS"
    assert launched == [right]
