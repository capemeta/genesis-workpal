import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from jiuwenswarm.genesis_workbench import runtime_bridge as wb
from jiuwenswarm.genesis_workbench.tab_opening import explicit_web_urls
from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools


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
            values["unselected"] = json.loads(await tool({"kind": "app", "app_id": "orders"}))
            values["unmentioned"] = json.loads(await tool({"kind": "url", "url": "https://example.com/missing"}))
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
