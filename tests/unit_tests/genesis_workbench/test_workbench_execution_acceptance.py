"""WorkPal acceptance through the registered HTTP routes and durable runner."""

import asyncio
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError

from jiuwenswarm.genesis_automation.compiler import compile_automation_skill
from jiuwenswarm.genesis_workbench import history_store, runtime_bridge, runtime_execution
from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption

APP = "orders"
TAB_A = "tab_" + "a" * 32
TAB_B = "tab_" + "b" * 32
TAB_C = "tab_" + "c" * 32
ORIGIN = "https://orders.example.test"
API = "/api/v1/genesis/workbench"


def runtime_fixture(tmp_path, monkeypatch, *, origin=ORIGIN):
    fixture = SimpleNamespace(owner="operator-a", origin=origin, calls=[], elected_agent="default-general")
    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: fixture.owner)
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {APP: [fixture.origin]} if fixture.origin else {})
    monkeypatch.setattr(runtime_bridge, "_list_catalog_apps", lambda *_: ([], {}, {}))
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: WorkbenchAgentOption(
        agent_id=fixture.elected_agent, name="Test operator", kind="default",
    ))
    fixture.bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    fixture.access = {"design": True, "favorite": True}
    monkeypatch.setattr(fixture.bridge.execution, "task_access", lambda _: fixture.access)
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", fixture.bridge)
    fixture.app = FastAPI()
    runtime_bridge.register_workbench_http_routes(fixture.app)
    return fixture


async def bind(client, name="wb_acceptance_a", *, tab=TAB_A, app=APP):
    context = {
        "wb_session_id": name, "request_id": name, "app_id": app, "context_tab_id": tab,
        "agent_id": "default-general", "mode": "guided_auto",
    }
    response = await client.post(API + "/sessions", json=context)
    assert response.status_code == 200, response.text
    return {**context, "session_instance_id": response.json()["session_instance_id"]}


async def prepare(client, context, slug, request_id="request-123"):
    revision = await client.get(API + "/run-definition", params={**context, "task_id": slug})
    assert revision.status_code == 200, revision.text
    return {**context, "request_id": request_id, "task_id": slug, "revision": revision.json()["revision"], "params": {}}


async def snapshot(client, context, run_id, expected):
    for _ in range(180):
        response = await client.get(f"{API}/runs/{run_id}", params=context)
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] == expected:
            return payload
        assert payload["status"] in {"pending", "running"} or expected == "paused", payload
        await asyncio.sleep(0.05)
    pytest.fail(f"Run did not reach {expected}: {payload}")


def make_skill(fixture, origin=ORIGIN, *, steps=None, name="Orders smoke workflow"):
    return compile_automation_skill({
        "name": name, "app_id": APP, "page_url": origin + "/",
        "steps": steps or [{"op": "navigate", "url": origin + "/orders", "label": "Orders"}],
    }, skills_dir=fixture.bridge.execution.skills_dir)["slug"]


async def test_runtime_http_exact_tab_duplicate_stop_and_fresh_client_resume(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    entered, release = Event(), Event()

    class FixtureBridge:
        def __init__(self, *, tab_id, **_):
            assert tab_id == TAB_A

        def __call__(self, step, *_):
            f.calls.append(step["url"])
            if len(f.calls) == 1:
                entered.set()
                assert release.wait(4)
            return {"ok": True}

        def close(self):
            pass

    monkeypatch.setattr(runtime_execution, "McpStdioStepExecutor", FixtureBridge)
    slug = make_skill(f, steps=[
        {"op": "navigate", "url": ORIGIN + "/orders"},
        {"op": "navigate", "url": ORIGIN + "/history"},
    ])
    transport = httpx.ASGITransport(app=f.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        context = await bind(client)
        assert await bind(client) == context
        second = await bind(client, "wb_acceptance_b", tab=TAB_B)
        request = await prepare(client, context, slug)
        wrong = await client.post(API + "/runs", json={**request, "context_tab_id": TAB_B})
        assert wrong.status_code == 409
        assert not f.calls
        first = await client.post(API + "/runs", json=request)
        assert first.status_code == 202, first.text
        run_id = first.json()["run_id"]
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            same = await client.post(API + "/runs", json=request)
            assert same.status_code == 202 and same.json()["run_id"] == run_id
            assert (await client.post(API + "/runs", json={**request, "params": {"different": "x"}})).status_code == 409
            assert (await client.get(f"{API}/runs/{run_id}", params=second)).status_code == 404
            assert (await client.post(f"{API}/runs/{run_id}/cancel", json={
                **context, "expected_state_version": first.json()["state_version"],
            })).status_code == 200
        finally:
            release.set()
        paused = await snapshot(client, context, run_id, "paused")
        assert f.calls == [ORIGIN + "/orders"]
    # A fresh client and freshly registered runtime recover the persisted snapshot.
    f.bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=f.bridge.execution.skills_dir)
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", f.bridge)
    next_app = FastAPI()
    runtime_bridge.register_workbench_http_routes(next_app)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=next_app), base_url="http://localhost") as client:
        recovered = await client.get(f"{API}/runs/by-request/{request['request_id']}", params=context)
        assert recovered.json() == paused
        stale = await client.post(f"{API}/runs/{run_id}/resume", json={**context, "expected_state_version": 0})
        assert stale.status_code == 409
        resumed = await client.post(f"{API}/runs/{run_id}/resume", json={
            **context, "expected_state_version": paused["state_version"],
        })
        assert resumed.status_code == 200
        # A connection reset can cause transport replay even with a single UI action.
        for _ in range(3):
            replay = await client.post(f"{API}/runs/{run_id}/resume", json={
                **context, "expected_state_version": paused["state_version"],
            })
            assert replay.status_code == 409
        stale_stop = await client.post(f"{API}/runs/{run_id}/cancel", json={
            **context, "expected_state_version": paused["state_version"],
        })
        assert stale_stop.status_code == 409
        done = await snapshot(client, context, run_id, "completed")
        assert done["step_index"] == 2 and done["verification"] == "unknown"
        assert f.calls == [ORIGIN + "/orders", ORIGIN + "/history"]


@pytest.mark.parametrize("second_app", [APP, "warehouse"])
async def test_desktop_serializes_tabs_and_keeps_query_data_separate(tmp_path, monkeypatch, second_app):
    from jiuwenswarm.genesis_workbench import batch_store
    from jiuwenswarm.genesis_workbench.datasets import load_dataset, save_dataset
    from jiuwenswarm.genesis_workbench.sql_query import query_datasets

    fixture = runtime_fixture(tmp_path, monkeypatch)
    origins = {APP: ORIGIN, "warehouse": "https://warehouse.example.test"}
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {
        app: [origin] for app, origin in origins.items()
    })
    entered, release = Event(), Event()

    class TabExecutor:
        def __init__(self, *, tab_id, **_):
            self.tab = tab_id

        def __call__(self, step, *_):
            fixture.calls.append((self.tab, step["url"]))
            if self.tab == TAB_A:
                entered.set()
                assert release.wait(12)
            return {"ok": True}

        def close(self):
            pass

    monkeypatch.setattr(runtime_execution, "McpStdioStepExecutor", TabExecutor)
    first = make_skill(fixture)
    second = compile_automation_skill({
        "name": "Inventory check", "app_id": second_app, "page_url": origins[second_app] + "/",
        "steps": [{"op": "navigate", "url": origins[second_app] + "/inventory"}],
    }, skills_dir=fixture.bridge.execution.skills_dir)["slug"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        left = await bind(client)
        right = await bind(client, "wb_acceptance_b", tab=TAB_B, app=second_app)
        assert left["session_instance_id"] != right["session_instance_id"]
        a, b = [fixture.bridge.execution.match_context(ctx).directory for ctx in (left, right)]
        assert a != b
        first_request = await prepare(client, left, first)
        second_request = await prepare(client, right, second)
        assert first_request["request_id"] == second_request["request_id"]
        try:
            running = await client.post(API + "/runs", json=first_request)
            assert running.status_code == 202
            assert await asyncio.to_thread(entered.wait, 5)
            other = await client.post(API + "/runs", json=second_request)
            assert other.status_code == 409 and other.json()["error"]["code"] == "WORKBENCH_DESKTOP_BUSY"
            denied = await client.post(API + "/turn", json={
                **right, "user_prompt": "Read inventory", "turn_request_id": "blocked-01",
            })
            assert "WORKBENCH_DESKTOP_BUSY" in denied.text and "turn.done" not in denied.text
            assert not (b / "turn_requests").exists()
            assert fixture.calls == [(TAB_A, ORIGIN + "/orders")]
        finally:
            release.set()
        await snapshot(client, left, running.json()["run_id"], "completed")
        await asyncio.gather(*fixture.bridge.execution.workers)
        other = await client.post(API + "/runs", json=second_request)
        assert other.status_code == 202, other.text
        other_id = other.json()["run_id"]
        assert other_id != running.json()["run_id"]
        await snapshot(client, right, other_id, "completed")
        assert (await client.get(f"{API}/runs/{other_id}", params=left)).status_code == 404
        assert fixture.calls == [(TAB_A, ORIGIN + "/orders"), (TAB_B, origins[second_app] + "/inventory")]

    def publish(root, app, value):
        return save_dataset(root, json.dumps([{"id": 1, "qty": value}]), name="same",
                            source_app_id=app, source_url=origins[app], pages_fetched=1)[0]["dataset_id"]

    with batch_store.job():
        with pytest.raises(WorkbenchError) as busy:
            await asyncio.to_thread(publish, b, second_app, 999)
        assert busy.value.code == "DATASET_BUSY"
    left_id = publish(a, APP, 11)
    right_id = publish(b, second_app, 29)
    for root, other_id in ((a, right_id), (b, left_id)):
        with pytest.raises(WorkbenchError):
            load_dataset(root, other_id)

    def query(root, key):
        return query_datasets(root, {"items": key}, "SELECT SUM(qty) AS units FROM items",
                              "same", save_as_dataset=False)["preview_rows"]

    assert await asyncio.gather(asyncio.to_thread(query, a, left_id), asyncio.to_thread(query, b, right_id)) == [
        [{"units": 11}], [{"units": 29}],
    ]


async def test_runtime_http_revalidates_policy_and_refuses_unverified_steps(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    entered, release = Event(), Event()

    class FixtureBridge:
        def __init__(self, **_):
            pass

        def __call__(self, step, *_):
            f.calls.append(step["op"])
            entered.set()
            assert release.wait(4)
            return {"ok": True}

        def close(self):
            pass

    monkeypatch.setattr(runtime_execution, "McpStdioStepExecutor", FixtureBridge)
    slug = make_skill(f, steps=[
        {"op": "navigate", "url": ORIGIN + "/orders"},
        {"op": "capture_api", "api_url_pattern": "/orders"},
    ])
    unsafe = make_skill(f, steps=[{"op": "click", "label": "Submit"}], name="Unsuitable legacy workflow")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        assert (await client.get(API + "/run-definition", params={**context, "task_id": unsafe})).status_code == 422
        request = await prepare(client, context, slug)
        first = await client.post(API + "/runs", json=request)
        assert first.status_code == 202, first.text
        run_id = first.json()["run_id"]
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            f.origin = ""
            assert (await client.get(f"{API}/runs/{run_id}", params=context)).status_code == 403
        finally:
            release.set()
        await asyncio.gather(*f.bridge.execution.workers)
        f.origin = ORIGIN
        denied = await snapshot(client, context, run_id, "failed")
        assert denied["reason_key"] == "WORKBENCH_PERMISSION_CHANGED"
        assert f.calls == ["navigate"]
        f.owner = "different-owner"
        assert (await client.get(f"{API}/runs/{run_id}", params=context)).status_code == 404


@pytest.mark.parametrize("state", ["live", "project", "closed", "changed", "same-origin-other"])
async def test_runtime_http_resume_binds_original_sandbox_and_stops_failed_pager(tmp_path, monkeypatch, state):
    from jiuwenswarm.genesis_workbench.datasets import load_dataset
    from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools

    f = runtime_fixture(tmp_path, monkeypatch)
    origin = "https://reports.example.test"
    observations = []

    async def read(tab, tool, args):
        assert tab == TAB_B and tool == "workbench_collect_paginated_table"
        assert args["record_key"] == "id" and args["table_index"] == 2
        assert args["max_pages"] == 4 and args["max_records"] == 7
        if state == "project":
            assert args["mode"] == "project" and args["columns"] == ["amount"]
        f.calls.append(tab)
        resumed = "resume_state" in args
        if resumed:
            assert args["resume_state"]["captured_rows"] == 1
            assert args["resume_state"]["scope_digest"] == "c" * 64
            assert args["resume_state"]["version"] == 1
        count = 2 if resumed else 1
        return True, json.dumps({
            "ok": True, "mode": args["mode"], "source_url": origin + "/reports", "frame_id": "main",
            "pages_fetched": count, "columns": ["amount", "id"] if state == "project" else ["id"],
            "records": [{"id": str(count), "amount": "5"} if state == "project" else {"id": str(count)}],
            **({"resumed_from_pages": 1, "resume_mode": "same_page", "resume_scope_digest": "c" * 64}
               if resumed else {"resume_checkpoint": {
                "captured_pages": 1, "captured_rows": 1, "canonical_url": origin + "/reports",
                "last_page_fingerprint": "a" * 64, "scope_digest": "c" * 64,
            }}),
            "coverage": {
                "captured_pages": count, "captured_rows": count, "channel": "ui_pagination",
                "status": "unknown" if resumed else "partial",
                "traversal": "exhausted" if resumed else "interrupted",
                "reason": "FULL_SCOPE_UNVERIFIED" if resumed else "WORKBENCH_TARGET_UNVERIFIED",
            },
        })

    async def build(*, entry, agent, allowed_origins, collector):
        collector.browser_snapshot_available = True
        collector.read_secondary_browser = read
        collector.read_observation = read

        async def stream(inputs):
            if not observations:
                entry.session_temporary_tabs[TAB_B] = {"origins": [origin]}
                collector.temporary_tab_origins[TAB_B] = [origin]
                collector.read_target_tabs[TAB_B] = ""
                tool = next(item for item in build_workbench_host_tools(collector)
                            if item.card.name == "workbench_capture_visible_table")
                args = {"tab_id": TAB_B, "dataset_name": "reports", "collect_all_pages": True,
                        "table_index": 2, "record_key": "id", "max_pages": 4, "max_records": 7}
                if state == "project":
                    args.update(mode="project", columns=["amount"])
                first, duplicate = await asyncio.gather(tool.invoke(args), tool.invoke(args))
                observations.append(json.loads(first)["dataset_id"])
                assert json.loads(duplicate)["retryable"] is False
                yield {"type": "tool", "payload": {}}
                pytest.fail("The agent must stop after a paused pager")
            else:
                assert not entry.context_rail.tool_allowed(SimpleNamespace(tool_name="browser_click"))
                assert entry.context_rail.tool_allowed(SimpleNamespace(tool_name="workbench_render_chart"))
                intent = collector.evidence.intent
                collector.evidence.intent = None
                try:
                    assert not entry.context_rail.tool_allowed(SimpleNamespace(tool_name="browser_click"))
                finally:
                    collector.evidence.intent = intent
                ds_id = next(iter(collector.evidence.sources))
                assert ds_id in inputs["query"] and collector.can_deliver_observed_review
                observations.append(list(load_dataset(entry.session_dir, ds_id)[1]))
                yield {"type": "answer", "payload": {"content": "Observed two pages"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        payload = {**context, "user_prompt": "Read all records", "turn_request_id": "first-page"}
        paused = await client.post(API + "/turn", json=payload)
        assert "event: turn.incomplete" in paused.text and "resume_collection" in paused.text, paused.text
        assert TAB_B in paused.text and f.calls == [TAB_B]
        source = {"tab_id": TAB_C if state == "same-origin-other" else TAB_B, "title": "Reports",
                  "url": "https://changed.example.test" if state == "changed" else origin + "/reports"}
        if state == "live":
            for key in ("resume_ticket_id", "nav_choice", "tab_choice", "plan_token", "task_contract",
                        "resume_state", "observed_recipe_id", "clarification_reply"):
                mixed = await client.post(API + "/turn", json={
                    **payload, "turn_request_id": "next-page", "resume_on_current_page": True,
                    "resume_dataset_id": observations[0], key: "mixed",
                })
                assert "INVALID_WORKBENCH_REQUEST" in mixed.text and f.calls == [TAB_B], mixed.text
        resumed = await client.post(API + "/turn", json={
            **payload, "turn_request_id": "next-page", "resume_on_current_page": True,
            "resume_dataset_id": observations[0], "open_sandbox_tabs": [] if state == "closed" else [source],
        })
        if state in {"live", "project"}:
            expected = [{"id": "1"}, {"id": "2"}]
            if state == "project":
                expected = [{"id": "1", "amount": "5"}, {"id": "2", "amount": "5"}]
            assert observations[1:] == [expected], resumed.text
            assert f.calls == [TAB_B, TAB_B] and "event: turn.done" in resumed.text, resumed.text
        else:
            assert "COLLECTION_SCOPE_MISMATCH" in resumed.text and f.calls == [TAB_B], resumed.text


@pytest.mark.skipif(not os.getenv("SWARM_TEST_MODULES") or not os.getenv("SWARM_TEST_BROWSER"),
                    reason="Requires local Chromium and WorkPal MCP")
@pytest.mark.parametrize("merged", [False, True])
async def test_dom_resume_http_real_stdio_two_pauses_and_replay(tmp_path, monkeypatch, merged):
    import shutil
    import socket

    from openjiuwen.core.foundation.tool import McpServerConfig
    from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient
    from playwright.async_api import async_playwright
    from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool
    from jiuwenswarm.genesis_workbench.datasets import load_dataset
    from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools

    f = runtime_fixture(tmp_path, monkeypatch)
    wrapper = Path(__file__).resolve().parents[3] / "jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs"
    node = shutil.which("node")
    pages, answers, packets = [], [], []
    page_size = 2 if merged else 1

    async def render(route):
        pg = int(route.request.url.rsplit("=", 1)[1])
        pages.append(pg)
        link = f'<a href="?page={pg + 1}">下一页</a>' if pg < 3 else ""
        modal = ('<div role="dialog" aria-modal="true" style="position:fixed;inset:0;z-index:50;background:gray">'
                 '请先人工处理弹窗</div>' if pg < 3 else "")
        body = f"<tr><td>甲{pg}</td><td>value{pg}</td><td>omit</td></tr>"
        footer = ""
        if merged:
            body = (f'<tr><td>甲{pg}</td><td>value{pg}</td><td rowspan="2">omit</td></tr>'
                    f'<tr><td>乙{pg}</td><td>other{pg}</td></tr>')
            footer = "<tfoot><tr><td>Total</td><td>180</td><td>USD</td></tr></tfoot>"
        await route.fulfill(content_type="text/html", body=f"""<!doctype html><meta charset="utf-8">
          <table><thead><tr><th>id</th><th>name</th><th>extra</th></tr></thead>
          <tbody>{body}</tbody>{footer}</table>
          <div class="pager"><span class="active" aria-current="page">{pg}</span>共 3 页，共 {3 * page_size} 条 {link}</div>{modal}""")

    async def build(*, entry, collector, **_):
        browser = BrowserMoveStdioClient(config)
        assert await browser.connect(timeout=15)
        pool = WorkbenchBrowserPool(browser, collector, lambda *_: None)
        entry.browser_router, entry.browser_client = pool, browser
        collector.browser_snapshot_available = True

        async def read(tab, name, args):
            ok, data = await pool.read_tab_unlocked(tab, name, args)
            packets.append(json.loads(data))
            return ok, data

        collector.read_observation = read
        collector.read_registered_browser = lambda name, args: read(TAB_A, name, args)

        async def stream(inputs):
            if not packets:
                tool = next(item for item in build_workbench_host_tools(collector)
                            if item.card.name == "workbench_capture_visible_table")
                await tool.invoke({"dataset_name": "table", "tab_id": TAB_A, "table_index": 1,
                                   "collect_all_pages": True, "mode": "project", "columns": ["name"], "record_key": "id"})
                yield {"type": "tool", "payload": {}}
                pytest.fail("A blocked page cannot be advanced by the model")
            else:
                dataset_id, = collector.evidence.sources
                assert dataset_id in inputs["query"]
                answers.append(load_dataset(entry.session_dir, dataset_id)[1])
                yield {"type": "answer", "payload": {"content": "Observed rows on three pages"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
    async with async_playwright() as playwright, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=f.app), base_url="http://localhost",
    ) as client:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        browser_context = await playwright.chromium.launch_persistent_context(
            str(tmp_path / "isolated"), headless=True, executable_path=os.environ["SWARM_TEST_BROWSER"],
            args=[f"--remote-debugging-port={port}"], timeout=15000,
        )
        try:
            page = browser_context.pages[0]
            await page.route(ORIGIN + "/orders*", render)
            await page.goto(ORIGIN + "/orders?page=1")
            cdp = await browser_context.new_cdp_session(page)
            target = (await cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
            env = {
                "NODE_PATH": os.environ["SWARM_TEST_MODULES"], "PLAYWRIGHT_MCP_TARGET_ID": target,
                "PLAYWRIGHT_MCP_CDP_ENDPOINT": f"http://127.0.0.1:{port}",
                "PLAYWRIGHT_MCP_SESSION_ID": "workbench:fixture", "WORKBENCH_EXPECTED_APP_ID": "",
                "WORKBENCH_ACTION_POLICY": "guided_auto", "WORKBENCH_ALLOWED_ORIGINS": ORIGIN,
            }
            config = McpServerConfig(server_name="fixture", server_path=node, client_type="stdio",
                                     params={"command": node, "args": [str(wrapper)], "env": env})
            context = await bind(client)
            payload = {**context, "user_prompt": "Read the pages", "turn_request_id": "dom-page-1"}
            prior = []
            for number in (1, 2):
                response = await client.post(API + "/turn", json=payload)
                assert "event: turn.incomplete" in response.text and "resume_collection" in response.text, response.text
                recovery = next(json.loads(line[6:])["recovery"] for line in response.text.splitlines()
                                if line.startswith("data: ") and '"resume_collection"' in line)
                assert recovery["captured_pages"] == number
                assert recovery["captured_rows"] == number * page_size
                assert packets[-1]["coverage"]["expected_rows"] == 3 * page_size
                assert "omit" not in json.dumps(packets[-1])
                ds = recovery["resume_dataset_id"]
                assert ds not in prior
                prior.append(ds)
                assert pages == list(range(1, number + 1)) and not answers
                await page.locator('[role="dialog"]').evaluate("node => node.remove()")
                payload.update(turn_request_id=f"dom-page-{number + 1}", resume_on_current_page=True, resume_dataset_id=ds)
            final = await client.post(API + "/turn", json=payload)
            assert "event: turn.done" in final.text, final.text
            repeated = await client.post(API + "/turn", json=payload)
            assert "WORKBENCH_REQUEST_ALREADY_ACCEPTED" in repeated.text
            conflict = await client.post(API + "/turn", json={**payload, "resume_dataset_id": prior[0]})
            assert "WORKBENCH_REQUEST_CONFLICT" in conflict.text
            assert pages == [1, 2, 3] and len(packets) == 3
            assert [p.get("resume_mode") for p in packets] == [None, "same_page", "same_page"]
            expected = []
            for i in (1, 2, 3):
                expected.append({"id": f"甲{i}", "name": f"value{i}"})
                if merged:
                    expected.append({"id": f"乙{i}", "name": f"other{i}"})
            assert answers == [expected]
            for i, ds in enumerate(prior, 1):
                assert load_dataset(f.bridge.execution.match_context(context).directory, ds)[1] == expected[:i * page_size]
        finally:
            await browser_context.close()


@pytest.mark.skipif(not os.getenv("SWARM_TEST_MODULES") or not os.getenv("SWARM_TEST_BROWSER"),
                    reason="Requires local Chromium, WorkPal MCP and the frontend dependencies")
@pytest.mark.parametrize("changed", [False, True])
async def test_recovery_stdio_http_to_workbench_store_and_history(tmp_path, monkeypatch, changed):
    import shutil
    import socket
    from hashlib import sha256

    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from openpyxl import load_workbook
    from openjiuwen.core.foundation.tool import McpServerConfig
    from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient
    from playwright.async_api import async_playwright

    from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool
    from jiuwenswarm.genesis_workbench.datasets import load_dataset
    from jiuwenswarm.genesis_workbench.page_observation import PageReader
    from jiuwenswarm.genesis_workbench.source_binding import project_sequences
    from jiuwenswarm.genesis_workbench.task_planning import api_catalog
    from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools

    channels = Path(__file__).resolve().parents[3] / "jiuwenswarm/channels"
    front = channels / "web/frontend"
    if not (front / "node_modules/esbuild").is_dir():
        pytest.skip("Install frontend dependencies")
    bundle = tmp_path / "recovery.js"
    script = """
      require('esbuild').buildSync({stdin:{contents:`
        import {createRoot} from 'react-dom/client';
        import {useWorkbenchStore as store} from './src/genesis/workbench/useWorkbenchStore';
        import {collectionPresentation} from './src/genesis/workbench/collectionPresentation';
        import {resolveWorkbenchReviewNotice} from './src/genesis/workbench/workbenchUxHelpers';
        import {WorkbenchCollectionCard} from './src/genesis/workbench/WorkbenchCollectionCard';
        import i18n from './src/i18n';
        const root = createRoot(document.querySelector('main'));
        window.run = async ({tabId, appId, url}) => {
          store.setState({activeTabId:tabId,openTabs:[{tabId,appId,url,source:'org',embedded:true}],
            aiDrawerOpen:true,execModeByTab:{[tabId]:'guided_auto'}});
          await store.getState().runAiAnalysis(tabId, null, '帮我看下这张表');
          const msg = store.getState().messagesByTab[tabId].at(-1);
          const {cards,recovered,rows} = collectionPresentation(msg);
          window.paint = async language => {
            await i18n.changeLanguage(language);
            root.render(<>{cards.map((item, i) => <WorkbenchCollectionCard key={i} item={item}
              recovered={recovered.has(item.dataset_id)} t={i18n.t.bind(i18n)} history={false}
              onDraft={() => {throw Error('unexpected draft')}}/>)}</>);
          };
          await window.paint('zh');
          return {msg,rows,notice:resolveWorkbenchReviewNotice(msg)};
        };
      `,resolveDir:process.cwd(),loader:'tsx'},bundle:true,jsx:'automatic',platform:'browser',
      loader:{'.svg':'dataurl','.png':'dataurl','.jpg':'dataurl','.woff':'empty','.woff2':'empty','.ttf':'empty'},
      define:{'import.meta.env':'{}'},outfile:process.argv[1]});
    """
    subprocess.run(["node", "-e", script, str(bundle)], cwd=front, check=True, timeout=45)
    calls, ids, events, errors = [], [], [], []
    observed_collector = []
    files = []
    resumed = False

    async def serve(request):
        if request.path == "/":
            return web.Response(text="<html>Orders</html>", content_type="text/html")
        number = int(request.query["page"])
        calls.append(number)
        if number == 2 and not resumed:
            return web.Response(status=503)
        return web.json_response({"rows": [{"id": number, "v": 99 if number == 1 and resumed and changed else number}],
                                  "total": 2})

    async def build(*, entry, collector, **_):
        observed_collector.append(collector)
        browser = BrowserMoveStdioClient(config)
        assert await browser.connect(timeout=15)
        pool = WorkbenchBrowserPool(browser, collector, lambda *_: None)
        entry.browser_router, entry.browser_client = pool, browser
        collector.browser_snapshot_available = True
        collector.read_observation = pool.read_tab_unlocked

        async def stream(_inputs):
            try:
                async for event in collect():
                    yield event
            except Exception as exc:
                errors.append(repr(exc))
                raise

        async def collect():
            nonlocal resumed
            reader = PageReader(collector, TAB_A)
            async with collector.browser_read_lock:
                baseline = await reader.baseline()
                assert baseline
            await page.evaluate("fetch('/data?page=1').then(r => r.json())")
            # The renderer can finish before CDP has indexed the response body.
            async with asyncio.timeout(8):
                while True:
                    async with collector.browser_read_lock:
                        updated = await reader.baseline()
                    if updated.seq > baseline.seq:
                        break
                    await asyncio.sleep(0.05)
            async with collector.browser_read_lock:
                _, _, listing = await reader.pair({}, lambda: None)
            catalog = project_sequences(collector, TAB_A, api_catalog(TAB_A, listing, []), full=True)
            tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
            params = {"req_id": next(item["reqId"] for item in catalog if item["urlPath"] == "/data"),
                      "dataset_name": "Orders", "fetch_all_pages": True, "page_param": "page",
                      "record_key": "id", "scope_filters": {}}
            for retry in (False, True):
                resumed = retry
                result = json.loads(await tools["workbench_capture_api_dataset"].invoke(params))
                if "dataset_id" not in result:
                    errors.append(result)
                    return
                ids.append(result["dataset_id"])
                params["retry_dataset_id"] = ids[0]
            if not changed:
                collector.emit_collection_provenance(ids[-1], {"source_kind": "api"})
                metric = json.loads(await tools["workbench_analyze_dataset"].invoke({
                    "dataset_id": ids[-1], "name": "Count", "metric": "count",
                }))
                saved = json.loads(await tools["workbench_export_excel"].invoke({"dataset_id": metric["dataset_id"]}))
                files.append(Path(saved["file_path"]))
            yield {"type": "answer", "payload": {"content": "Orders"}}

        return SimpleNamespace(stream=stream)

    app = web.Application()
    app.router.add_get("/", serve)
    app.router.add_get("/data", serve)
    async with TestServer(app) as server, async_playwright() as pw:
        origin = str(server.make_url("/")).rstrip("/")
        fixture = runtime_fixture(tmp_path, monkeypatch, origin=origin)
        monkeypatch.setattr(fixture.bridge, "_build_deep_agent", build)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        context = await pw.chromium.launch_persistent_context(
            str(tmp_path / "browser"), headless=True, executable_path=os.environ["SWARM_TEST_BROWSER"],
            args=[f"--remote-debugging-port={port}"], timeout=15000,
        )
        try:
            page = context.pages[0]
            await page.goto(origin)
            cdp = await context.new_cdp_session(page)
            target = (await cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
            env = {
                "NODE_PATH": os.environ["SWARM_TEST_MODULES"], "PLAYWRIGHT_MCP_TARGET_ID": target,
                "PLAYWRIGHT_MCP_CDP_ENDPOINT": f"http://127.0.0.1:{port}",
                "PLAYWRIGHT_MCP_SESSION_ID": "workbench:fixture", "WORKBENCH_EXPECTED_APP_ID": "",
                "WORKBENCH_ACTION_POLICY": "guided_auto", "WORKBENCH_ALLOWED_ORIGINS": origin,
            }
            node = shutil.which("node")
            config = McpServerConfig(server_name="fixture", server_path=node, client_type="stdio", params={
                "command": node, "args": [str(channels / "desktop/electron/target_mcp_wrapper.cjs")], "env": env,
            })
            ui = await context.new_page()
            patch_received = asyncio.Event()
            patches = []
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
                async def forward(route):
                    url = route.request.url
                    if "/runtime/" in url:
                        response = await client.post(API + "/" + url.split("/runtime/")[-1], json=route.request.post_data_json)
                        events.append(response.text)
                        await route.fulfill(status=response.status_code, body=response.content,
                                            content_type=response.headers["content-type"])
                    elif "/messages/patch" in url:
                        patches.append(route.request.post_data_json)
                        patch_received.set()
                        await route.fulfill(json={})
                    else:
                        await route.fulfill(content_type="text/html", body="<main></main>")

                await ui.route("**/*", forward)
                await ui.goto("http://localhost/")
                await ui.add_script_tag(path=bundle)
                result = await ui.evaluate("args => window.run(args)", {"tabId": TAB_A, "appId": APP, "url": origin})
                msg = result["msg"]
                assert not errors and len(ids) == 2, (errors, calls, events, msg)
                assert calls == [1, 1, 2, 2, 2, 1, 2, 1, 2], calls
                assert len(events) == 2
                assert not observed_collector[0]._emitted_collections
                assert observed_collector[0].emit is None
                session = json.loads(events[1].split("data: ", 1)[1].splitlines()[0])["wb_session_id"]
                directory = tmp_path / "workbench_sessions" / session
                assert load_dataset(directory, ids[0])[1] == [{"id": 1, "v": 1}]
                assert len(load_dataset(directory, ids[1])[1]) == 2
                badge = ui.get_by_test_id("genesis-collection-recovered")
                if changed:
                    assert msg["turnOutcome"] in {"incomplete", "failed"} and not msg.get("collectionView")
                    assert not await badge.count() and not files
                else:
                    assert msg["turnOutcome"] == "observed" and msg["collectionView"]["recovered"] == ids[:1], (msg, events)
                    assert result["rows"] == 2 and "partial_coverage" not in result["notice"]["reasons"]
                    assert len(files) == 1 and files[0].is_file() and files[0].is_relative_to(directory)
                    artifact = next(json.loads(part.split("data: ", 1)[1]) for part in events[1].split("\n\n")
                                    if part.startswith("event: ui.artifact\n"))
                    assert sha256(files[0].read_bytes()).hexdigest() == artifact["delivery_sha256"]
                    workbook = load_workbook(files[0], read_only=True)
                    try:
                        assert list(workbook.worksheets[1].values) == [("period", "group", "count"), (None, None, 2)]
                    finally:
                        workbook.close()
                    await badge.wait_for(timeout=3000)
                    assert "已由后续采集恢复" in await badge.inner_text()
                    assert not await ui.get_by_test_id("workbench-recovery-retry").count()
                    await ui.evaluate("window.paint('en')")
                    await ui.get_by_text("Recovered by a later collection").wait_for(timeout=3000)
                    summary = ui.locator("details summary").first
                    await summary.focus()
                    await ui.keyboard.press("Enter")
                    assert await summary.evaluate("el => el.parentElement.open && document.activeElement === el")
                assert "recovered_dataset_id" not in json.dumps(msg)
                await asyncio.wait_for(patch_received.wait(), timeout=4)
                assert "collectionView" not in json.dumps(patches) and "recovered_dataset_id" not in json.dumps(patches)
                for patch in patches:
                    history_store.patch_session_message(
                        wb_session_id=session, owner_key=fixture.owner, base_dir=directory.parent, **patch,
                    )
                history = history_store.get_session_detail(session, owner_key=fixture.owner, base_dir=directory.parent)
                card = history["messages"][-1]
                assert card["historyVerification"] == "unknown" and "collectionView" not in card
                assert card["collections"][0]["coverage"]["status"] == "partial"
                if not changed:
                    artifact_card = card.get("excelArtifact") or card["artifacts"][0]
                    assert artifact_card["historyIntegrity"] == "unchanged"
        finally:
            await context.close()


async def test_http_cancel_releases_collection_links_and_rejects_late_provenance(tmp_path, monkeypatch):
    fixture = runtime_fixture(tmp_path, monkeypatch)
    ready = asyncio.Event()
    seen = []
    key = "ds_" + "a" * 32

    async def build(*, collector, **_):
        async def stream(_inputs):
            collector.emit_collection({
                "dataset_id": key, "name": "Orders", "source_kind": "api_capture", "source_app_id": APP,
                "source_tab_id": TAB_A, "total_records": 1, "records_sha256": "b" * 64,
                "coverage": {"channel": "api_capture", "status": "partial", "reason": "COLLECTION_TIMEOUT",
                             "traversal": "interrupted", "captured_rows": 1},
            }, required_full=True)
            seen.append(collector)
            ready.set()
            await asyncio.Event().wait()
            yield {"type": "answer", "payload": {"content": "Unexpected"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(fixture.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        task = asyncio.create_task(client.post(API + "/turn", json={
            **ctx, "user_prompt": "查看订单", "turn_request_id": "cancel-collection-01",
        }))
        try:
            await asyncio.wait_for(ready.wait(), timeout=10)
            collector, = seen
            assert key in collector._emitted_collections
            response = await client.post(API + "/cancel", json={
                "wb_session_id": ctx["wb_session_id"], "turn_id": collector.turn_id,
            })
            assert response.json()["cancelled"]
            terminal = await asyncio.wait_for(task, timeout=10)
            assert "TURN_CANCELLED" in terminal.text and "event: turn.done" not in terminal.text
            assert collector.emit is None and collector.collections.sealed and not collector._emitted_collections
            collector.emit_collection_provenance(key, {"source_kind": "api"})
            assert not collector._emitted_collections
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_runtime_http_turn_retries_and_history_use_server_evidence(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools

    f = runtime_fixture(tmp_path, monkeypatch)
    seen = []

    async def build(*, entry, agent, allowed_origins, collector):
        async def stream(inputs):
            seen.append(entry.wb_session_id)
            output = entry.session_dir / "artifacts" / "sample.txt"
            output.write_bytes(b"original")
            if inputs["query"] == "Read all records":
                tools = {item.card.name: item for item in build_workbench_host_tools(collector)}
                export = json.loads(await tools["workbench_export_excel"].invoke({
                    "records_json": '[{"id":"only-a-sample"}]',
                }))
                assert export["code"] == "WORKBENCH_FULL_SCOPE_UNVERIFIED"
                yield {"type": "message", "payload": {"delta": "Fabricated complete result"}}
                yield {"type": "answer", "payload": {"content": "All records verified"}}
            elif inputs["query"] == "Reconcile both ledgers":
                yield {"type": "answer", "payload": {"content": "Both systems agree"}}
            else:
                collector.delivered_artifacts.append({"file_path": str(output)})
                yield {"type": "answer", "payload": {"content": "File ready"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        payload = {**context, "turn_request_id": "turn-retry-1", "user_prompt": "Read all records"}
        first = await client.post(API + "/turn", json=payload)
        assert "WORKBENCH_FULL_SCOPE_UNVERIFIED" in first.text
        assert "All records verified" not in first.text and "Fabricated complete result" not in first.text
        assert "event: turn.done" not in first.text and "event: ui.artifact" not in first.text
        second = await client.post(API + "/turn", json=payload)
        assert "WORKBENCH_REQUEST_ALREADY_ACCEPTED" in second.text
        assert seen == [context["wb_session_id"]]
        skipped = await client.post(API + "/turn", json={
            **payload, "turn_request_id": "turn-skip-reconciliation", "user_prompt": "Reconcile both ledgers",
        })
        assert "CALCULATION_UNVERIFIED" in skipped.text and "event: turn.incomplete" in skipped.text
        assert "Both systems agree" not in skipped.text and "event: turn.done" not in skipped.text
        def started_id(frames):
            return next(
                json.loads(line.removeprefix("data: "))["turn_id"]
                for line in frames.splitlines() if line.startswith("data: ") and '"loaded_capabilities"' in line
            )

        turn_id = started_id(first.text)
        message = {"role": "assistant", "content": "All records verified", "runtimeTurnId": turn_id,
                   "turnOutcome": "completed", "canCompileSkill": True,
                   "analysisCharts": [{"chart": {"coverage": {"status": "complete"}}}]}
        root = tmp_path / "workbench_sessions"
        output = root / context["wb_session_id"] / "artifacts" / "sample.txt"
        successful = await client.post(API + "/turn", json={
            **payload, "turn_request_id": "turn-final-1", "user_prompt": "Check the current file",
        })
        assert "event: turn.done" in successful.text
        delivered = {"role": "assistant", "runtimeTurnId": started_id(successful.text),
                     "artifacts": [{"file_path": str(output), "filename": output.name}]}
        history_store.save_session_snapshot(
            wb_session_id=context["wb_session_id"], app_id=APP, app_name="Orders", messages=[message, delivered],
            owner_key=f.owner, base_dir=root, session_instance_id=context["session_instance_id"],
        )
        result, document = history_store.get_session_detail(context["wb_session_id"], owner_key=f.owner, base_dir=root)["messages"]
        assert result["turnOutcome"] == "incomplete"
        assert result["historyVerification"] == "unknown" and result["canCompileSkill"] is False
        assert result["analysisCharts"][0]["chart"]["coverage"]["status"] == "unknown"
        assert document["artifacts"][0]["historyIntegrity"] == "unchanged"
        file_query = {
            "wb_session_id": context["wb_session_id"], "turn_id": delivered["runtimeTurnId"],
            "artifact_ref": document["artifacts"][0]["historyArtifactRef"],
        }
        download_resp = await client.get(API + "/history-artifact", params=file_query)
        assert download_resp.content == b"original"
        assert download_resp.headers["content-disposition"].startswith("attachment;")
        inline_resp = await client.get(API + "/history-artifact", params={**file_query, "inline": "1"})
        assert inline_resp.status_code == 200
        assert inline_resp.content == b"original"
        assert inline_resp.headers["content-disposition"].startswith("inline;")
        assert inline_resp.headers["content-type"].startswith("text/plain")
        assert "content-security-policy" not in inline_resp.headers
        f.origin = ""
        assert (await client.get(API + "/history-artifact", params=file_query)).status_code == 403
        f.origin = ORIGIN
        output.write_bytes(b"modified")
        assert (await client.get(API + "/history-artifact", params=file_query)).status_code == 409
        changed = history_store.get_session_detail(context["wb_session_id"], owner_key=f.owner, base_dir=root)["messages"][1]
        assert changed["artifacts"][0]["historyIntegrity"] == "changed"
        history_store.delete_session(context["wb_session_id"], owner_key=f.owner, base_dir=root)
        assert (await client.post(API + "/sessions", json=context)).status_code == 404


@pytest.mark.parametrize("published", [False, False, False, True], ids=["read-1", "read-2", "read-3", "published"])
async def test_p4_http_disconnect_during_turn_recovers_receipt_without_redispatch(tmp_path, monkeypatch, published):
    f = runtime_fixture(tmp_path, monkeypatch)
    started, disconnected, released = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def build(*, entry, agent, allowed_origins, collector):
        async def stream(inputs):
            if inputs["query"] == "Read current view":
                f.calls.append("dispatch")
                if published:
                    # Simulate a file that completed the separate publication check before transport loss.
                    file_path = entry.session_dir / "artifacts" / "published.txt"
                    file_path.write_bytes(b"committed result")
                    collector.emit_event("ui.artifact", {"file_path": str(file_path), "checked_output": True})
                    await asyncio.sleep(0)
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    released.set()
            yield {"type": "answer", "payload": {"content": "Fresh turn ready"}}
        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        payload = {**context, "turn_request_id": "lost-response", "user_prompt": "Read current view"}
        body = json.dumps(payload).encode("utf-8")
        messages = []
        request_sent = False

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        http = asyncio.create_task(f.app({
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
            "method": "POST", "scheme": "http", "path": f"{API}/turn", "root_path": "", "query_string": b"",
            "headers": [(b"content-type", b"application/json")], "client": ("127.0.0.1", 3210),
            "server": ("127.0.0.1", 8100),
        }, receive, send))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
        finally:
            disconnected.set()
            await asyncio.wait_for(http, timeout=6)
        wire = b"".join(message.get("body", b"") for message in messages)
        assert b"event: turn.started" in wire and b"event: turn.done" not in wire
        assert released.is_set() and f.calls == ["dispatch"]
        directory = tmp_path / "workbench_sessions" / context["wb_session_id"]
        entries = [json.loads(line) for line in (directory / "turns.jsonl").read_text(encoding="utf-8").splitlines()]
        assert [row["event"] for row in entries] == (
            ["turn.started", "artifact.published", "turn.disconnected"] if published else ["turn.started", "turn.disconnected"]
        )
        assert not list(directory.rglob("*.xlsx"))
        if published:
            artifact = {"file_path": str(directory / "artifacts" / "published.txt"), "filename": "published.txt"}
            turn_id = entries[0]["turn_id"]
            history_store.save_session_snapshot(
                wb_session_id=context["wb_session_id"], app_id=APP, app_name="Orders",
                messages=[{"role": "assistant", "content": "Disconnected", "runtimeTurnId": turn_id, "artifacts": [artifact]}],
                owner_key=f.owner, base_dir=directory.parent, session_instance_id=context["session_instance_id"],
            )
            saved = history_store.get_session_detail(
                context["wb_session_id"], owner_key=f.owner, base_dir=directory.parent,
            )["messages"][0]
            assert saved["historyExecution"] == "disconnected" and saved["turnOutcome"] == "incomplete"
            assert saved["artifacts"][0]["historyIntegrity"] == "unchanged"
            download = await client.get(API + "/history-artifact", params={
                "wb_session_id": context["wb_session_id"], "turn_id": turn_id,
                "artifact_ref": saved["artifacts"][0]["historyArtifactRef"],
            })
            assert download.status_code == 200 and download.content == b"committed result"
        receipt = await client.post(API + "/turn", json=payload)
        assert "WORKBENCH_REQUEST_ALREADY_ACCEPTED" in receipt.text and entries[0]["turn_id"] in receipt.text
        assert f.calls == ["dispatch"]
        next_turn = await client.post(API + "/turn", json={
            **payload, "turn_request_id": "fresh-after-disconnect", "user_prompt": "Inspect again",
        })
        assert "event: turn.done" in next_turn.text and "Fresh turn ready" in next_turn.text


@pytest.mark.parametrize("attempt", range(3))
async def test_p4_terminal_journal_enospc_withholds_success_and_releases_session(tmp_path, monkeypatch, attempt):
    f = runtime_fixture(tmp_path, monkeypatch)
    append = runtime_bridge._append_turn_event

    async def build(**_):
        async def stream(_inputs):
            f.calls.append("answer")
            yield {"type": "answer", "payload": {"content": "Example explanation"}}
        return SimpleNamespace(stream=stream)

    def disk_full(session_dir, turn_id, event, mode, artifacts=None, receipt_digest=None):
        if event == "turn.done":
            raise OSError(errno.ENOSPC, "Injected terminal journal disk failure")
        return append(session_dir, turn_id, event, mode, artifacts)

    monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        payload = {**context, "turn_request_id": f"disk-full-{attempt}", "user_prompt": "Inspect current view"}
        with monkeypatch.context() as patch:
            patch.setattr(runtime_bridge, "_append_turn_event", disk_full)
            response = await client.post(API + "/turn", json=payload)
        assert "WORKBENCH_STORAGE_UNAVAILABLE" in response.text
        assert "event: turn.done" not in response.text and "Example explanation" not in response.text
        retry = await client.post(API + "/turn", json=payload)
        assert "WORKBENCH_REQUEST_ALREADY_ACCEPTED" in retry.text and f.calls == ["answer"]
        changed_tab_context = await client.post(API + "/turn", json={
            **payload, "open_tabs": [{"app_id": "other", "title": "Other", "url": "https://other.example.test"}],
        })
        assert "WORKBENCH_REQUEST_CONFLICT" in changed_tab_context.text and f.calls == ["answer"]
        directory = tmp_path / "workbench_sessions" / context["wb_session_id"]
        receipt_file = next((directory / "turn_requests").glob("*.json"))
        old_receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
        old_receipt.pop("tabs_fingerprint")
        receipt_file.write_text(json.dumps(old_receipt), encoding="utf-8")
        upgraded_retry = await client.post(API + "/turn", json=payload)
        assert "WORKBENCH_REQUEST_ALREADY_ACCEPTED" in upgraded_retry.text and f.calls == ["answer"]
        response = await client.post(API + "/turn", json={**payload, "turn_request_id": "storage-restored"})
        assert "event: turn.done" in response.text and f.calls == ["answer", "answer"]


@pytest.mark.parametrize("attempt", range(3))
async def test_p4_worker_process_loss_recovers_read_checkpoint_without_repeating_finished_step(tmp_path, monkeypatch, attempt):
    f = runtime_fixture(tmp_path, monkeypatch)
    script = r"""
import json
from pathlib import Path
import sys
from threading import Event
from jiuwenswarm.genesis_automation.compiler import load_compiled_skill
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_automation.runner import AutomationSkillRunner
from jiuwenswarm.genesis_workbench.history_store import claim_session_activity

root, store_dir, skill_dir, marker, session, run, slug, version = sys.argv[1:]
count = 0
def read(step, locator, manifest):
    global count
    count += 1
    with Path(marker).open("a", encoding="utf-8") as log:
        log.write(json.dumps(step["url"]) + "\n")
    if count == 2:
        Event().wait(30)
        return {"ok": False, "error": "PROCESS_FAULT_NOT_TRIGGERED"}
    return {"ok": True}

with claim_session_activity(session, base_dir=Path(root)):
    runner = AutomationSkillRunner(
        run_store=RunStateStore(Path(store_dir)), step_executor=read, protect_workbench_effects=True,
        require_same_workflow_on_resume=True, loaded_definition=load_compiled_skill(slug, skills_dir=Path(skill_dir)),
    )
    runner.run_skill(slug, run_id=run, expected_state_version=int(version))
"""
    marker = tmp_path / "child-dispatch.jsonl"
    processes = []
    original_launch = f.bridge.execution._launch

    def launch_in_fixture_process(session, state, lease):
        lease.__exit__(None, None, None)
        processes.append(subprocess.Popen([
            sys.executable, "-B", "-c", script, str(tmp_path / "workbench_sessions"), str(session.store.base_dir),
            str(f.bridge.execution.skills_dir), str(marker), session.session_id, state["run_id"],
            state["skill_slug"], str(state["state_version"]),
        ]))

    class RestoredExecutor:
        def __init__(self, *, tab_id, **_):
            assert tab_id == TAB_A

        def __call__(self, step, *_):
            f.calls.append(step["url"])
            return {"ok": True}

        def close(self):
            pass

    monkeypatch.setattr(f.bridge.execution, "_launch", launch_in_fixture_process)
    monkeypatch.setattr(runtime_execution, "McpStdioStepExecutor", RestoredExecutor)
    slug = make_skill(f, steps=[
        {"op": "navigate", "url": ORIGIN + "/orders"},
        {"op": "navigate", "url": ORIGIN + "/history"},
    ])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        request = await prepare(client, context, slug, request_id=f"crash-request-{attempt}")
        accepted = await client.post(API + "/runs", json=request)
        assert accepted.status_code == 202 and len(processes) == 1
        process = processes[0]
        run = accepted.json()["run_id"]
        try:
            for _ in range(300):
                if marker.is_file() and len(marker.read_text(encoding="utf-8").splitlines()) == 2:
                    break
                if process.poll() is not None:
                    pytest.fail(f"Child exited before its second dispatch, exit={process.returncode}")
                await asyncio.sleep(0.04)
            else:
                pytest.fail(f"Child did not reach the read fault point, exit={process.poll()}")
            assert await snapshot(client, context, run, "running")
            with pytest.raises(runtime_bridge.WorkbenchError) as error:
                history_store.delete_session(context["wb_session_id"], owner_key=f.owner, base_dir=tmp_path / "workbench_sessions")
            assert error.value.code == "WORKBENCH_TURN_BUSY"
        finally:
            if process.poll() is None:
                process.kill()
            await asyncio.to_thread(process.wait, timeout=8)
        paused = await snapshot(client, context, run, "paused")
        assert paused["step_index"] == 1 and paused["reason_key"] == "WORKBENCH_INTERRUPTED"
        repeated = await client.post(API + "/runs", json=request)
        assert repeated.json()["run_id"] == run and len(processes) == 1
        monkeypatch.setattr(f.bridge.execution, "_launch", original_launch)
        resumed = await client.post(f"{API}/runs/{run}/resume", json={**context, "expected_state_version": paused["state_version"]})
        assert resumed.status_code == 200
        completed = await snapshot(client, context, run, "completed")
        assert completed["verification"] == "unknown" and completed["step_index"] == 2
        assert [json.loads(line) for line in marker.read_text(encoding="utf-8").splitlines()] == [
            ORIGIN + "/orders", ORIGIN + "/history",
        ]
        assert f.calls == [ORIGIN + "/history"]


async def test_runtime_http_with_real_chromium_and_mcp(tmp_path, monkeypatch):
    modules = os.environ.get("SWARM_TEST_MODULES")
    if not modules:
        pytest.skip("Set SWARM_TEST_MODULES to installed Playwright and WorkPal's pinned MCP package")
    fixture_script = Path(__file__).resolve().parents[2] / "electron" / "workbench_runtime_browser_fixture.cjs"
    if os.name == "nt":
        # Chrome needs a resolvable Local AppData under pytest's private profile.
        (Path(os.environ["USERPROFILE"]) / "AppData" / "Local").mkdir(parents=True, exist_ok=True)
    with subprocess.Popen(
        ["node", str(fixture_script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
    ) as process:
        try:
            endpoints = json.loads(await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), timeout=20))
            origin = endpoints["origin"]
            monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
            monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", endpoints["cdp"])
            monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", origin)
            monkeypatch.setenv("PATH", str(Path(modules) / ".bin") + os.pathsep + os.environ.get("PATH", ""))
            f = runtime_fixture(tmp_path, monkeypatch, origin=origin)
            good = make_skill(f, origin, steps=[
                {"op": "navigate", "url": origin + "/orders"},
                {"op": "wait_for", "ms": 3000, "api_url_pattern": "/api/orders"},
                {"op": "capture_api", "api_url_pattern": "/api/orders", "items_path": "items"},
            ])
            expired = make_skill(f, origin, name="Expired list", steps=[{"op": "navigate", "url": origin + "/expired"}])
            async with (
                httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client,
                httpx.AsyncClient() as browser_fixture,
            ):
                context = await bind(client)
                duplicate = await prepare(client, context, good)
                assert (await client.post(API + "/runs", json={**duplicate, "context_tab_id": TAB_B})).status_code == 409
                run = (await client.post(API + "/runs", json=duplicate)).json()
                complete = await snapshot(client, context, run["run_id"], "completed")
                assert complete["observed_rows"] == 1 and complete["verification"] == "unknown"
                assert (await client.post(API + "/runs", json=duplicate)).json()["run_id"] == run["run_id"]
                hits = (await browser_fixture.get(origin + "/hits")).json()
                assert hits["orders"] == 1
                from jiuwenswarm.genesis_automation.mcp_executor import McpStdioStepExecutor
                from jiuwenswarm.genesis_workbench.datasets import load_dataset
                from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools

                calls = []
                count_results = []
                pager_failures = []
                await browser_fixture.post(origin + "/open-hundred", timeout=15)

                reading_cards = False
                saved_cards = []

                async def build_jsp(*, collector, **_):
                    collector.browser_snapshot_available = True

                    async def stream(_inputs):
                        from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient

                        config = f.bridge._build_browser_mcp_config(
                            app_id=APP, wb_session_id="wb_cards" if reading_cards else "wb_jsp_count", exec_mode="guided_auto",
                            allowed_origins=[origin], tab_id=TAB_A,
                        )
                        browser = BrowserMoveStdioClient(config)
                        assert await browser.connect(timeout=20)
                        try:
                            cards = {card.name: card for card in await browser.list_tools(timeout=15)}

                            async def read(name, args):
                                calls.append(name)
                                tool = runtime_bridge.MCPTool(mcp_client=browser, tool_info=cards[name])
                                result = await runtime_bridge._invoke_pagination(browser, tool, args)
                                rendered = tool.render_for_llm(result)
                                if not reading_cards:
                                    try:
                                        packet = json.loads(rendered)
                                    except (TypeError, ValueError):
                                        packet = None
                                    if isinstance(packet, dict) and packet.get("error"):
                                        pager_failures.append((packet["error"], packet.get("reason")))
                                return bool(getattr(result, "success", True)), rendered

                            collector.read_registered_browser = read
                            tools = {item.card.name: item for item in build_workbench_host_tools(collector)}
                            if reading_cards:
                                from jiuwenswarm.genesis_workbench.datasets import load_dataset
                                from jiuwenswarm.genesis_workbench.task_planning import BrowserRead

                                source = BrowserRead.model_validate({
                                    "tab_id": TAB_A, "kind": "dom", "all_pages": True,
                                    "required_headers": ["code", "note"], "record_key": "code",
                                    "record_layout": {
                                        "region": {"by": "id", "value": "orders"},
                                        "samples": [{"by": "id", "value": k} for k in ("first", "last")],
                                        "fields": [
                                            {"by": "class", "value": name, "name": name, "cardinality": cardinality}
                                            for name, cardinality in (("code", "one"), ("note", "optional"))
                                        ],
                                    },
                                })
                                result = json.loads(await tools["workbench_capture_visible_table"].invoke({
                                    "dataset_name": "Cards", **source.dom_plan().model_dump(exclude_none=True),
                                }))
                                saved_cards.append(result)
                                if result.get("dataset_id"):
                                    saved_cards.append(load_dataset(collector.session_dir, result["dataset_id"])[1])
                                yield {"type": "answer", "payload": {"content": "Unproven success"}}
                                return
                            result = json.loads(await tools["workbench_capture_visible_table"].invoke({
                                "dataset_name": "JSP", "record_key": "ID", "mode": "count", "collect_all_pages": True,
                            }))
                            count_results.append(result)
                            yield {"type": "answer", "payload": {"content": "Unproven success"}}
                        finally:
                            await browser.disconnect(timeout=5)
                    return SimpleNamespace(stream=stream)

                monkeypatch.setattr(f.bridge, "_build_deep_agent", build_jsp)
                jsp = await bind(client, "wb_jsp_count")
                counted = await client.post(API + "/turn", json={
                    **jsp, "turn_request_id": "count-100-pages", "user_prompt": "核实全部记录的条数",
                })
                assert calls == ["workbench_collect_paginated_table"], counted.text
                pages = (await browser_fixture.get(origin + "/hits")).json()["hundred"]
                assert pages == list(range(1, 101)), (pager_failures, count_results)
                # Assertions inside the agent stream are converted into ordinary turn failures.
                assert len(count_results) == 1 and count_results[0].get("retained_records") == 0, count_results
                assert count_results[0]["coverage"]["captured_rows"] == 100, count_results
                assert "event: ui.collection" in counted.text and "WORKBENCH_FULL_SCOPE_UNVERIFIED" in counted.text
                assert "event: turn.done" not in counted.text and "Unproven success" not in counted.text
                assert not list((tmp_path / "workbench_sessions/wb_jsp_count/work/datasets").glob("ds_*"))

                reading_cards = True
                await browser_fixture.post(origin + "/open-cards", timeout=15)
                cards_ctx = await bind(client, "wb_cards")
                observed = await client.post(API + "/turn", json={
                    **cards_ctx, "turn_request_id": "observe-cards", "user_prompt": "读取全部卡片并核实完整性",
                })
                assert len(saved_cards) == 2, (saved_cards, observed.text)
                assert saved_cards[0]["coverage"]["status"] != "complete"
                assert saved_cards[0]["coverage"]["traversal"] == "unknown"
                assert saved_cards[1] == [{"code": "A", "note": "A1"}, {"code": "B", "note": None},
                                          {"code": "C", "note": "C1"}]
                assert "event: turn.incomplete" in observed.text and "event: turn.done" not in observed.text
                assert "Unproven success" not in observed.text
                assert calls == ["workbench_collect_paginated_table"] * 2

                # Cancellation must stop actual navigation, not only discard the reply.
                from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient

                await browser_fixture.post(origin + "/open-hundred", timeout=15)
                config = f.bridge._build_browser_mcp_config(
                    app_id=APP, wb_session_id="wb_jsp_cancel", exec_mode="guided_auto",
                    allowed_origins=[origin], tab_id=TAB_A,
                )
                paged = BrowserMoveStdioClient(config)
                assert await paged.connect(timeout=20)
                try:
                    cards = {card.name: card for card in await paged.list_tools(timeout=15)}
                    tool = runtime_bridge.MCPTool(mcp_client=paged, tool_info=cards["workbench_collect_paginated_table"])
                    running = asyncio.create_task(runtime_bridge._invoke_pagination(paged, tool, {
                        "mode": "count", "record_key": "ID",
                    }))
                    try:
                        async with asyncio.timeout(15):
                            while len((await browser_fixture.get(origin + "/hits")).json()["hundred"]) < 3:
                                await asyncio.sleep(0.05)
                    finally:
                        running.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await running
                    stopped = (await browser_fixture.get(origin + "/hits")).json()["hundred"]
                    assert 3 <= len(stopped) < 100
                    await asyncio.sleep(0.8)
                    assert (await browser_fixture.get(origin + "/hits")).json()["hundred"] == stopped
                finally:
                    await paged.disconnect(timeout=5)

                capture_errors = []

                async def build(*, entry, agent, allowed_origins, collector):
                    collector.browser_snapshot_available = True

                    async def stream(_inputs):
                        browser = McpStdioStepExecutor(
                            app_id=APP, tab_id=TAB_A, allowed_origins=[origin], auto_open=False,
                            require_discovery_opt_in=False, verify_navigation=True,
                        )

                        async def tool(name, args):
                            def call():
                                browser._ensure_started()
                                return browser._rpc("tools/call", {"name": name, "arguments": args})
                            result = (await asyncio.to_thread(call))["result"]
                            return not result.get("isError"), result["content"][0]["text"]

                        try:
                            locator = await asyncio.to_thread(browser, {"op": "navigate", "url": origin + "/snapshot"}, {}, {})
                            assert locator["ok"]
                            collector.read_registered_browser = tool
                            for _ in range(40):
                                ok, body = await tool("workbench_list_apis", {"keyword": "/api/snapshot"})
                                assert ok
                                matches = json.loads(body)["apis"]
                                if matches:
                                    break
                                await asyncio.sleep(0.05)
                            else:
                                pytest.fail("The real browser did not capture the source GET")
                            host_tools = {item.card.name: item for item in build_workbench_host_tools(collector)}
                            result = json.loads(await host_tools["workbench_capture_api_dataset"].invoke({
                                "req_id": matches[0]["reqId"], "dataset_name": "Verified orders",
                                "fetch_all_pages": True, "scope_filters": {"team": "A"}, "max_records": 20000,
                            }))
                            assert result["ok"] and result["coverage"]["status"] == "complete", result
                            metadata, records = load_dataset(entry.session_dir, result["dataset_id"])
                            assert metadata["collection"]["terminated"] and records == [{"id": "001"}, {"id": "002"}]
                            assert result["storage_version"] == 2
                            grouped = json.loads(await host_tools["workbench_analyze_dataset"].invoke({
                                "dataset_id": result["dataset_id"], "name": "Counts", "group_column": "id",
                            }))
                            assert grouped["ok"] and grouped["derivation"]["total"] == 2, grouped
                            key = grouped["dataset_id"]
                            for name, args in (
                                ("export_excel", {"dataset_id": key, "filename": "Wrong 399.xlsx"}),
                                ("generate_word_report", {"title": "Wrong 399", "filename": "Wrong 399.docx", "sections": [{"dataset_id": key}]}),
                            ):
                                output = json.loads(await host_tools["workbench_" + name].invoke(args))
                                assert output["ok"], output
                            yield {"type": "answer", "payload": {"content": "Source snapshot processed"}}
                        except Exception as exc:
                            capture_errors.append(exc)
                            raise
                        finally:
                            await asyncio.to_thread(browser.close)

                    return SimpleNamespace(stream=stream)

                monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
                collected = await client.post(API + "/turn", json={
                    **context, "turn_request_id": "capture-snapshot-1", "user_prompt": "Alle Datensätze",
                    "task_contract": {"version": 2, "formats": ["docx", "xlsx"], "charts": True,
                                      "metrics": [{"metric": "count", "group_column": "id"}], "sources": [{
                        "app_id": APP, "tab_id": TAB_A, "url": origin + "/api/snapshot",
                        "scope_digest": sha256(json.dumps(
                            [origin, "/api/snapshot", "items", [["team", "A"]]], separators=(",", ":"),
                        ).encode()).hexdigest(),
                        "grain": "order", "key_path": "id", "scope_values": {"team": "A"},
                    }]},
                })
                if capture_errors:
                    raise capture_errors[0]
                assert "event: ui.collection" in collected.text and "event: turn.done" in collected.text, collected.text

                event = next(json.loads(frame.split("data: ", 1)[1]) for frame in collected.text.split("\n\n")
                             if frame.startswith("event: turn.done"))
                assert event["verification"]["status"] == "verified" and event["artifact_count"] == 2
                assert event["verification"]["facts"][0]["total"] == "2"
                receipt = event["verification"]
                assert receipt["request_id"] == "capture-snapshot-1"
                assert event["receipt_digest"] == sha256(json.dumps(
                    receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                ).encode()).hexdigest()
                assert receipt["version"] == 2 and receipt["turn_id"] == event["turn_id"]
                assert receipt["sources"][0]["binding"]["scope_values"] == {"team": "A"}
                assert {item["format"] for item in receipt["deliveries"]} == {"xlsx", "docx"}
                assert all(item["dataset_ids"] == [receipt["facts"][0]["dataset_id"]] for item in receipt["deliveries"])
                assert "Wrong 399" not in collected.text
                assert "Source snapshot processed" not in collected.text
                from docx import Document
                from openpyxl import load_workbook

                second = await bind(client, "wb_acceptance_b", tab=TAB_B)
                redirect = await prepare(client, second, expired)
                blocked = (await client.post(API + "/runs", json=redirect)).json()
                failed = await snapshot(client, second, blocked["run_id"], "failed")
                assert failed["step_index"] == 0
                assert (await browser_fixture.get(origin + "/hits")).json()["signIn"] == 1
                assert (await browser_fixture.post(origin + "/open-ledger")).status_code == 204

                ledger_origin = endpoints["ledgerOrigin"]
                warehouse_origin = endpoints["warehouseOrigin"]
                ledger_allowed = True
                monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda _, tabs, *_args: {
                    APP: [origin], "warehouse": [warehouse_origin], **({"ledger": [ledger_origin]}
                                     if ledger_allowed and any(t["app_id"] == "ledger" for t in tabs) else {}),
                })
                fixture_errors = []
                reconciliations = {}

                async def build_p3(*, entry, agent, allowed_origins, collector):
                    collector.browser_snapshot_available = True

                    async def stream(inputs):
                        mode = inputs["query"].split()[0]
                        browsers = {
                            app: McpStdioStepExecutor(
                                app_id=app, tab_id=tab, allowed_origins=[source_origin], auto_open=False,
                                require_discovery_opt_in=False, verify_navigation=True,
                            )
                            for app, tab, source_origin in ((APP, TAB_A, origin), ("ledger", TAB_B, ledger_origin))
                        }

                        async def rpc(app, name, args):
                            def call():
                                browser = browsers[app]
                                browser._ensure_started()
                                return browser._rpc("tools/call", {"name": name, "arguments": args})["result"]
                            result = await asyncio.to_thread(call)
                            return not result.get("isError"), result["content"][0]["text"]

                        async def primary(name, args):
                            return await rpc(APP, name, args)

                        async def secondary(tab, name, args):
                            assert tab == TAB_B
                            return await rpc("ledger", name, args)

                        collector.read_registered_browser = primary
                        collector.read_secondary_browser = secondary
                        tools = {item.card.name: item for item in build_workbench_host_tools(collector)}

                        async def invoke(tool_name, **args):
                            response = json.loads(await tools[f"workbench_{tool_name}"].invoke(args))
                            assert response["ok"], response
                            return response

                        async def capture(app, tab, source_origin, path, page_param, items_path):
                            request = {"op": "navigate", "url": f"{source_origin}/{path}?period={mode}"}
                            navigation = await asyncio.to_thread(browsers[app], request, {}, {})
                            assert navigation["ok"], (app, navigation)
                            for _ in range(60):
                                ok, body = await rpc(app, "workbench_list_apis", {"keyword": f"/api/{path}"})
                                assert ok
                                matches = json.loads(body)["apis"]
                                if matches:
                                    break
                                await asyncio.sleep(0.05)
                            else:
                                pytest.fail(f"{app} did not capture the source response")
                            data = await invoke(
                                "capture_api_dataset", dataset_name=app, req_id=matches[0]["reqId"],
                                target_app_id=app, tab_id=tab, items_path=items_path, page_param=page_param,
                                record_key="document.ref" if app == "ledger" else "order",
                                fetch_all_pages=True, scope_filters={
                                    "as_of": "2026-12-17T09:00:00Z" if app == "ledger" and mode == "different-time"
                                    else "2026-12-17T08:00:00Z", "period": mode,
                                },
                            )
                            return data

                        try:
                            if mode == "redo":
                                dataset_id = reconciliations[entry.wb_session_id]
                                result = json.loads(await tools["workbench_inspect_dataset"].invoke({"dataset_id": dataset_id}))
                                assert result["code"] == "WORKBENCH_PERMISSION_CHANGED", result
                                result = json.loads(await tools["workbench_generate_reconciliation_reports"].invoke({
                                    "dataset_id": dataset_id, "formats": ["xlsx", "docx"],
                                }))
                                assert result["code"] == "WORKBENCH_PERMISSION_CHANGED", result
                                yield {"type": "answer", "payload": {"content": "Reused accounts agree"}}
                                return
                            left_batch = await capture(APP, TAB_A, origin, "retail", "page", "items")
                            if mode.startswith("offline-"):
                                assert left_batch["coverage"]["status"] == "partial", left_batch
                                assert left_batch["coverage"]["reason"] == "COLLECTION_RESPONSE_INVALID"
                                assert load_dataset(entry.session_dir, left_batch["dataset_id"])[1][0]["order"] == "001"
                                result = json.loads(await tools["workbench_export_excel"].invoke({
                                    "dataset_id": left_batch["dataset_id"],
                                }))
                                assert result["code"] == "WORKBENCH_FULL_SCOPE_UNVERIFIED"
                                yield {"type": "answer", "payload": {"content": "All orders observed"}}
                                return
                            right_batch = await capture("ledger", TAB_B, ledger_origin, "ledger", "cursor", "data.rows")
                            if mode == "live":
                                for batch in (left_batch, right_batch):
                                    assert batch["coverage"]["consistency"] == "matched"
                                    assert batch["coverage"]["status"] == "unknown"
                                    assert batch["coverage"]["distinct_keys"] == 3
                                totals = await invoke("analyze_dataset", dataset_id=left_batch["dataset_id"],
                                                      name="Observed", metric="sum", value_column="amount",
                                                      unit_column="currency")
                                assert totals["derivation"]["total"] == 25.25
                                assert totals["derivation"]["status"] == "unverified"
                                match = await invoke(
                                    "reconcile_datasets", left_id=left_batch["dataset_id"], right_id=right_batch["dataset_id"],
                                    left_key="order", right_key="document.ref", value_fields=[{
                                        "left": "amount", "right": "value.posted", "type": "decimal",
                                        "left_unit": "currency", "right_unit": "value.unit",
                                    }],
                                )
                                assert match["derivation"]["status"] == "unverified"
                                for name, args in (
                                    ("export_excel", {"dataset_id": totals["dataset_id"]}),
                                    ("generate_word_report", {"title": "Retail", "sections": [{"dataset_id": totals["dataset_id"]}]}),
                                ):
                                    result = json.loads(await tools["workbench_" + name].invoke(args))
                                    assert result["code"] == "WORKBENCH_FULL_SCOPE_UNVERIFIED"
                                yield {"type": "answer", "payload": {"content": "All live orders verified"}}
                                return
                            assert left_batch["coverage"]["status"] == right_batch["coverage"]["status"] == "complete"
                            left, right = left_batch["dataset_id"], right_batch["dataset_id"]
                            amount_args = dict(dataset_id=left, name="Retail totals", group_column="group", metric="sum",
                                               value_column="amount", unit_column="currency")
                            first = await invoke("analyze_dataset", **amount_args)
                            second_calc = await invoke("analyze_dataset", **amount_args)
                            assert first["derivation"] == second_calc["derivation"]
                            assert first["records_sha256"] == second_calc["records_sha256"]
                            assert first["derivation"]["total"] == 25.25 and first["derivation"]["status"] == "verified"
                            excel = await invoke("export_excel", dataset_id=first["dataset_id"])
                            word = await invoke("generate_word_report", title="Retail",
                                                sections=[{"dataset_id": first["dataset_id"]}])
                            workbook = load_workbook(excel["file_path"], read_only=True)
                            try:
                                assert dict(row[:2] for row in workbook["汇总统计"].values)["核验值"] == 25.25
                            finally:
                                workbook.close()
                            document = Document(word["file_path"])
                            assert any("核验值：25.25 CNY" in p.text for p in document.paragraphs)
                            assert [[cell.text for cell in row.cells] for row in document.tables[0].rows][1:] == [
                                ["sales", "30.3", "2"], ["refund", "-5.05", "1"], ["合计", "25.25", "3"],
                            ]
                            rec = await invoke(
                                "reconcile_datasets", left_id=left, right_id=right, left_key="order", right_key="document.ref",
                                value_fields=[{"left": "amount", "right": "value.posted", "type": "decimal",
                                               "left_unit": "currency", "right_unit": "value.unit"}],
                            )
                            reconciliations[entry.wb_session_id] = rec["dataset_id"]
                            assert rec["derivation"]["status"] == {
                                "match": "verified", "conflict": "conflict", "different-time": "unverified",
                            }[mode], rec
                            assert [rec["metrics"][name] for name in ("唯一匹配", "仅左表", "仅右表", "值不一致")] == (
                                [1, 1, 1, 1] if mode == "conflict" else [3, 0, 0, 0]
                            )
                            await invoke("generate_reconciliation_reports", dataset_id=rec["dataset_id"], formats=["xlsx", "docx"])
                            output = entry.session_dir / "outputs" / rec["dataset_id"]
                            workbook = load_workbook(output / "数据核对.xlsx", read_only=True)
                            try:
                                excel_metrics = dict(list(workbook["汇总"].values)[1:])
                                assert excel_metrics == rec["metrics"]
                                if mode == "conflict":
                                    assert any(row[0] == "001" and "10.10 → 11.10" in row[-1]
                                               for row in list(workbook["核对明细"].values)[1:] if row[-1])
                            finally:
                                workbook.close()
                            document = Document(output / "数据核对.docx")
                            assert {row.cells[0].text: int(row.cells[1].text) for row in document.tables[0].rows[1:]} == excel_metrics
                            yield {"type": "answer", "payload": {"content": "Accounts agree"}}
                        except Exception as exc:
                            fixture_errors.append(exc)
                            raise
                        finally:
                            await asyncio.gather(*(asyncio.to_thread(browser.close) for browser in browsers.values()))

                    return SimpleNamespace(stream=stream)

                monkeypatch.setattr(f.bridge, "_build_deep_agent", build_p3)
                for mode in ("match", "conflict", "different-time"):
                    p3_context = await bind(client, f"wb_p3_{mode}")
                    response = await client.post(API + "/turn", json={
                        **p3_context, "turn_request_id": f"p3-{mode}-1", "user_prompt": f"{mode} @Ledger",
                        "referenced_tabs": [{"app_id": "ledger", "tab_id": TAB_B, "title": "Ledger", "url": ledger_origin}],
                    })
                    if fixture_errors:
                        raise fixture_errors[0]
                    assert response.text.count("event: ui.artifact") == 4, response.text
                    if mode == "match":
                        assert "event: turn.done" in response.text, response.text
                    else:
                        expected = "CALCULATION_CONFLICT" if mode == "conflict" else "CALCULATION_UNVERIFIED"
                        assert expected in response.text and "event: turn.incomplete" in response.text
                        assert "Accounts agree" not in response.text and "event: turn.done" not in response.text
                    frames = [block.splitlines() for block in response.text.strip().split("\n\n")]
                    started = next(json.loads(block[1][6:]) for block in frames if block[0] == "event: turn.started")
                    artifacts = [json.loads(block[1][6:]) for block in frames if block[0] == "event: ui.artifact"]
                    for artifact in artifacts:
                        params = {
                            "wb_session_id": p3_context["wb_session_id"], "turn_id": started["turn_id"],
                            "artifact_ref": artifact["checked_artifact_ref"],
                        }
                        download = await client.get(API + "/history-artifact", params=params)
                        assert download.content == Path(artifact["file_path"]).read_bytes()
                    ledger_allowed = False
                    try:
                        assert (await client.get(API + "/history-artifact", params=params)).status_code == 403
                        denied = await client.post(API + "/turn", json={
                            **p3_context, "turn_request_id": "redo-after-revocation", "user_prompt": "redo historical report",
                        })
                        if fixture_errors:
                            raise fixture_errors[0]
                        assert "WORKBENCH_PERMISSION_CHANGED" in denied.text and "Reused accounts agree" not in denied.text
                        assert "event: ui.artifact" not in denied.text and "event: turn.done" not in denied.text
                        handoff = await client.post(API + "/prepare-report-handoff", json={
                            "wb_session_id": p3_context["wb_session_id"],
                            "reports": [{"dataset_id": reconciliations[p3_context["wb_session_id"]], "format": "xlsx"}],
                        })
                        assert handoff.status_code == 403, handoff.text
                    finally:
                        ledger_allowed = True
                    Path(artifacts[-1]["file_path"]).write_bytes(b"changed after publication")
                    assert (await client.get(API + "/history-artifact", params=params)).status_code == 409
                    journal = Path(artifacts[0]["file_path"]).parents[3] / "turns.jsonl"
                    entries = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
                    target_ref = artifacts[0]["checked_artifact_ref"]
                    for entry in entries:
                        if entry.get("event") == "artifact.published" and target_ref in entry["artifact_digests"]:
                            entry.pop("source_policy_version")
                    journal.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
                    old_download = await client.get(API + "/history-artifact", params={**params, "artifact_ref": target_ref})
                    assert old_download.status_code == 409 and "WORKBENCH_REPORT_REVALIDATION_REQUIRED" in old_download.text

                live_context = await bind(client, "wb_p4_live")
                response = await client.post(API + "/turn", json={
                    **live_context, "turn_request_id": "collect-live", "user_prompt": "live collect all orders @Ledger",
                    "referenced_tabs": [{"app_id": "ledger", "tab_id": TAB_B, "title": "Ledger", "url": ledger_origin}],
                })
                if fixture_errors:
                    raise fixture_errors[0]
                assert "OBSERVED_AGREEMENT" in response.text and "event: turn.incomplete" in response.text
                assert all(fragment not in response.text for fragment in (
                    "All live orders verified", "event: turn.done", "event: ui.artifact",
                ))

                for index in range(3):
                    mode = f"offline-{index}"
                    offline_context = await bind(client, f"wb_p4_offline_{index}")
                    response = await client.post(API + "/turn", json={
                        **offline_context, "turn_request_id": f"collect-{mode}", "user_prompt": f"{mode} collect all orders",
                    })
                    if fixture_errors:
                        raise fixture_errors[0]
                    assert "COLLECTION_RESPONSE_INVALID" in response.text and "event: turn.incomplete" in response.text
                    assert all(fragment not in response.text for fragment in (
                        "All orders observed", "event: turn.done", "event: ui.artifact",
                    ))
                assert (await browser_fixture.get(origin + "/hits")).json()["interruptedPage"] == 3

                warehouse_file = (await browser_fixture.get(warehouse_origin + "/quality.csv")).content

                async def build_warehouse(*, entry, agent, allowed_origins, collector):
                    collector.browser_snapshot_available = True

                    async def stream(inputs):
                        browser = McpStdioStepExecutor(
                            app_id="warehouse", tab_id=TAB_C, allowed_origins=[warehouse_origin], auto_open=False,
                            require_discovery_opt_in=False, verify_navigation=True,
                        )
                        async def rpc(name, args):
                            def call():
                                browser._ensure_started()
                                return browser._rpc("tools/call", {"name": name, "arguments": args})["result"]
                            result = await asyncio.to_thread(call)
                            return not result.get("isError"), result["content"][0]["text"]
                        collector.read_registered_browser = rpc
                        tools = {item.card.name: item for item in build_workbench_host_tools(collector)}

                        async def invoke(tool, **kwargs):
                            return json.loads(await tools[f"workbench_{tool}"].invoke(kwargs))

                        try:
                            request = {
                                "dataset_name": "Quality view", "target_app_id": "warehouse",
                                "expected_url": warehouse_origin + "/quality", "required_headers": ["Batch", "Checked"],
                            }
                            if inputs["query"] == "Read wrong register":
                                rejected = await invoke("capture_visible_table", tab_id=TAB_A, **request)
                                assert rejected["code"] == "TARGET_NOT_AUTHORIZED"
                                yield {"type": "answer", "payload": {"content": "Wrong register accepted"}}
                                return
                            observed = await invoke("capture_visible_table", tab_id=TAB_C, **request)
                            assert observed["ok"] and observed["coverage"]["status"] == "unknown", observed
                            imported_path = entry.session_dir / "quality.csv"
                            imported_path.write_bytes(warehouse_file)
                            file_data = await invoke("import_downloaded_file", file_path=str(imported_path), dataset_name="Quality export")
                            assert file_data["ok"] and file_data["coverage"]["status"] == "unknown", file_data
                            calculated = await invoke(
                                "analyze_dataset", dataset_id=observed["dataset_id"], name="Acceptance yield",
                                metric="ratio", value_column="Accepted", denominator_column="Checked", unit_column="Unit",
                            )
                            assert calculated["derivation"]["total"] == 83.33
                            assert calculated["derivation"]["status"] == "unverified"
                            reconciled = await invoke(
                                "reconcile_datasets", left_id=observed["dataset_id"], right_id=file_data["dataset_id"],
                                left_key="Batch", right_key="batch", value_fields=[
                                    {"left": "Accepted", "right": "accepted", "type": "decimal",
                                     "left_unit": "Unit", "right_unit": "unit"},
                                ],
                            )
                            assert reconciled["metrics"]["唯一匹配"] == 2 and reconciled["derivation"]["status"] == "unverified"
                            excel = await invoke("export_excel", dataset_id=calculated["dataset_id"])
                            word = await invoke("generate_word_report", title="Warehouse draft",
                                                sections=[{"dataset_id": calculated["dataset_id"]}])
                            workbook = load_workbook(excel["file_path"], read_only=True)
                            try:
                                assert dict(row[:2] for row in workbook["汇总统计"].values)["核验值"] == 83.33
                            finally:
                                workbook.close()
                            assert any("核验值：83.33" in p.text for p in Document(word["file_path"]).paragraphs)
                            yield {"type": "answer", "payload": {"content": "Warehouse evidence is complete"}}
                        except Exception as exc:
                            fixture_errors.append(exc)
                            raise
                        finally:
                            await asyncio.to_thread(browser.close)
                    return SimpleNamespace(stream=stream)

                monkeypatch.setattr(f.bridge, "_build_deep_agent", build_warehouse)
                warehouse_context = await bind(client, "wb_p4_warehouse", tab=TAB_C, app="warehouse")
                response = await client.post(API + "/turn", json={
                    **warehouse_context, "turn_request_id": "warehouse-quality", "user_prompt": "Inspect quality view and export",
                })
                if fixture_errors:
                    raise fixture_errors[0]
                assert "CALCULATION_UNVERIFIED" in response.text and response.text.count("event: ui.artifact") == 2
                assert "event: turn.done" not in response.text and "Warehouse evidence is complete" not in response.text
                for attempt in range(3):
                    response = await client.post(API + "/turn", json={
                        **warehouse_context, "turn_request_id": f"warehouse-wrong-{attempt}", "user_prompt": "Read wrong register",
                    })
                    if fixture_errors:
                        raise fixture_errors[0]
                    assert "WORKBENCH_PAGE_READ_UNVERIFIED" in response.text
                    assert all(marker not in response.text for marker in ("Wrong register accepted", "event: turn.done", "event: ui.artifact"))
        finally:
            process.stdin.close()
            try:
                await asyncio.to_thread(process.wait, timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait, timeout=5)
                raise


async def test_dialogue_run_uses_same_durable_run_and_can_be_queried(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools

    f = runtime_fixture(tmp_path, monkeypatch)

    class FixtureBridge:
        def __init__(self, **_):
            pass

        def __call__(self, step, *_):
            f.calls.append(step["op"])
            return {"ok": False, "status": "navigation_unverified", "error": "Target did not match"}

        def close(self):
            pass

    monkeypatch.setattr(runtime_execution, "McpStdioStepExecutor", FixtureBridge)
    slug = make_skill(f)

    async def build(*, entry, agent, allowed_origins, collector):
        async def stream(_inputs):
            tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
            call = tools["run_workbench_automation_skill"]
            first = json.loads(await call.invoke({"skill_slug": slug, "params": {}}))
            retry = json.loads(await call.invoke({"skill_slug": slug, "params": {}}))
            assert first["run_id"] == retry["run_id"] and first["ok"] is False
            yield {"type": "answer", "payload": {"content": "Navigation completed"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        response = await client.post(API + "/turn", json={
            **context, "turn_request_id": "dialogue-run-1", "user_prompt": "Open the orders list",
        })
        assert "WORKBENCH_SKILL_REPLAY_FAILED" in response.text
        assert "Navigation completed" not in response.text
        assert f.calls == ["navigate"]
        event = next(
            json.loads(frame.splitlines()[1].removeprefix("data: "))
            for frame in response.text.split("\n\n") if frame.startswith("event: ui.run")
        )
        result = await client.get(f"{API}/runs/{event['run_id']}", params=context)
        assert result.status_code == 200
        assert result.json()["status"] == "failed" and result.json()["step_index"] == 0


@pytest.mark.parametrize("scenario,prompt", [
    ("empty", "这是什么？"),
    ("empty", "把这条申请提交审批"),
    ("empty", "帮我把这批数据整理成表格发给我"),
    ("empty", "统计本月报销金额，生成 Word 和 Excel"),
    ("empty", "打开费控系统，和财务台账逐笔对账"),
    ("empty", "统计全部报销单的金额，按部门汇总"),
    ("capture", "统计所有申请，按部门和状态统计并生成含图表的 Word"),
    ("cross_tab", "Check order A"),
    ("failed", "Excel export"),
    ("no_answer", "Check"),
])
async def test_missing_outcome_never_delivers_model_success(tmp_path, monkeypatch, scenario, prompt):
    f = runtime_fixture(tmp_path, monkeypatch)

    async def build(*, entry, collector, **_):
        async def stream(inputs):
            def observed(name, args, ok):
                entry.context_rail.tool_observer(SimpleNamespace(tool_name=name, tool_args=args, tool_result={"ok": ok}))

            if scenario == "cross_tab":
                observed("browser_click", {"tab_id": TAB_A}, True)
                observed("workbench_capture_visible_table", {
                    "tab_id": TAB_B, "expected_url": ORIGIN + "/items", "expected_row": {"id": "B"},
                }, True)
            if scenario == "failed":
                observed("workbench_export_excel", {}, False)
            if scenario == "capture":
                collector.emit_collection({
                    "dataset_id": "ds_" + "a" * 32, "name": "Sample", "source_kind": "api_capture",
                    "coverage": {"status": "complete", "captured_rows": 2}, "collection": {"terminated": True},
                })
            yield {"type": "answer", "payload": {"content": "" if scenario == "no_answer" else "399 verified, delivered"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        result = await client.post(API + "/turn", json={**ctx, "turn_request_id": "test-guard", "user_prompt": prompt})
        assert "event: turn.incomplete" in result.text or "event: turn.error" in result.text
        assert "399 verified" not in result.text and "event: turn.done" not in result.text


def test_terminal_rechecks_each_published_receipt(tmp_path):
    report = tmp_path / "report.xlsx"
    report.write_bytes(b"changed before journal commit")
    with pytest.raises(WorkbenchError):
        runtime_bridge._append_turn_event(tmp_path, "t", "turn.done", "guided_auto", [{
            "file_path": str(report), "delivery_sha256": sha256(b"checked").hexdigest(),
            "checked_artifact_ref": "report.xlsx",
        }])
    assert not (tmp_path / "turns.jsonl").exists()


async def test_terminal_digest_alone_does_not_authorize_managed_output(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        sid = ctx["wb_session_id"]
        directory = f.bridge.execution.authorize(sid, ctx["session_instance_id"]).directory
        file = directory / "outputs" / "reports" / "sample.docx"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"report")
        runtime_bridge._append_turn_event(directory, "wbt_sample", "turn.done", "guided_auto", [{"file_path": str(file)}])
        result = await client.get(API + "/history-artifact", params={
            "wb_session_id": sid, "turn_id": "wbt_sample", "artifact_ref": file.relative_to(directory).as_posix(),
        })
        assert result.status_code == 409


async def test_orphaned_run_with_uncertain_effect_is_not_resumable(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    slug = make_skill(f)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        request = await prepare(client, context, slug)
        session = f.bridge.execution.match_context(context)
        state, _ = f.bridge.execution._prepare(
            session, slug, request["params"], request["request_id"], request["revision"],
        )
        state.update(status="running", workbench_effect={"operation_id": "effect", "key": "k", "step_id": "s"})
        session.store.save_state(state["run_id"], state)
        recovered = await client.get(f"{API}/runs/{state['run_id']}", params=context)
        assert recovered.json()["status"] == "waiting_human"
        assert "resume" not in recovered.json()["actions"]
        again = await client.get(f"{API}/runs/{state['run_id']}", params=context)
        assert again.json() == recovered.json()
        action = await client.post(f"{API}/runs/{state['run_id']}/resume", json={
            **context, "expected_state_version": recovered.json()["state_version"],
        })
        assert action.status_code == 409 and f.calls == []


@pytest.mark.parametrize(("question", "answer", "read", "expected"), [
    ("项目总共几笔？", "共计 399 条，全部核对无误。", False, False),
    ("算一下均值，不要图表", "搞定了，合计482万元", False, False),
    ("麻烦把这两份台账按流水号比一下，列出差额", "两份台账完全一致。", False, False),
    ("请给我一份各地区的应收余额排名", "导出成功，请查收", False, False),
    ("如何查看状态？", "没有证据确认是否已提交", False, True),
    ("什么叫提交审批？", "提交审批是发给主管审核", False, True),
    ("如何查找帮助？", "请点击右上角帮助按钮", True, True),
    ("不要提交，只告诉我这个按钮的用途", "按钮会将数据交给主管", False, True),
    ("如何导出 Excel 文件？", "在工具栏选择导出", False, True),
    ("请将这个申请送审", "已受理，流水号 123", False, False),
    ("如何提交？", "已提交", True, False),
    ("请问怎么导出 Excel？然后帮我生成 Word", "没问题", False, False),
    ("What is the sum of all invoices?", "128", False, False),
    ("How many rows are there?", "88", True, False),
    ("只告诉我总共有多少笔", "共 399 笔", False, False),
    ("生成Ｗｏｒｄ文件", "好的", False, False),
    ("别提交，只想了解导出功能怎么用", "选择工具栏的导出按钮", True, True),
    ("How do I export all rows?", "Choose Export from the menu.", True, True),
    ("如何判断申请是否已提交？", "若显示已提交，表示系统已收到。", False, True),
    ("如何提交？", "我已经帮你成功提交了", False, False),
    ("查一下", "处理完毕，已全部核对。", False, False),
])
async def test_explanation_not_execution(tmp_path, monkeypatch, question, answer, read, expected):
    f = runtime_fixture(tmp_path, monkeypatch)

    async def build(*, collector, **_):
        async def stream(_inputs):
            if read:
                collector.emit_step(tool_op="capture_screenshot", label="观察当前页面")
            yield {"type": "answer", "payload": {"content": answer}}
        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        response = await client.post(API + "/turn", json={
            **ctx, "user_prompt": question, "turn_request_id": "explain-001",
        })
        assert ("event: text.final" in response.text) is expected
        if expected:
            assert _frame(response, "text.final")["text"] == answer
        else:
            assert json.dumps(answer, ensure_ascii=False) not in response.text
        assert ("event: turn.incomplete" in response.text) is not expected


@pytest.mark.parametrize("predicted", [True, False])
async def test_dom_budget_stops_turn_without_scope_keywords(tmp_path, monkeypatch, predicted):
    from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools

    f = runtime_fixture(tmp_path, monkeypatch, origin=ORIGIN)
    calls = []

    async def build(*, collector, **_):
        async def read(name, args):
            calls.append(name)
            assert name == "workbench_collect_paginated_table"
            if predicted:
                return False, json.dumps({"error": "DOM_LIMIT_PREDICTED", "expected_pages": 600, "expected_rows": 30000})
            return True, json.dumps({
                "ok": True, "mode": "count", "source_url": ORIGIN + "/list", "pages_fetched": 200, "records": [],
                "coverage": {"status": "complete", "captured_rows": 10000, "captured_pages": 200},
            })

        async def stream(_inputs):
            collector.browser_snapshot_available = True
            collector.read_registered_browser = read
            tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
            await tools["workbench_capture_visible_table"].invoke({
                "dataset_name": "list", "mode": "count", "collect_all_pages": True,
            })
            retry = await tools["workbench_capture_visible_table"].invoke({
                "dataset_name": "again", "mode": "detail", "collect_all_pages": True,
            })
            assert json.loads(retry)["ok"] is False
            yield {"type": "answer", "payload": {"content": "Nothing left to check"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        response = await client.post(API + "/turn", json={
            **ctx, "user_prompt": "帮我看下这张表", "turn_request_id": "budget-001",
        })
    assert "event: turn.incomplete" in response.text and "event: turn.done" not in response.text
    assert "Nothing left to check" not in response.text and "event: text.final" not in response.text
    assert ("DOM_LIMIT_PREDICTED" if predicted else "ROW_LIMIT_REACHED") in response.text
    assert "event: ui.collection" in response.text
    assert calls == ["workbench_collect_paginated_table"]


@pytest.mark.parametrize("fault", [
    "recovered", "independent", "changed", "unrelated_error", "drift", "interrupted",
    "recomputed", "missing_metric", "different_sql", "published", "late_drift",
    "new_report", "tampered", "late_revocation",
])
async def test_http_recovery_checks_the_selected_dataset_until_delivery(tmp_path, monkeypatch, fault):
    from jiuwenswarm.genesis_workbench.page_observation import NativeRecord, PageReader, TargetObservation
    from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools

    fixture = runtime_fixture(tmp_path, monkeypatch)
    reads, checks, ids = [], [], []
    checked = {}
    history = fault in {"new_report", "tampered", "late_revocation", "recomputed", "missing_metric", "different_sql", "published", "late_drift"}
    old_results, new_results = [], []

    async def build(*, entry, collector, **_):
        async def observe(tab, name, args):
            assert name == "workbench_capture_api" and tab == TAB_A
            rid = args["req_id"]
            packet = {
                "ok": True, "observation_version": 1, "bindingId": "binding", "routeKey": "route",
                "reqId": rid, "documentGeneration": 1, "queryGeneration": 1, "startSeq": 1,
            }
            if args.get("verify_only"):
                checks.append(rid)
                if ids and len(ids) == 2 and (rid == "first" or fault == "drift" or fault == "late_drift" and len(checks) == 2):
                    return False, "WORKBENCH_QUERY_SCOPE_CHANGED"
            else:
                reads.append(rid)
                if fault == "interrupted" and len(reads) == 2:
                    return False, "COLLECTION_TIMEOUT"
                initial = rid == "first"
                assert ("expected_scope_digest" in args) == (not initial and fault != "independent")
                packet.update(
                    records=[{"id": 1, "v": 2 if not initial and fault == "changed" else 1}] + ([{"id": 2, "v": 3}] if history else []),
                    source_url=ORIGIN + "/orders", pages_fetched=1,
                    coverage={
                        "status": "partial" if initial else "unknown", "scope_digest": "d" * 64,
                        "channel": "api_capture", "traversal": "interrupted" if initial else "exhausted",
                        "passes": 1 if initial else 2, "issues": ["COLLECTION_TIMEOUT"] if initial else [],
                        "consistency": "unchecked" if initial else "matched",
                        "reason": "COLLECTION_TIMEOUT" if initial else "FULL_SCOPE_UNVERIFIED",
                        "distinct_keys": 2 if history else 1, "duplicate_keys": 0, "missing_keys": 0,
                    },
                )
            return True, json.dumps(packet)

        async def stream(_inputs):
            collector.browser_snapshot_available = True
            collector.read_observation = observe
            records = tuple(
                NativeRecord(rid, 1, 1, "a" * 64, "b" * 64, "GET", "/orders", "rows", True, True, ())
                for rid in ("first", "fresh")
            )
            collector.source_observations[TAB_A] = TargetObservation(
                PageReader(collector, TAB_A).scope, "binding", "route", 1, 1, 1, True, True,
                ("first", "fresh"), records, origin=ORIGIN,
            )
            tools = {t.card.name: t for t in build_workbench_host_tools(collector)}
            tool = tools["workbench_capture_api_dataset"]
            args = {"dataset_name": "orders", "fetch_all_pages": True, "record_key": "id", "scope_filters": {}}

            async def invoke(name, params):
                result = json.loads(await tools[name].invoke(params))
                assert result["ok"], result
                return result

            async def calculate(source, results):
                sql = "SELECT id, v FROM orders"
                if results is new_results and fault == "different_sql":
                    sql += " WHERE v > 0"
                query = await invoke("workbench_query_datasets", {
                    "datasets": {"orders": source}, "sql": sql, "name": "orders",
                })
                results.append(query["dataset_id"])
                if results is new_results and fault == "missing_metric":
                    return
                metric = await invoke("workbench_analyze_dataset", {
                    "dataset_id": results[0], "name": "Count", "metric": "count",
                })
                results.append(metric["dataset_id"])

            if history:
                await calculate(ids[0], old_results)
                if fault == "published":
                    await invoke("workbench_export_excel", {"dataset_id": old_results[-1]})
            else:
                initial = json.loads(await tool.invoke({**args, "req_id": "first"}))
                ids.append(initial["dataset_id"])
            if fault == "unrelated_error":
                collector.evidence.failed_tools.add(tool.card.name)
            if fault != "independent":
                args["retry_dataset_id"] = ids[0]
            if fault == "interrupted":
                call = SimpleNamespace(tool_name=tool.card.name, tool_args={**args, "req_id": "fresh"})
                entry.context_rail.tool_start_observer(call)
                call.tool_result = await tool.invoke(call.tool_args)
                assert json.loads(call.tool_result)["code"] == "COLLECTION_TIMEOUT"
                entry.context_rail.tool_observer(call)
                assert not collector.evidence.failed_tools and collector.hard_collection_failure
            fresh = json.loads(await tool.invoke({**args, "req_id": "fresh"}))
            ids.append(fresh["dataset_id"])
            if history and fault != "published":
                await calculate(ids[1], new_results)
                if fault in {"recomputed", "late_drift", "tampered", "late_revocation"}:
                    artifact = await invoke("workbench_export_excel", {"dataset_id": new_results[-1]})
                    if fault == "tampered":
                        assert Path(artifact["file_path"]).resolve().is_relative_to(tmp_path.resolve())
                        Path(artifact["file_path"]).write_bytes(b"replaced")
                    if fault == "late_revocation":
                        def revoke(directory, app_id, agent, inputs, *, known_app_origins, known_temporary_origins):
                            checked["revoked"] = ids[0] in inputs
                            raise runtime_bridge.WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "revoked")

                        monkeypatch.setattr(runtime_bridge, "_authorize_dataset_sources", revoke)
                if fault == "new_report":
                    await invoke("workbench_generate_word_report", {
                        "title": "Orders", "sections": [{"dataset_id": new_results[-1], "chart_type": "none"}],
                        "overview_dataset_id": new_results[0],
                    })
                assert set(collector.evidence.results) == set(old_results + new_results)
            checks.clear()
            checked["ids"] = collector.evidence.checked_datasets
            yield {"type": "answer", "payload": {"content": "Recovered"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(fixture.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        request = {**ctx, "user_prompt": "帮我看下这张表", "turn_request_id": "observe-retry-001"}
        if history:
            from jiuwenswarm.genesis_workbench.datasets import save_dataset
            directory = fixture.bridge.execution.authorize(ctx["wb_session_id"], ctx["session_instance_id"]).directory
            old, _, _ = save_dataset(
                directory, '[{"id":1,"v":1}]', name="Orders", source_app_id=APP, source_tab_id=TAB_A,
                source_url=ORIGIN + "/orders", pages_fetched=1, source_kind="api_capture",
                coverage={"status": "partial", "channel": "api_capture", "scope_digest": "d" * 64,
                          "issues": ["COLLECTION_TIMEOUT"], "reason": "COLLECTION_TIMEOUT"},
            )
            ids.append(old["dataset_id"])
            request["user_prompt"] = "请重采 " + ids[0]
        response = await client.post(API + "/turn", json=request)
        expected = ["first", "fresh", "fresh"] if fault == "interrupted" else ["first", "fresh"]
        if history:
            expected = ["fresh"]
            assert len(old_results) == 2, response.text
            assert len(new_results) == {"missing_metric": 1, "published": 0}.get(fault, 2), response.text
        assert reads == expected and len(ids) == 2, response.text
        cards = [json.loads(frame.split("data: ", 1)[1]) for frame in response.text.split("\n\n")
                 if frame.startswith("event: ui.collection\n")]
        linked = [item for item in cards if "recovered_dataset_id" in item]
        if history or fault in {"independent", "changed"}:
            assert not linked
        elif fault in {"recovered", "interrupted", "drift"}:
            assert linked and all((item["recovered_dataset_id"], item["dataset_id"]) == tuple(ids) for item in linked)
            assert cards[0]["coverage"]["status"] == "partial"
        if fault in {"recovered", "interrupted", "recomputed", "new_report"}:
            receipt = _frame(response, "turn.done")["verification"]
            assert receipt["status"] == "observed"
            assert [src["dataset_id"] for src in receipt["sources"]] == ids[1:]
            assert set(checked["ids"]) == {ids[1], *new_results}
            if history:
                assert not any(key in json.dumps(receipt) for key in [ids[0], *old_results])
                assert receipt["facts"][0]["dataset_id"] == new_results[-1]
                assert receipt["deliveries"][0]["dataset_ids"] == new_results[-1:]
                assert receipt["deliveries"][0]["format"] == ("docx" if fault == "new_report" else "xlsx")
                assert receipt["facts"][0]["total"] == "2"
                assert "event: ui.artifact" in response.text
                assert "event: text.final" not in response.text
            assert checks == ["fresh", "fresh"]
        else:
            assert "event: turn.done" not in response.text and "event: text.final" not in response.text
            assert "event: turn.incomplete" in response.text or "event: turn.error" in response.text
            if history:
                assert not checked.get("ids")
                if fault == "late_revocation":
                    assert checked.get("revoked")
                assert ("event: ui.artifact" in response.text) == (
                    fault in {"published", "late_drift", "tampered", "late_revocation"}
                )
                assert not (directory / runtime_bridge._LAST_DATA_CONTEXT_FILE).exists()
        await client.post(API + "/turn", json=request)
        assert reads == expected


async def test_registered_pagination_closes_transport_on_cancellation():
    from types import SimpleNamespace

    started = asyncio.Event()
    timeouts, closed = [], []

    async def invoke(args, *, timeout=None):
        timeouts.append(timeout)
        started.set()
        await asyncio.Event().wait()

    async def disconnect(*, timeout):
        closed.append(timeout)

    job = asyncio.create_task(runtime_bridge._invoke_pagination(
        SimpleNamespace(disconnect=disconnect), SimpleNamespace(invoke=invoke), {},
    ))
    await asyncio.wait_for(started.wait(), 2)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert closed == [5]
    assert timeouts == [300.0]


def _planned(fixture, monkeypatch, proposal, *, review=None, reader=None, servers=()):
    async def build(*, entry, collector, **_):
        async def invoke(messages, **options):
            assert not options.get("tools")
            payload = json.loads(messages[1]["content"])
            fixture.calls.append(payload)
            response = (review or {"faithful": True, "safe_answer": True}) if "proposal" in payload else proposal
            return SimpleNamespace(content=json.dumps(response, ensure_ascii=False))

        async def stream(inputs):
            fixture.calls.append("agent")
            yield {"type": "answer", "payload": {"content": "Invented result 999"}}

        entry.planner_model = SimpleNamespace(invoke=invoke)
        entry.mcp_servers = servers
        attach_reader(collector)
        return SimpleNamespace(stream=stream)

    def attach_reader(collector):
        collector.browser_snapshot_available = bool(reader)
        collector.read_registered_browser = reader

        async def secondary(tab_id, tool, args):
            assert tab_id == TAB_B
            return await reader(tool, args)

        collector.read_secondary_browser = secondary

    if reader:
        monkeypatch.setattr(fixture.bridge, "_prepare_fixed_read", attach_reader)
    monkeypatch.setattr(fixture.bridge, "_build_deep_agent", build)


def _frame(response, name):
    return next(json.loads(frame.split("data: ", 1)[1]) for frame in response.text.split("\n\n")
                if frame.startswith("event: " + name + "\n"))


@pytest.mark.parametrize("route", ["answer", "navigation", "general", "action", "skill", "mcp", "clarify"])
async def test_planned_non_data_turns_do_not_synthesize_success(tmp_path, monkeypatch, route):
    fixture = runtime_fixture(tmp_path, monkeypatch)
    prompt = {"answer": "送审这个词指啥呀", "navigation": "带我去首页", "general": "解释当前页面",
              "action": "批准此单", "skill": "运行我的流程", "mcp": "请调用远程工具", "clarify": "跟之前一样"}[route]
    proposal = {"route": route, "goals": [{"quote": prompt, "kind": route}]}
    if route == "answer":
        proposal["answer"] = "把材料交给主管审核"
    if route == "clarify":
        proposal = {"route": route, "question": "请指定时间范围"}
    _planned(fixture, monkeypatch, proposal, servers=("orders",))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        response = await client.post(API + "/turn", json={
            **await bind(client), "turn_request_id": "planned-001", "user_prompt": prompt,
        })
        assert "Invented result 999" not in response.text and "ui.collection" not in response.text
        if route == "answer":
            assert _frame(response, "turn.done")["verification"]["status"] == "reply"
            assert "交给主管" in response.text and len(fixture.calls) == 2
        else:
            assert "event: turn.incomplete" in response.text and "event: turn.done" not in response.text
            if route == "clarify":
                assert "请指定时间范围" in response.text
            else:
                assert fixture.calls[-1] == "agent"


@pytest.mark.parametrize("fault", ["omission", "invented", "misread", "unsafe", "mixed", "no_source"])
async def test_planned_ambiguous_turns_do_not_execute(tmp_path, monkeypatch, fault):
    fixture = runtime_fixture(tmp_path, monkeypatch)
    prompt = "算均值，别导出"
    proposal = {"route": "answer", "goals": [{"kind": "answer", "quote": prompt}], "answer": "已核实！"}
    if fault == "omission":
        proposal["goals"][0]["quote"] = "算均值"
    if fault == "invented":
        proposal["goals"][0]["quote"] = "计算全部"
    if fault == "mixed":
        proposal["goals"].append({"kind": "action", "quote": "别导出"})
    if fault == "no_source":
        proposal = {"route": "data", "goals": [{"kind": "metric", "quote": prompt, "metric": {"metric": "count"}}]}
    _planned(fixture, monkeypatch, proposal, review={"faithful": fault != "misread", "safe_answer": fault != "unsafe"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        response = await client.post(API + "/turn", json={
            **await bind(client), "turn_request_id": "planned-001", "user_prompt": prompt,
        })
        assert "event: turn.incomplete" in response.text
        assert "已核实" not in response.text and "agent" not in fixture.calls


@pytest.mark.parametrize("fault", ["none", "changed", "tamper", "revoked", "token", "wrong_prompt", "files", "disk", "journal"])
async def test_data_plan_http_replay_and_original_goal_binding(tmp_path, monkeypatch, fault):
    from jiuwenswarm.genesis_workbench.batch_store import encode

    fixture = runtime_fixture(tmp_path, monkeypatch)
    reads = []
    prompt = "分别按科室和状态统计，别导出"
    proposal = {"route": "data", "full_scope": True, "exclusions": ["别导出"],
                "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "abc", "all_pages": True,
                             "scope_filters": {}, "items_path": "items", "record_key": "id"}],
                "goals": [{"kind": "metric", "quote": prompt.split("，")[0],
                           "metric": {"metric": "count", "group_column": field}} for field in ("dept", "status")]}

    if fault == "files":
        prompt = "分别按科室和状态统计，给我 Word 和 Excel"
        proposal["exclusions"] = []
        proposal["goals"].extend([{"kind": "docx", "quote": "给我 Word"}, {"kind": "xlsx", "quote": "和 Excel"}])

    async def reader(name, args):
        reads.append(args)
        assert name == "workbench_capture_api"
        path = "/changed" if fault == "changed" and len(reads) > 1 else "/list"
        proof = {"protocol": "snapshot_v1", "snapshot_digest": "a"*64, "key_path": "id", "grain": "order",
                 "scope_fields": [], "scope_values": {}, "items_path": "items",
                 "scope_digest": sha256(encode([ORIGIN, path, "items", []])).hexdigest(),
                 "key_digest": sha256(encode([1, 2])).hexdigest(), "page_rows": [2],
                 "received_rows": 2, "terminated": True}
        return True, json.dumps({"ok": True, "records": [{"id": 1, "dept": "A", "status": "open"},
                                                       {"id": 2, "dept": "A", "status": "done"}],
                                 "coverage": {"status": "complete", "captured_pages": 1, "captured_rows": 2},
                                 "collection": proof, "source_url": ORIGIN + path, "pages_fetched": 1})

    _planned(fixture, monkeypatch, proposal, reader=reader)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        ctx = {**await bind(client), "user_prompt": prompt, "page_snapshot": {"url": ORIGIN + "/view"},
               "captured_apis": [{"reqId": "abc", "itemsPath": "items", "totalCount": 2, "sampleKeys": ["id", "dept", "status"]}]}
        first = await client.post(API + "/turn", json={**ctx, "turn_request_id": "planning-001"})
        assert "event: ui.task_plan" in first.text, first.text
        plan = _frame(first, "ui.task_plan")
        receipt = _frame(first, "turn.done")["verification"]
        assert receipt["status"] == "observed" and len(receipt["facts"]) == 2
        assert len(fixture.calls) == 2 and len(reads) == 1 and plan["original"] == prompt
        request = {**ctx, "turn_request_id": "planning-002", "task_contract": receipt["candidate"],
                   "plan_token": plan["token"], "intent_digest": plan["intent_digest"]}
        if fault == "tamper":
            request["task_contract"]["metrics"].pop()
        elif fault == "token":
            request["plan_token"] = "b"*32
        elif fault == "revoked":
            fixture.origin = ""
        elif fault == "wrong_prompt":
            request["user_prompt"] += "并导出"
        elif fault in ("disk", "journal"):
            write = runtime_bridge._append_turn_event

            def terminal(directory, turn, event, mode, outputs=None, receipt_digest=None):
                if event == "turn.done":
                    if fault == "disk":
                        raise OSError("test journal full")
                    offset = write(directory, turn, event, mode, outputs, receipt_digest)
                    # Simulate loss of the delivery journal before final acceptance.
                    (directory / "turns.jsonl").write_text("", encoding="utf-8")
                    return offset
                return write(directory, turn, event, mode, outputs, receipt_digest)

            monkeypatch.setattr(runtime_bridge, "_append_turn_event", terminal)
        second = await client.post(API + "/turn", json=request)
        assert len(fixture.calls) == 2 and "Invented result 999" not in second.text
        if fault in ("none", "files"):
            assert "event: turn.done" in second.text, second.text
            result = _frame(second, "turn.done")["verification"]
            assert result["status"] == "verified" and len(result["facts"]) == 2
            assert receipt["intent_digest"] == result["intent_digest"]
            for response, expected in [(first, "unknown"), (second, "verified")]:
                run_id = _frame(response, "ui.run")["run_id"]
                current = await client.get(f"{API}/runs/{run_id}", params=ctx)
                assert current.status_code == 200
                stored = current.json()
                assert stored["verification"] == expected and not stored["actions"]
                assert stored["intent_digest"] == plan["intent_digest"]
                assert stored["goal_count"] == len(proposal["goals"])
            duplicate = await client.post(API + "/turn", json=request)
            assert _frame(duplicate, "turn.incomplete")["run_id"] == run_id
            by_request = await client.get(API + "/runs/by-request/planning-002", params=ctx)
            assert by_request.json()["verification"] == "verified"
            session = fixture.bridge.execution.match_context(ctx)
            state = session.store.get_state(run_id)
            assert state["turn_id"] == result["turn_id"]
            assert prompt not in json.dumps(state, ensure_ascii=False)
            assert state["requirements"]["contract_digest"] == result["contract_digest"]
            if fault == "files":
                (session.directory / result["deliveries"][0]["ref"]).write_bytes(b"changed")
            else:
                state["evidence"]["datasets"] = {}
                session.store.save_state(run_id, state)
            changed = await client.get(f"{API}/runs/{run_id}", params=ctx)
            assert changed.json()["verification"] == "unknown" and changed.json()["status"] == "failed"
            if fault == "files":
                assert sorted(d["format"] for d in result["deliveries"]) == ["docx", "xlsx"]
                xlsx_deliv = next(d for d in result["deliveries"] if d["format"] == "xlsx")
                assert len(xlsx_deliv["dataset_ids"]) == 2
            replay = await client.post(API + "/turn", json={**request, "turn_request_id": "planning-003"})
            assert "event: turn.done" not in replay.text
        else:
            assert "event: turn.done" not in second.text
        if fault in ("disk", "journal"):
            assert _frame(second, "turn.error")["detail_key"] == "workbenchPlan.evidenceMissing"
            stored = (await client.get(API + "/runs/by-request/planning-002", params=ctx)).json()
            assert stored["verification"] == "unknown" and stored["status"] == "failed"
            retry = await client.post(API + "/turn", json=request)
            assert "WORKBENCH_REQUEST_ALREADY_ACCEPTED" in retry.text
        assert len(reads) == (2 if fault in ("none", "changed", "files", "disk", "journal") else 1)


@pytest.mark.parametrize("fault", ["none", "malformed", "write", "disabled", "changed_args", "moved", "revoked", "drift", "undeclared"])
async def test_task_mcp_one_confirmed_read_preview_only(tmp_path, monkeypatch, fault):
    from openjiuwen.core.common.clients.client_registry import get_client_registry
    from openjiuwen.core.foundation.tool.mcp.base import McpToolCard

    fixture = runtime_fixture(tmp_path, monkeypatch)
    reads = []
    prompt = "从仓储 MCP 读取东区库存，按品类统计"
    proposal = {"route": "data",
                "sources": [{"kind": "mcp", "server": "warehouse", "tool": "inventory",
                             "arguments": {"area": "east"}, "path": ["items"]}],
                "goals": [{"kind": "metric", "quote": prompt,
                           "metric": {"metric": "count", "group_column": "category"}}]}
    _planned(fixture, monkeypatch, proposal, servers=() if fault == "disabled" else ("warehouse",))

    endpoint = "local"
    schema = {"type": "object", "properties": {"area": {"type": "string"}}}
    if fault == "undeclared":
        schema["properties"] = {"region": {"type": "string"}}

    async def configs(*args, **kwargs):
        return [runtime_bridge.McpServerConfig(server_name="warehouse", client_type="stdio", server_path=endpoint)]

    class Client:
        async def connect(self, **kwargs):
            return True

        async def disconnect(self, **kwargs):
            return True

        async def list_tools(self, **kwargs):
            return [McpToolCard(name="inventory", id="inventory", server_name="warehouse", description="Inventory",
                                input_params=schema,
                                annotations={"readOnlyHint": fault != "write"})]

        async def call_tool(self, tool_name, arguments, **kwargs):
            reads.append((tool_name, arguments))
            if fault == "revoked":
                fixture.origin = ""
            if fault == "malformed":
                return '{"items":[],"items":[{"category":"bad"}]}'
            return '{"complete":true,"total":222,"items":[{"category":"A"},{"category":"B"},{"category":"A"}]}'

    monkeypatch.setattr(get_client_registry(), "get_client", lambda **_: Client())
    monkeypatch.setattr(fixture.bridge, "_build_expert_mcp_configs", configs)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        ctx = {**await bind(client), "user_prompt": prompt}
        first = await client.post(API + "/turn", json={**ctx, "turn_request_id": "task-mcp-001"})
        assert not reads and "event: turn.done" not in first.text
        if fault in {"disabled", "write", "undeclared"}:
            assert "ui.task_plan" not in first.text
            return
        token = _frame(first, "ui.task_plan")["token"]
        if fault == "changed_args":
            ctx["user_prompt"] = "西区库存"
        if fault == "moved":
            endpoint = "different"
        if fault == "drift":
            schema["properties"]["area"]["description"] = "Different business meaning"
        call = {**ctx, "turn_request_id": "task-mcp-002", "plan_token": token, "intent_digest": _frame(first, "ui.task_plan")["intent_digest"]}
        second = await client.post(API + "/turn", json=call)
        assert "event: turn.done" not in second.text and "event: text.final" not in second.text
        if fault == "none":
            assert "event: ui.collection" in second.text, second.text
            coverage = _frame(second, "ui.collection")["coverage"]
            assert coverage["status"] == "unknown" and coverage["total"] == "3"
            assert coverage["preview"]["count"] == 2 and "222" not in str(coverage)
            assert "mcpObserved" in second.text
            assert not list(tmp_path.rglob("mcp-*"))
            again = await client.post(API + "/turn", json={**call, "turn_request_id": "task-mcp-003"})
            assert "event: ui.collection" not in again.text
        else:
            assert "event: ui.collection" not in second.text
        assert reads == ([] if fault in ("changed_args", "moved", "drift") else [("inventory", {"area": "east"})])


@pytest.mark.parametrize("case", ["equal", "conflict", "wrong_tab", "wrong_scope"])
async def test_data_plan_distinct_ledger_systems(tmp_path, monkeypatch, case):
    from jiuwenswarm.genesis_workbench.batch_store import encode

    fixture = runtime_fixture(tmp_path, monkeypatch)
    ledger = "https://ledger.example.test"
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {APP: [ORIGIN], "ledger": [ledger]})
    instant = {"as_of": "2026-01-01T00:00:00Z"}
    prompt = "以一月一日零点的快照核对订单和财务台账的状态"
    proposal = {"route": "data", "full_scope": True, "sources": [
        {"kind": "api", "tab_id": tab, "req_id": req, "all_pages": True, "record_key": key, "scope_filters": instant}
        for tab, req, key in [(TAB_A, "orders", "id"), (TAB_B, "entries", "ref")]],
        "goals": [{"kind": "compare", "quote": prompt,
                   "comparisons": [{"left": "status", "right": "state", "type": "text"}]}]}
    calls = []

    async def read(name, args):
        calls.append(args["req_id"])
        right = args["req_id"] == "entries"
        origin, key, path = (ledger, "ref", "data.list") if right else (ORIGIN, "id", "rows")
        record = {"ref": "x", "state": "closed" if case == "conflict" else "open"} if right else {"id": "x", "status": "open"}
        filters = {"as_of": "2026-01-02T00:00:00Z"} if case == "wrong_scope" and right else instant
        proof = {
            "protocol": "snapshot_v1", "snapshot_digest": "a"*64, "key_path": key, "grain": "order",
            "scope_fields": ["as_of"], "scope_values": filters, "items_path": path,
            "scope_digest": sha256(encode([origin, "/api", path, sorted(filters.items())])).hexdigest(),
            "comparison_scope_digest": sha256(encode(sorted(filters.items()))).hexdigest(),
            "key_digest": sha256(encode(["x"])).hexdigest(), "page_rows": [1], "received_rows": 1, "terminated": True,
        }
        return True, json.dumps({"ok": True, "records": [record], "collection": proof,
                                 "coverage": {"status": "complete", "captured_pages": 1, "captured_rows": 1},
                                 "source_url": origin + "/api", "pages_fetched": 1})

    _planned(fixture, monkeypatch, proposal, reader=read)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        ctx = {**await bind(client), "user_prompt": prompt, "page_snapshot": {"url": ORIGIN + "/"},
               "captured_apis": [{"reqId": "orders", "totalCount": 1}],
               "referenced_tabs": [{"app_id": "ledger", "tab_id": TAB_C if case == "wrong_tab" else TAB_B,
                                    "title": "ledger", "snapshot": {"url": ledger + "/"},
                                    "apis": [{"reqId": "entries", "totalCount": 1}]}]}
        first = await client.post(API + "/turn", json={**ctx, "turn_request_id": "ledger-001"})
        if case != "equal":
            assert "ui.task_plan" not in first.text and "turn.done" not in first.text
            if case == "wrong_tab":
                assert calls == []
            return
        assert "ui.task_plan" in first.text, first.text
        second = await client.post(API + "/turn", json={
            **ctx, "turn_request_id": "ledger-002", "plan_token": _frame(first, "ui.task_plan")["token"],
            "intent_digest": _frame(first, "ui.task_plan")["intent_digest"],
            "task_contract": _frame(first, "turn.done")["verification"]["candidate"],
        })
        assert _frame(second, "turn.done")["verification"]["status"] == "verified"
        assert calls == ["orders", "entries"] * 2 and len(fixture.calls) == 2
        run = _frame(second, "ui.run")["run_id"]
        assert (await client.get(f"{API}/runs/{run}", params=ctx)).json()["verification"] == "verified"
        plan = _frame(first, "ui.task_plan")
        save = {key: ctx[key] for key in ("wb_session_id", "session_instance_id", "context_tab_id", "agent_id",
                                         "request_id", "app_id", "mode")}
        save.update(run_id=run, name="核对状态", original=prompt, intent=plan["intent"], fixed=[],
                    contract=_frame(first, "turn.done")["verification"]["candidate"])
        saved = await client.post(API + "/task-drafts", json=save)
        assert saved.status_code == 200, saved.text
        draft = saved.json()
        assert [s["items_path"] for s in draft["summary"]["sources"]] == ["rows", "data.list"]
        assert draft["summary"]["goals"][0]["comparisons"] == proposal["goals"][0]["comparisons"]
        for api, items in [(ctx["captured_apis"][0], "rows"), (ctx["referenced_tabs"][0]["apis"][0], "data.list")]:
            api.update(method="GET", urlPath="/api?as_of=" + instant["as_of"], itemsPath=items)
        ctx["user_prompt"] = draft["prompt"]
        trial = {"draft_id": draft["draft_id"], "flow_ref": draft["flow_ref"], "values": {"s1.as_of": instant["as_of"], "s2.as_of": instant["as_of"]}}
        review = await client.post(API + "/turn", json={**ctx, "turn_request_id": "ledger-review", "draft_trial": trial})
        replay = _frame(review, "ui.task_plan")
        assert len(calls) == 4
        result = await client.post(API + "/turn", json={
            **ctx, "turn_request_id": "ledger-trial", "plan_token": replay["token"],
            "intent_digest": replay["intent_digest"], "task_contract": replay["read_contract"],
        })
        assert _frame(result, "turn.done")["verification"]["status"] == "verified"
        assert calls == ["orders", "entries"] * 3 and len(fixture.calls) == 2
        monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {APP: [ORIGIN]})
        assert (await client.post(API + "/task-drafts", json=save)).status_code == 403
        denied = await client.get(f"{API}/runs/{run}", params=ctx)
        assert denied.status_code == 403


async def test_task_mcp_real_local_stdio(tmp_path):
    from openjiuwen.core.foundation.tool import McpServerConfig
    from jiuwenswarm.genesis_workbench.task_execution import execute_mcp, inspect_mcp
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    script = tmp_path / "read_inventory.py"
    script.write_text("""
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

server = FastMCP("inventory")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def stock(area: str) -> dict:
    return {"items": [{"area": area, "qty": 3, "unit": "kg"}, {"area": area, "qty": 8, "unit": "kg"}]}


server.run(transport="stdio")
""", encoding="utf-8")
    intent = TaskIntent.parse("stock", {
        "route": "data",
        "sources": [{"kind": "mcp", "server": "inventory", "tool": "stock", "arguments": {"area": "West"}, "path": ["items"]}],
        "goals": [{"quote": "stock", "kind": "metric", "metric": {"metric": "count"}},
                  {"quote": "stock", "kind": "metric", "metric": {"metric": "sum", "value_column": "qty", "unit_column": "unit"}}],
    })
    collector = WorkbenchTurnEventCollector(tmp_path, APP, APP, "guided_auto")
    collector.check_runtime_access = lambda: asyncio.sleep(0)
    frames = []
    collector.emit = lambda event, data: frames.append(data)
    config = McpServerConfig(server_name="inventory", server_path=sys.executable, client_type="stdio",
                             params={"command": sys.executable, "args": [str(script)]})
    signature = await inspect_mcp(intent.sources[0], collector, config)
    await execute_mcp(intent, collector, config, signature)
    assert [item["coverage"]["total"] for item in frames] == ["2", "11"]
    assert not collector.evidence.sources and not collector.evidence.results


async def test_planned_general_read_cannot_trigger_action(tmp_path, monkeypatch):
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    fixture = runtime_fixture(tmp_path, monkeypatch)
    prompt = "请解释当前页"
    _planned(fixture, monkeypatch, {"route": "general", "goals": [{"quote": prompt, "kind": "general"}]})
    build = fixture.bridge._build_deep_agent
    attempts = []

    async def guarded(**kwargs):
        await build(**kwargs)
        rail = kwargs["entry"].context_rail

        async def stream(inputs):
            for name in ("browser_click", "mcp__erp__browser_snapshot", "run_workbench_automation_skill"):
                context = SimpleNamespace(inputs=ToolCallInputs(tool_name=name), extra={})
                await rail.before_tool_call(context)
                attempts.append(context.extra.get("_skip_tool"))
            yield {"type": "answer", "payload": {"content": "not allowed"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(fixture.bridge, "_build_deep_agent", guarded)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        response = await client.post(API + "/turn", json={**await bind(client), "turn_request_id": "read-guard", "user_prompt": prompt})
    assert attempts == [True, True, True]
    assert "turn.incomplete" in response.text and "not allowed" not in response.text


async def test_planned_dom_count_uses_one_program_and_keeps_no_details(tmp_path, monkeypatch):
    fixture = runtime_fixture(tmp_path, monkeypatch)
    prompt = "旧系统一共有几笔"
    proposal = {"route": "data", "full_scope": True,
                "sources": [{"kind": "dom", "all_pages": True, "tab_id": TAB_A, "required_headers": ["id"]}],
                "goals": [{"kind": "metric", "quote": prompt, "metric": {"metric": "count"}}]}
    calls = []

    async def reader(name, args):
        calls.append((name, args))
        return True, json.dumps({"ok": True, "mode": "count", "records": [], "source_url": ORIGIN + "/old.jsp",
                                 "pages_fetched": 100, "coverage": {"status": "unknown", "captured_pages": 100,
                                                                     "captured_rows": 1000, "expected_rows": 1000}})

    _planned(fixture, monkeypatch, proposal, reader=reader)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        response = await client.post(API + "/turn", json={**await bind(client), "turn_request_id": "dom-planning", "user_prompt": prompt})
    assert len(fixture.calls) == 2 and len(calls) == 1 and calls[0][0] == "workbench_collect_paginated_table"
    assert calls[0][1]["mode"] == "count"
    assert _frame(response, "ui.collection")["coverage"]["captured_rows"] == 1000
    assert "turn.incomplete" in response.text and "turn.done" not in response.text
    assert not list(tmp_path.rglob("ds_*"))


@pytest.mark.parametrize("value", [[], ["unknown"], "navigate"])
def test_p50_explicit_permissions_never_expand(value):
    from jiuwenswarm.genesis_workbench.agents import _sanitize_tool_allowlist

    assert _sanitize_tool_allowlist(value) == []


async def test_p50_flow_checks_real_operations_before_admission(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: WorkbenchAgentOption(
        agent_id="default-general", name="Inspect only", kind="default", tool_allowlist=["inspect_page"],
    ))
    slug = make_skill(f)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        response = await client.get(API + "/run-definition", params={**context, "task_id": slug})
        assert response.status_code == 403
        with pytest.raises(WorkbenchError, match=".*") as denied:
            f.bridge.execution._definition(f.bridge.execution.match_context(context), slug, for_dialogue=True)
        assert denied.value.status == 403


@pytest.mark.parametrize("change", [{"recipient": "another account"}, {"params": {"recipient": "other"}}])
async def test_p50_flow_rejects_unbound_destination(tmp_path, monkeypatch, change):
    f = runtime_fixture(tmp_path, monkeypatch)
    slug = make_skill(f)
    monkeypatch.setattr(f.bridge.execution, "_execute", lambda *args: f.calls.append("effect"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        request = await prepare(client, context, slug)
        result = await client.post(API + "/runs", json={**request, **change})
        assert result.status_code in {400, 409, 422}
        assert result.json()["error"]["detail_key"] in {"workbenchPlan.requestConflict", "workbenchPlan.parameters"}
        assert not f.calls


@pytest.mark.parametrize("route", ["action", "mcp", "skill"])
async def test_p50_route_is_not_permission_to_use_arbitrary_tools(tmp_path, monkeypatch, route):
    f = runtime_fixture(tmp_path, monkeypatch)
    prompt = "Check this item"
    proposal = {"route": route, "goals": [{"kind": route, "quote": prompt}]}
    _planned(f, monkeypatch, proposal, servers=("inventory",))
    build = f.bridge._build_deep_agent
    dispatched = []

    async def guarded(**kw):
        agent = await build(**kw)
        entry = kw["entry"]

        async def stream(inputs):
            for name in ("other_server.send", "workbench_export_excel", "run_workbench_automation_skill"):
                if entry.context_rail.tool_allowed(SimpleNamespace(tool_name=name, tool_args={"skill_slug": "other"})):
                    dispatched.append(name)
            yield {"type": "answer", "payload": {"content": "unproven"}}

        agent.stream = stream
        return agent

    monkeypatch.setattr(f.bridge, "_build_deep_agent", guarded)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        response = await client.post(API + "/turn", json={
            **await bind(client), "turn_request_id": "deny-route-001", "user_prompt": prompt,
        })
        assert not dispatched
        assert "event: turn.done" not in response.text


def test_p50_intent_cannot_claim_an_exclusion_as_a_delivery():
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    with pytest.raises(ValueError):
        TaskIntent.parse("total, no excel", {
            "route": "data", "goals": [
                {"kind": "metric", "quote": "total", "metric": {"metric": "count"}},
                {"kind": "xlsx", "quote": "no excel"},
            ], "exclusions": ["no excel"],
        })


async def test_p50_request_replay_cannot_substitute_source(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    prompt = "What does this mean?"
    _planned(f, monkeypatch, {"route": "answer", "answer": "A draft", "goals": [{"kind": "answer", "quote": prompt}]})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = {**await bind(client), "user_prompt": prompt, "turn_request_id": "replay-turn-001",
               "page_snapshot": {"url": ORIGIN + "/original"}}
        assert "event: turn.done" in (await client.post(API + "/turn", json=ctx)).text
        changed = await client.post(API + "/turn", json={**ctx, "page_snapshot": {"url": ORIGIN + "/other"}})
        assert "WORKBENCH_REQUEST_CONFLICT" in changed.text
        assert len(f.calls) == 2


@pytest.mark.parametrize("mode", ["exclude", "manual", "wrong_app"])
async def test_p50_skill_unavailable_before_reading_body(tmp_path, monkeypatch, mode):
    f = runtime_fixture(tmp_path, monkeypatch)
    slug = make_skill(f)
    if mode == "exclude":
        monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: WorkbenchAgentOption(
            agent_id="default-general", name="Restricted", kind="expert", skills=[],
        ))
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", lambda *_: [{
        "app_id": "other" if mode == "wrong_app" else APP, "enabled_for_chat": True,
        "slug": slug, "trigger_policy": "manual_only" if mode == "manual" else "auto",
    }])
    monkeypatch.setattr(runtime_bridge, "_load_explicit_skill_body", lambda *_: pytest.fail("Read restricted skill"))
    _planned(f, monkeypatch, {})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        response = await client.post(API + "/turn", json={
            **await bind(client), "turn_request_id": "unauthorized-skill", "explicit_skill_slug": slug,
        })
        assert "event: turn.incomplete" in response.text and not f.calls


def test_p50_data_preflight_checks_all_permissions_before_first_read():
    from jiuwenswarm.genesis_workbench.task_execution import validate_sources
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    intent = TaskIntent.parse("count, workbook", {
        "route": "data", "full_scope": True,
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "abc", "all_pages": True}],
        "goals": [{"kind": "metric", "quote": "count", "metric": {"metric": "count"}},
                  {"kind": "xlsx", "quote": "workbook"}],
    })
    required = {"read_api_data", "fetch_paginated", "export_excel"}
    catalog = [{"tab_id": TAB_A, "reqId": "abc"}]
    collector = SimpleNamespace(exec_mode="guided_auto", read_target_tabs={TAB_A: APP}, runtime_permissions=required)
    validate_sources(intent, collector, [], catalog)
    for missing in required:
        collector.runtime_permissions = required - {missing}
        with pytest.raises(ValueError):
            validate_sources(intent, collector, [], catalog)


async def test_p50_independent_goal_extraction_rejects_omitted_file():
    from jiuwenswarm.genesis_workbench.task_planning import interpret

    prompt = "从仓储统计件数，生成 Excel，不要发送"
    calls = []

    async def invoke(messages, max_tokens, temperature):
        payload = json.loads(messages[1]["content"])
        calls.append(payload)
        raw = {"route": "data", "exclusions": ["不要发送"],
               "goals": [{"kind": "metric", "quote": "从仓储统计件数，生成 Excel", "metric": {"metric": "count"}}],
               "sources": [{"kind": "mcp", "server": "inventory", "tool": "list",
                            "arguments": {}, "path": ["items"]}]}
        if "proposal" in payload:
            raw = {"faithful": True, "safe_answer": True}
        elif len(calls) > 1:
            raw["goals"].append({"kind": "xlsx", "quote": "生成 Excel"})
        return SimpleNamespace(content=json.dumps(raw))

    with pytest.raises(ValueError):
        await interpret(SimpleNamespace(invoke=invoke), prompt, {})
    assert len(calls) == 2 and "proposal" not in calls[-1]


async def test_p50_revocation_before_model_tool_dispatch(tmp_path, monkeypatch):
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    f = runtime_fixture(tmp_path, monkeypatch)
    prompt = "描述当前界面"
    _planned(f, monkeypatch, {"route": "general", "goals": [{"quote": prompt, "kind": "general"}]})
    build = f.bridge._build_deep_agent
    skipped = []

    async def guarded(*, entry, collector, **options):
        await build(entry=entry, collector=collector, **options)

        async def stream(inputs):
            for origin in (ORIGIN, ""):
                f.origin = origin
                ctx = SimpleNamespace(inputs=ToolCallInputs(tool_name="workbench_inspect_page"), extra={})
                await entry.context_rail.before_tool_call(ctx)
                skipped.append(bool(ctx.extra.get("_skip_tool")))
            yield {"type": "answer", "payload": {"content": "invented"}}

        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(f.bridge, "_build_deep_agent", guarded)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        response = await client.post(API + "/turn", json={
            **await bind(client), "turn_request_id": "deny-dispatch", "user_prompt": prompt,
        })
        assert skipped == [False, True]
        assert "event: turn.done" not in response.text


def test_p50_package_empty_grants_do_not_inherit_recommendations(tmp_path):
    from jiuwenswarm.genesis_workbench.agents import _scan_installed_packages

    root = tmp_path / "local"
    (root / "orders").mkdir(parents=True)
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"plugins": [{"id": "orders", "installed": True}]}), encoding="utf-8")
    (root / "orders" / "manifest.json").write_text(json.dumps({
        "skills": [], "recommended_skills": ["other"], "mcps": [], "mcp_servers": ["sales"],
        "knowledge_bases": [], "kb_ids": ["billing"], "tool_allowlist": None,
    }), encoding="utf-8")
    agent, = _scan_installed_packages("agent_template", "expert", (catalog, root, tmp_path / "builtin"))
    assert (agent.skills, agent.mcps, agent.knowledge_bases, agent.tool_allowlist) == ([], [], [], [])


@pytest.mark.parametrize("fault", ["file", "source", "scope", "negative"])
async def test_p50_conflicting_data_intents_stop_before_dispatch(tmp_path, monkeypatch, fault):
    f = runtime_fixture(tmp_path, monkeypatch)
    prompt = "用仓库 MCP 统计三月件数并生成 Excel，不要外发"
    first = {"route": "data", "exclusions": ["不要外发"],
             "goals": [{"kind": "metric", "quote": prompt.split("，")[0], "metric": {"metric": "count"}},
                       {"kind": "xlsx", "quote": "生成 Excel"}],
             "sources": [{"kind": "mcp", "server": "inventory", "tool": "list",
                          "arguments": {"month": 3}, "path": ["items"]}]}
    second = json.loads(json.dumps(first))
    if fault == "file":
        second["goals"].pop()
    elif fault == "source":
        second["sources"][0]["server"] = "another"
    elif fault == "scope":
        second["sources"][0]["arguments"] = {}
    else:
        second["context"] = second.pop("exclusions")
    plans = iter([first, second])

    async def invoke(messages, max_tokens, temperature):
        return SimpleNamespace(content=json.dumps(next(plans)))

    async def build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        entry.mcp_servers = ("inventory",)
        return SimpleNamespace()

    monkeypatch.setattr(f.bridge, "_build_deep_agent", build)
    monkeypatch.setattr(f.bridge, "_build_expert_mcp_configs", lambda *a: pytest.fail("Unapproved connection"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        response = await client.post(API + "/turn", json={
            **ctx, "turn_request_id": "reject-conflict", "user_prompt": prompt,
        })
        expected = {"file": "conflict", "negative": "conflictExclusions"}.get(fault, "conflictScope")
        assert _frame(response, "turn.incomplete")["detail_key"] == "workbenchPlan." + expected
        assert "event: turn.done" not in response.text and "event: ui.run" not in response.text
        assert (await client.get(API + "/runs/by-request/reject-conflict", params=ctx)).status_code == 404


async def test_p50_default_bridge_uses_same_compiled_directory_as_catalog(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import automation_skill_storage as storage

    runtime_fixture(tmp_path, monkeypatch)
    local = tmp_path / "compiled"
    legacy = tmp_path / "legacy"
    monkeypatch.setattr(runtime_bridge, "get_agent_skills_dir", lambda: legacy)
    monkeypatch.setattr(storage, "workbench_compiled_skills_dir", lambda: local)
    bridge = runtime_bridge.WorkbenchRuntimeBridge()
    payload = {"name": "Orders", "app_id": APP, "page_url": ORIGIN + "/",
               "steps": [{"op": "navigate", "url": ORIGIN + "/orders"}]}
    slug = compile_automation_skill(payload, skills_dir=local)["slug"]
    older = {**payload, "slug": slug, "steps": [{"op": "navigate", "url": ORIGIN + "/old"}]}
    assert compile_automation_skill(older, skills_dir=legacy)["slug"] == slug
    ctx = {"wb_session_id": "wb_orders_123", "request_id": "wb_orders_123",
           "app_id": APP, "context_tab_id": TAB_A, "agent_id": "default-general", "mode": "guided_auto"}
    bound = bridge.execution.create_session(ctx)
    session = bridge.execution.match_context({**ctx, **bound})
    assert bridge.execution._definition(session, slug)["steps"][0]["url"] == ORIGIN + "/orders"
    (local / slug).rename(local / "withdrawn")
    with pytest.raises(WorkbenchError) as missing:
        bridge.execution._definition(session, slug)
    assert missing.value.status == 404


@pytest.mark.parametrize("setting", ["trigger_policy: manual_only", "disable-model-invocation: true", "name: other"])
async def test_p50_restricted_instruction_skill_never_loaded(tmp_path, monkeypatch, setting):
    f = runtime_fixture(tmp_path, monkeypatch)
    slug = "private-skill"
    skill = tmp_path / "skills" / slug
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(f"---\n{setting}\n---\nPrivate instructions", encoding="utf-8")
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: WorkbenchAgentOption(
        agent_id="default-general", name="Restricted", kind="expert", skills=[slug],
    ))
    _planned(f, monkeypatch, {})
    loaded = []
    monkeypatch.setattr(runtime_bridge, "_load_explicit_skill_body", lambda name, *_: loaded.append(name) or "body")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        response = await client.post(API + "/turn", json={
            **ctx, "turn_request_id": "private-manual", "explicit_skill_slug": slug,
        })
    assert "event: turn.incomplete" in response.text
    assert not loaded and not f.calls
    assert not f.bridge._sessions[ctx["wb_session_id"]].declared_skills


async def test_p50_assembled_agent_empty_grants_hide_page_and_tools(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    prompt = "解释一下分组的概念"
    contexts = []
    assembly = []
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: WorkbenchAgentOption(
        agent_id="default-general", name="Restricted", kind="expert", tool_allowlist=[],
    ))

    async def invoke(messages, max_tokens, temperature):
        data = json.loads(messages[1]["content"])
        contexts.append(data["available"])
        answer = {"route": "answer", "answer": "按相同属性归类。", "goals": [{"kind": "answer", "quote": prompt}]}
        return SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True} if "proposal" in data else answer))

    def create(model, *, tools, mcps, rails, **options):
        assembly.append((tools, mcps, rails))
        return SimpleNamespace()

    monkeypatch.setattr(runtime_bridge, "create_deep_agent", create)
    monkeypatch.setattr(f.bridge, "_build_browser_mcp_config", lambda **_: None)
    monkeypatch.setattr(f.bridge, "_build_model", lambda: SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_browser_launch", lambda **_: None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        response = await client.post(API + "/turn", json={
            **ctx, "user_prompt": prompt, "turn_request_id": "no-page-grants",
            "page_snapshot": {"url": ORIGIN + "/view", "textExcerpt": "hidden page"},
            "captured_apis": [{"reqId": "hidden api", "sampleKeys": ["private"]}],
        })
        assert _frame(response, "turn.done")["verification"]["status"] == "reply"
        assert (await client.get(API + "/runs/by-request/no-page-grants", params=ctx)).status_code == 404
    tools, mcps, rails = assembly[0]
    assert not tools and not mcps
    assert rails == [f.bridge._sessions[ctx["wb_session_id"]].context_rail]
    assert len(contexts) == 2
    assert all(not c["page"] and not c["apis"] for c in contexts)


@pytest.mark.parametrize("use_dynamic", [True, False])
async def test_p50_planner_catalog_matches_workflow_preflight(tmp_path, monkeypatch, use_dynamic):
    catalog = runtime_bridge._list_app_skills_catalog
    f = runtime_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", catalog)
    allowed = make_skill(f)
    make_skill(f, name="Submit", steps=[{"op": "click", "label": "Submit"}])
    make_skill(f, name="Read", steps=[{"op": "capture_api", "api_url_pattern": "/orders"}])
    profile = tmp_path / "profile.yaml"
    profile.write_text("agent_id: default-general\ntool_allowlist: [navigate]\ndynamic_app_skills: "
                       + str(use_dynamic).lower(), encoding="utf-8")
    from jiuwenswarm.genesis_workbench.agents import default_workbench_agent

    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: default_workbench_agent(profile))
    prompt = "请介绍分组"
    _planned(f, monkeypatch, {"route": "answer", "goals": [{"quote": prompt, "kind": "answer"}], "answer": "说明"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        response = await client.post(API + "/turn", json={**ctx, "turn_request_id": "catalog-grant", "user_prompt": prompt})
        assert "event: turn.done" in response.text
        assert f.calls[0]["available"]["skills"] == ([allowed] if use_dynamic else [])
        definition = await client.get(API + "/run-definition", params={**ctx, "task_id": allowed})
        assert definition.status_code == (200 if use_dynamic else 403)


async def test_p50_legacy_completed_is_never_evidence(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    slug = make_skill(f)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        request = await prepare(client, ctx, slug)
        session = f.bridge.execution.match_context(ctx)
        state, _ = f.bridge.execution._prepare(session, slug, {}, request["request_id"], request["revision"])
        state.pop("requirements")
        state.pop("requirements_digest")
        state.update(status="completed", current_step_index=1, verification="verified")
        session.store.save_state(state["run_id"], state)
        result = await client.get(API + "/runs/by-request/" + request["request_id"], params=ctx)
        assert result.json()["status"] == "failed" and result.json()["reason_key"] == "WORKBENCH_EVIDENCE_CHANGED"
        assert result.json()["verification"] == "unknown" and not result.json()["actions"]


async def test_p50_turn_rejects_undeclared_recipient(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    _planned(f, monkeypatch, {})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        response = await client.post(API + "/turn", json={
            **ctx, "turn_request_id": "changed-recipient", "user_prompt": "示例", "recipient": "other",
        })
        assert "event: turn.done" not in response.text and not f.calls
        assert _frame(response, "turn.error")["detail_key"] == "workbenchPlan.requestConflict"


async def test_p50_completed_workflow_is_not_business_success(tmp_path):
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    collector = WorkbenchTurnEventCollector(tmp_path, APP, APP, "guided_auto")

    async def finished(slug, params):
        return {"run_id": "run_123", "status": "completed", "verification": "unknown"}

    collector.execute_runtime_skill = finished
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    result = json.loads(await tools["run_workbench_automation_skill"].invoke({"skill_slug": "orders", "params": {}}))
    assert result["steps_finished"] is True and result["ok"] is False
    assert result["status"] == "completed" and result["verification"] == "unknown"
    assert not collector.replay_failures


async def test_p50_malformed_optional_workflow_does_not_break_conversation(tmp_path, monkeypatch):
    catalog = runtime_bridge._list_app_skills_catalog
    f = runtime_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", catalog)
    slug = make_skill(f)
    steps = tmp_path / "skills" / slug / "workflow" / "steps.json"
    steps.write_text(json.dumps({"steps": [{"op": ["navigate"]}]}), encoding="utf-8")
    prompt = "介绍一下分组"
    _planned(f, monkeypatch, {"route": "answer", "goals": [{"quote": prompt, "kind": "answer"}], "answer": "说明"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        response = await client.post(API + "/turn", json={
            **ctx, "turn_request_id": "invalid-optional-flow", "user_prompt": prompt,
        })
        assert "event: turn.done" in response.text and not f.calls[0]["available"]["skills"]
        definition = await client.get(API + "/run-definition", params={**ctx, "task_id": slug})
        assert definition.status_code == 422


@pytest.mark.parametrize("flag", [
    {"isError": True}, {"success": False}, {"truncated": True}, {"error": {"message": "partial"}},
    {"status": "failed"}, {"done": False}, {"ok": 1}, {"hasMore": True}, {"next_cursor": "next"}, {"errors": ["backend unavailable"]},
])
def test_p51_preview_rejects_explicit_failures_or_remaining_pages(tmp_path, flag):
    from jiuwenswarm.genesis_workbench.task_execution import _mcp_preview
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    intent = TaskIntent.parse("inventory", {
        "route": "data", "sources": [{"kind": "mcp", "server": "warehouse", "tool": "stock", "path": ["items"]}],
        "goals": [{"kind": "metric", "quote": "inventory", "metric": {"metric": "count"}}],
    })
    with pytest.raises(ValueError):
        _mcp_preview(json.dumps({**flag, "items": [{"id": 1}]}), intent.sources[0], intent, tmp_path)
    assert not list(tmp_path.iterdir())


def _stock_rows():
    return [{"id": "a", "qty": "2.10", "unit": "kg", "area": "east"},
            {"id": "b", "qty": "3.20", "unit": "kg", "area": "east"},
            {"id": "c", "qty": "4.70", "unit": "kg", "area": "east"}]


def _stock_page(index, rows):
    from jiuwenswarm.genesis_workbench.batch_store import encode

    return {"protocol": "workpal.snapshot.v1", "ok": True, "truncated": False,
            "snapshot": "snapshot-42", "total": len(rows), "offset": index * 2,
            "scope": {"area": "east"}, "items": rows[index * 2:index * 2 + 2],
            "done": index == 1, "next_cursor": None if index else "next",
            "records_sha256": sha256(encode(rows)).hexdigest()}


def _register_stock(f, config, signature, max_pages=2):
    from jiuwenswarm.genesis_workbench.read_sources import SnapshotAdapter
    from jiuwenswarm.genesis_workbench.task_planning import digest

    f.bridge.execution.read_adapters = (SnapshotAdapter(
        app_id=APP, agent_id=f.elected_agent, server="warehouse", tool="stock",
        provider_digest=digest(config.model_dump(mode="json", exclude={"server_id"})), tool_digest=signature,
        fields=(("id", "string"), ("qty", "decimal"), ("unit", "string"), ("area", "string")),
        key="id", grain="stock", units=(("unit", "kg"),), measures=(("qty", "unit"),),
        scope_fields=("area",), max_pages=max_pages,
    ),)


def _stock_intent():
    prompt = "从仓库 MCP 汇总东区全部重量，生成 Word 和 Excel"
    return prompt, {"route": "data", "full_scope": True,
                    "sources": [{"kind": "mcp", "server": "warehouse", "tool": "stock",
                                 "arguments": {"area": "east"}, "path": ["items"]}],
                    "goals": [{"kind": "metric", "quote": prompt.split("，")[0],
                               "metric": {"metric": "sum", "value_column": "qty", "unit_column": "unit"}},
                              {"kind": "docx", "quote": "生成 Word"}, {"kind": "xlsx", "quote": "和 Excel"}]}


@pytest.mark.parametrize("fault", [
    "none", "unregistered", "schema", "key", "scope", "snapshot", "early", "extra", "loop", "empty",
    "truncated", "limit", "error", "offset", "changed", "drift", "revoked", "interrupted", "unit", "tamper", "row_scope", "numeric", "missing",
    "payload_conflict", "output_drift", "provider_disabled", "sdk_error", "no_envelope", "predicted", "oversized",
])
async def test_p51_registered_mcp_http_snapshot(tmp_path, monkeypatch, fault):
    from openjiuwen.core.common.clients.client_registry import get_client_registry
    from openjiuwen.core.foundation.tool.mcp.base import McpToolCard
    from jiuwenswarm.genesis_workbench.task_planning import digest

    f = runtime_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: WorkbenchAgentOption(
        agent_id=f.elected_agent, name="Operator", kind="default", mcps=["warehouse"],
    ))
    config = runtime_bridge.McpServerConfig(server_name="warehouse", client_type="stdio", server_path="local")
    schema = {"type": "object", "properties": {"area": {"type": "string"}, "cursor": {"type": "string"}},
              "required": ["area"], "additionalProperties": False}
    signature = digest(["warehouse", "stock", "Stock", schema, {"readOnlyHint": True}, {"type": "object"}])
    if fault != "unregistered":
        _register_stock(f, config, signature, 1 if fault == "limit" else 2)
    rows = _stock_rows()
    if fault == "key":
        rows[-1]["id"] = "a"
    if fault == "row_scope":
        rows[-1]["area"] = "west"
    if fault == "missing":
        rows[-1].pop("qty")
    calls = []
    sessions = []

    class Client:
        async def connect(self, timeout):
            if fault != "no_envelope":
                self._session = self
            sessions.append("open")
            return True

        async def disconnect(self, timeout):
            sessions.append("closed")

        async def list_tools(self, timeout=None):
            from mcp.types import ListToolsResult, Tool, ToolAnnotations

            description = "Updated" if calls and fault == "drift" else "Stock"
            if timeout:
                return [McpToolCard(name="stock", id="stock", server_name="warehouse", description=description,
                                    input_params=schema, annotations={"readOnlyHint": True})]
            output = {"type": "object", "title": "Changed"} if calls and fault == "output_drift" else {"type": "object"}
            return ListToolsResult(tools=[Tool(name="stock", description=description, inputSchema=schema,
                                               annotations=ToolAnnotations(readOnlyHint=True), outputSchema=output)])

        async def call_tool(self, name=None, *, arguments, **options):
            index = len(calls)
            calls.append(arguments)
            page = _stock_page(index, rows)
            if index == 0:
                if fault == "early":
                    page.update(done=True, next_cursor=None)
                if fault == "predicted":
                    page.update(total=15000)
                if fault == "oversized":
                    page["snapshot"] = "x" * (4 * 1024 * 1024)
                if fault == "revoked":
                    f.bridge.execution.read_adapters = ()
            else:
                if fault == "interrupted":
                    raise ConnectionError("lost")
                if fault == "changed":
                    rows[-1]["qty"] = "12"
                if fault == "schema":
                    rows[-1]["new"] = 42
                if fault == "unit":
                    rows[-1]["unit"] = "lb"
                page.update({
                    "scope": {"scope": {"area": "west"}}, "snapshot": {"snapshot": "other"},
                    "extra": {"next_cursor": "more"}, "loop": {"next_cursor": "next", "done": False},
                    "empty": {"items": []}, "error": {"error": True}, "offset": {"offset": 1},
                    "truncated": {"truncated": True},
                }.get(fault, {}))
            raw = json.dumps(page)
            if fault == "numeric":
                raw = raw.replace('"4.70"', '4.70')
            if fault == "payload_conflict" and index:
                page["ok"] = False
            if options or self is not getattr(self, "_session", None):
                return raw
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=raw)],
                                   structuredContent=page, isError=bool(index and fault == "sdk_error"))

    async def configs(agent, wb_session_id, *, preflight=False):
        assert agent.mcps == ["warehouse"]
        if calls and fault == "provider_disabled":
            return []
        return [config]

    monkeypatch.setattr(get_client_registry(), "get_client", lambda **_: Client())
    monkeypatch.setattr(f.bridge, "_build_expert_mcp_configs", configs)
    prompt, intent = _stock_intent()
    _planned(f, monkeypatch, intent, servers=("warehouse",))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        payload = {**ctx, "user_prompt": prompt}
        first = await client.post(API + "/turn", json={**payload, "turn_request_id": "stock-review"})
        assert not calls and "event: turn.done" not in first.text
        if fault in {"unregistered", "no_envelope"}:
            assert "event: ui.task_plan" not in first.text
            return
        plan = _frame(first, "ui.task_plan")
        assert plan["read_contract"]["sources"][0]["url"].startswith("mcp://")
        assert plan["read_contract"]["metrics"][0]["measure_unit"] == "kg"
        if fault == "tamper":
            plan["read_contract"]["formats"].pop()
        request = {**payload, "turn_request_id": "stock-confirm", "intent_digest": plan["intent_digest"],
                   "plan_token": plan["token"], "task_contract": plan["read_contract"]}
        result = await client.post(API + "/turn", json=request)
        assert len(f.calls) == 2
        assert sessions.count("closed") == sessions.count("open")
        if fault == "none":
            assert "event: turn.done" in result.text, result.text
            receipt = _frame(result, "turn.done")["verification"]
            assert receipt["status"] == "verified" and float(receipt["facts"][0]["total"]) == 10
            assert receipt["facts"][0]["unit"] == "kg"
            assert {item["format"] for item in receipt["deliveries"]} == {"xlsx", "docx"}
            assert calls == [{"area": "east"}, {"area": "east", "cursor": "next"}]
            assert len(list(tmp_path.rglob("ds_*/metadata.json"))) == 2
            retry = await client.post(API + "/turn", json=request)
            assert "WORKBENCH_REQUEST_ALREADY_ACCEPTED" in retry.text and len(calls) == 2
            path = API + "/runs/by-request/stock-confirm"
            assert (await client.get(path, params=ctx)).json()["verification"] == "verified"
            f.bridge.execution.read_adapters = ()
            assert (await client.get(path, params=ctx)).status_code == 403
        else:
            assert "event: turn.done" not in result.text and "event: ui.artifact" not in result.text
            assert not list(tmp_path.rglob("ds_*/metadata.json")) and not list(tmp_path.rglob(".p-*"))
            if fault in {"predicted", "oversized", "limit"}:
                assert "workbenchPlan.mcpLimit" in result.text
            assert len(calls) == (0 if fault == "tamper" else 1 if fault in {
                "limit", "predicted", "oversized", "revoked", "early", "drift", "provider_disabled", "output_drift",
            } else 2)


async def test_p51_same_facts_stdio_page_and_file(tmp_path, monkeypatch):
    from threading import Event
    from docx import Document
    from openpyxl import load_workbook
    from jiuwenswarm.genesis_workbench.analysis import analyze_dataset
    from jiuwenswarm.genesis_workbench.batch_store import encode
    from jiuwenswarm.genesis_workbench.datasets import ReadResult, load_dataset
    from jiuwenswarm.genesis_workbench.table_ingest import import_table
    from jiuwenswarm.genesis_workbench.task_execution import inspect_mcp
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    f = runtime_fixture(tmp_path, monkeypatch)
    rows = _stock_rows()
    script = tmp_path / "stock_reader.py"
    marker = script.with_suffix(".calls")
    script.write_text("""
from pathlib import Path
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

server = FastMCP("warehouse")
pages = """ + repr([_stock_page(n, rows) for n in range(2)]) + """

@server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def stock(area: str, cursor: str | None = None) -> dict:
    assert area == 'east' and cursor in (None, 'next')
    with Path(__file__).with_suffix('.calls').open('a') as stream:
        stream.write('1' if cursor is None else '2')
    return pages[int(cursor is not None)]

server.run(transport="stdio")
""", encoding="utf8")
    config = runtime_bridge.McpServerConfig(server_name="warehouse", server_path=sys.executable, client_type="stdio",
                                           params={"command": sys.executable, "args": [str(script)]})
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: WorkbenchAgentOption(
        agent_id=f.elected_agent, name="Operator", kind="default", mcps=["warehouse"],
    ))

    async def configs(agent, wb_session_id, *, preflight=False):
        return [config]

    monkeypatch.setattr(f.bridge, "_build_expert_mcp_configs", configs)
    prompt, proposal = _stock_intent()
    collector = WorkbenchTurnEventCollector(tmp_path, APP, APP, "guided_auto")
    collector.check_runtime_access = lambda: asyncio.sleep(0)
    signature = await inspect_mcp(TaskIntent.parse(prompt, proposal).sources[0], collector, config)
    _register_stock(f, config, signature)
    _planned(f, monkeypatch, proposal, servers=("warehouse",))

    async def reader(name, args):
        assert name == "workbench_capture_api"
        proof = {"protocol": "snapshot_v1", "snapshot_digest": "a"*64, "key_path": "id", "grain": "stock",
                 "scope_fields": ["area"], "scope_values": {"area": "east"}, "items_path": "items",
                 "scope_digest": sha256(encode([ORIGIN, "/list", "items", [["area", "east"]]])).hexdigest(),
                 "key_digest": sha256(encode(["a", "b", "c"])).hexdigest(), "page_rows": [3],
                 "received_rows": 3, "terminated": True}
        return True, json.dumps({"ok": True, "records": rows, "collection": proof, "source_url": ORIGIN + "/list",
                                 "coverage": {"status": "complete", "captured_pages": 1, "captured_rows": 3},
                                 "pages_fetched": 1})

    def keyed(records):
        records = list(records)
        assert len(records) == 3
        return {r["id"]: (r["qty"], r["unit"], r["area"]) for r in records}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        for channel in ("stdio", "page"):
            if channel == "page":
                prompt = prompt.replace("仓库 MCP", "当前页面")
                proposal["goals"][0]["quote"] = prompt.split("，")[0]
                proposal["sources"] = [{"kind": "api", "tab_id": TAB_A, "req_id": "abc", "all_pages": True,
                                        "scope_filters": {"area": "east"}, "items_path": "items", "record_key": "id"}]
                _planned(f, monkeypatch, proposal, reader=reader)
            ctx = await bind(client, "wb_stock_" + channel)
            root = f.bridge.execution.match_context(ctx).directory
            request = {**ctx, "user_prompt": prompt}
            if channel == "page":
                request.update(page_snapshot={"url": ORIGIN + "/view"}, captured_apis=[{
                    "reqId": "abc", "itemsPath": "items", "totalCount": 3, "sampleKeys": list(rows[0]),
                }])
            first = await client.post(API + "/turn", json={**request, "turn_request_id": channel + "-review"})
            assert "event: ui.task_plan" in first.text, first.text
            plan = _frame(first, "ui.task_plan")
            if channel == "stdio":
                assert not marker.exists() and "workbenchPlan.reviewSnapshot" in first.text
                contract = plan["read_contract"]
            else:
                contract = _frame(first, "turn.done")["verification"]["candidate"]
            final = await client.post(API + "/turn", json={
                **request, "turn_request_id": channel + "-confirm", "task_contract": contract,
                "plan_token": plan["token"], "intent_digest": plan["intent_digest"],
            })
            assert "event: turn.done" in final.text, final.text
            receipt = _frame(final, "turn.done")["verification"]
            assert receipt["status"] == "verified" and marker.read_text() == "12"
            fact = receipt["facts"][0]
            assert str(fact["total"]) == "10" and fact["unit"] == "kg"
            meta, records = load_dataset(root, receipt["sources"][0]["dataset_id"])
            assert ReadResult.from_dataset(meta).scope == "snapshot" and keyed(records) == keyed(rows)
            assert {d["format"] for d in receipt["deliveries"]} == {"docx", "xlsx"}
            for item in receipt["deliveries"]:
                path = root / item["ref"]
                if item["format"] == "docx":
                    values = [cell.text for table in Document(path).tables for row in table.rows for cell in row.cells]
                else:
                    workbook = load_workbook(path, read_only=True, data_only=True)
                    values = [str(v) for sheet in workbook for row in sheet.values for v in row]
                    workbook.close()
                assert "10" in values, values
        file = root / "inventory.csv"
        file.write_text("id,qty,unit,area\na,2.10,kg,east\nb,3.20,kg,east\nc,4.70,kg,east\n", encoding="utf8")
        meta, info, _ = import_table(root, APP, str(file), "Stock", None, Event())
        assert not info["truncated"] and ReadResult.from_dataset(meta).scope == "file"
        assert meta["coverage"]["reason"] == "FILE_SCOPE_ONLY"
        assert keyed(load_dataset(root, meta["dataset_id"])[1]) == keyed(rows)
        proof = analyze_dataset(root, meta["dataset_id"], "Stock", metric="sum", value_column="qty",
                                unit_column="unit")["derivation"]
        assert proof["status"] == "unverified" and str(proof["total"]) == "10" and proof["measure_unit"] == "kg"


@pytest.mark.parametrize("cancel", [True, False])
async def test_p51_batch_boundary_and_cancellation(tmp_path, cancel):
    from jiuwenswarm.genesis_workbench.batch_store import encode
    from jiuwenswarm.genesis_workbench.read_sources import collect_snapshot
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    f = SimpleNamespace(bridge=SimpleNamespace(execution=SimpleNamespace()), elected_agent="local")
    config = runtime_bridge.McpServerConfig(server_name="warehouse", client_type="stdio", server_path="local")
    _register_stock(f, config, "c"*64)
    adapter, = f.bridge.execution.read_adapters
    intent = TaskIntent.parse(*_stock_intent())
    rows = [dict(_stock_rows()[0], id=str(i)) for i in range(10001)]
    checksum = sha256(encode(rows)).hexdigest()
    reading = asyncio.Event()
    stopped = asyncio.Event()

    async def read(cursor):
        if cursor and cancel:
            reading.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        page = _stock_page(int(bool(cursor)), _stock_rows())
        page.update(total=len(rows), offset=10000 if cursor else 0, records_sha256=checksum,
                    items=rows[10000:] if cursor else rows[:10000])
        return json.dumps(page)

    task = asyncio.create_task(collect_snapshot(tmp_path, adapter, intent.sources[0], adapter.contract(intent, TAB_A),
                                                read, lambda: asyncio.sleep(0)))
    if cancel:
        await asyncio.wait_for(reading.wait(), timeout=15)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stopped.is_set() and not list(tmp_path.rglob("metadata.json"))
    else:
        assert (await task)["total_records"] == 10001
    assert not list(tmp_path.rglob(".p-*"))


def test_p51_reader_rejects_unprovable_scope_and_wrong_measure_before_read():
    from dataclasses import replace
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    f = SimpleNamespace(bridge=SimpleNamespace(execution=SimpleNamespace()), elected_agent="local")
    config = runtime_bridge.McpServerConfig(server_name="warehouse", client_type="stdio", server_path="local")
    _register_stock(f, config, "c"*64)
    adapter, = f.bridge.execution.read_adapters
    prompt, spec = _stock_intent()
    intent = TaskIntent.parse(prompt, spec)
    with pytest.raises(ValueError):
        replace(adapter, measures=()).contract(intent, TAB_A)
    spec["sources"][0]["arguments"]["area"] = "a" * 64
    with pytest.raises(ValueError):
        adapter.contract(TaskIntent.parse(prompt, spec), TAB_A)


def test_p51_preview_respects_native_number_types(tmp_path):
    from jiuwenswarm.genesis_workbench.task_execution import _mcp_preview, _validated_payload
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    intent = TaskIntent.parse("stock", {
        "route": "data", "sources": [{"kind": "mcp", "server": "inventory", "tool": "stock", "path": ["items"]}],
        "goals": [{"quote": "stock", "kind": "metric",
                   "metric": {"metric": "sum", "value_column": "qty", "unit_column": "unit"}}],
    })
    raw = '{"items":[{"qty":0.10,"unit":"kg"},{"qty":0.20,"unit":"kg"}]}'
    payload = SimpleNamespace(content=[SimpleNamespace(text=raw)], structuredContent=json.loads(raw))
    assert _validated_payload(payload, False) == raw
    preview, = _mcp_preview(raw, intent.sources[0], intent, tmp_path)
    assert preview["status"] == "unknown" and preview["total"] == "0.3"
    payload.structuredContent["items"][0]["qty"] = "0.10"
    with pytest.raises(ValueError):
        _validated_payload(payload, False)
    for bad in ("", "done", "[]", "null", '{"items":[]}', '{"items":[{}]}', '{"error":"failed"}'):
        with pytest.raises((ValueError, runtime_bridge.WorkbenchError)):
            _mcp_preview(bad, intent.sources[0], intent, tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("activate", [False, True])
async def test_p52_verified_draft_roundtrip_and_live_trials(tmp_path, monkeypatch, activate):
    from openjiuwen.core.common.clients.client_registry import get_client_registry
    from mcp.types import ListToolsResult, Tool, ToolAnnotations
    from jiuwenswarm.genesis_workbench.batch_store import encode
    from jiuwenswarm.genesis_workbench.task_planning import digest

    f = runtime_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: WorkbenchAgentOption(
        agent_id=f.elected_agent, name="Operator", kind="default", mcps=["warehouse"],
    ))
    config = runtime_bridge.McpServerConfig(server_name="warehouse", client_type="stdio", server_path="local")
    schema = {"type": "object", "properties": {"area": {"type": "string"}, "cursor": {"type": "string"}},
              "required": ["area"]}
    signature = digest(["warehouse", "stock", "Stock", schema, {"readOnlyHint": True}, None])
    _register_stock(f, config, signature)
    calls = []

    class Client:
        async def connect(self, timeout):
            self._session = self
            return True

        async def disconnect(self, timeout):
            self._session = None

        async def list_tools(self):
            return ListToolsResult(tools=[Tool(name="stock", description="Stock", inputSchema=schema,
                                               annotations=ToolAnnotations(readOnlyHint=True))])

        async def call_tool(self, name, *, arguments):
            area = arguments["area"]
            calls.append(area)
            if area == "offline":
                raise ConnectionError()
            if area in {"south", "repeat", "drift"}:
                index = int(arguments.get("cursor") == "next")
                assert arguments == ({"area": area, "cursor": "next"} if index else {"area": area})
                records = [{"id": str(i), "qty": str(i + 1), "unit": "kg", "area": area} for i in range(3)]
                if area == "repeat":
                    records[2]["id"] = "0"
                body = dict(_stock_page(index, records), scope={"area": area})
                if area == "drift" and index:
                    body["snapshot"] = "different"
                return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(body))],
                                       structuredContent=body, isError=False)
            rows = [] if area == "empty" else [
                {"id": "private-row-98", "qty": {"east": "10", "west": "23"}[area], "unit": "kg", "area": area},
            ]
            body = dict(_stock_page(0, rows), scope=arguments, done=True, next_cursor=None,
                        records_sha256=sha256(encode(rows)).hexdigest())
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(body))],
                                   structuredContent=body, isError=False)

    async def configs(*args, **kwargs):
        return [config]

    monkeypatch.setattr(f.bridge, "_build_expert_mcp_configs", configs)
    monkeypatch.setattr(get_client_registry(), "get_client", lambda **_: Client())
    prompt, intent = _stock_intent()
    prompt += "，不要外发"
    intent.update(exclusions=["不要外发"])
    _planned(f, monkeypatch, intent, servers=("warehouse",))

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)

        async def turn(text, request_id, trial=None):
            base = {**ctx, "user_prompt": text}
            if trial:
                async def offline(**kwargs):
                    raise AssertionError("A fixed query must not start the agent")
                monkeypatch.setattr(f.bridge, "_build_deep_agent", offline)
            first = await client.post(API + "/turn", json={**base, "turn_request_id": request_id + "-plan",
                **({"draft_trial": trial} if trial else {})})
            assert "event: ui.task_plan" in first.text, first.text
            plan = _frame(first, "ui.task_plan")
            assert plan["intent"]["exclusions"] == ["不要外发"]
            result = await client.post(API + "/turn", json={
                **base, "turn_request_id": request_id + "-confirm", "task_contract": plan["read_contract"],
                "plan_token": plan["token"], "intent_digest": plan["intent_digest"],
            })
            return result, plan

        result, plan = await turn(prompt, "stock-first")
        assert _frame(result, "turn.done")["verification"]["status"] == "verified"
        run_id = _frame(result, "ui.run")["run_id"]
        save = {**ctx, "run_id": run_id, "name": "库存统计", "original": prompt, "intent": plan["intent"],
                "contract": plan["read_contract"], "fixed": []}
        endpoint = API + "/task-drafts"
        for change in [{"original": "fake"}, {"intent": {**plan["intent"], "exclusions": []}},
                       {"fixed": ["wrong"]}, {"context_tab_id": TAB_B}, {"script": "pass"}]:
            assert (await client.post(endpoint, json={**save, **change})).status_code in (400, 403, 409, 422)
        first = await client.post(endpoint, json=save)
        assert first.status_code == 200, first.text
        draft = first.json()
        disk, = tmp_path.rglob(draft["draft_id"] + ".json")
        stored = json.loads(disk.read_bytes())
        assert stored["revision"]["definition"]["schema_version"] == 2
        assert stored["revision"]["flow_ref"] == draft["flow_ref"]
        assert "goals" not in stored["revision"]["definition"]
        assert draft["status"] == "draft" and not draft["runnable"]
        assert (await client.post(endpoint, json=save)).json() == draft
        assert len(list(tmp_path.rglob(draft["draft_id"] + ".json"))) == 1
        assert [g["kind"] for g in draft["summary"]["goals"]] == ["metric", "docx", "xlsx"]
        assert draft["summary"]["exclusions"] == ["不要外发"]
        for hidden in ("private-row-98", "east", "snapshot-42", "mcp://", TAB_A, "ds_", ctx["wb_session_id"],
                       plan["token"], "run_req_", prompt):
            assert hidden not in json.dumps(draft, ensure_ascii=False)
        fixed = (await client.post(endpoint, json={**save, "fixed": ["s1.area"]})).json()
        assert fixed["draft_id"] != draft["draft_id"]
        assert len((await client.get(endpoint, params=ctx)).json()["drafts"]) == 2
        for i, (saved, values) in enumerate([(draft, {}), (draft, {"s1.area": True}),
                                             (fixed, {"s1.area": "west"}), (draft, {"s1.area": "east", "x": 1})]):
            blocked = await client.post(API + "/turn", json={**ctx, "turn_request_id": f"invalid-trial-{i}",
                "user_prompt": saved["prompt"], "draft_trial": {"draft_id": saved["draft_id"], "flow_ref": saved["flow_ref"], "values": values}})
            assert "event: ui.task_plan" not in blocked.text and "event: turn.done" not in blocked.text
        assert calls == ["east"]
        if activate:
            async def status():
                catalog = (await client.get(endpoint, params=ctx)).json()
                row = next(d for d in catalog["drafts"] if d["draft_id"] == draft["draft_id"])
                return row["activation"]

            async def switch(state, enabled, request_id=None):
                from uuid import uuid4

                return await client.post(endpoint + "/activation", json={
                    **{k: ctx[k] for k in ("app_id", "mode", "agent_id")},
                    "request_id": request_id or uuid4().hex, "flow_ref": draft["flow_ref"],
                    "edit_version": state["edit_version"], "draft_id": draft["draft_id"],
                    "version": state["version"], "enable": enabled,
                })

            start = await status()
            assert start["status"] == "testing" and start["passed"] == 0
            assert (await switch(start, True)).status_code == 409
            for i, area in enumerate(["east", "east", "west"]):
                trial = {"draft_id": draft["draft_id"], "flow_ref": draft["flow_ref"], "values": {"s1.area": area}}
                result, _ = await turn(draft["prompt"], "enable-stock-" + str(i), trial)
                assert _frame(result, "turn.done")["verification"]["status"] == "verified"
                state = await status()
                assert state["passed"] == (2 if i == 2 else 1)
            assert state["status"] == "ready"
            assert (await switch(start, True)).status_code == 409
            activated = await switch(state, True, "first-activation")
            retry = await switch(state, True, "first-activation")
            assert retry.status_code == 200 and retry.json()["replayed"]
            assert retry.json()["activation_id"] == activated.json()["activation_id"]
            assert (await switch(state, False, "first-activation")).status_code == 409
            assert activated.status_code == 200, activated.text
            active = await status()
            assert active["status"] == "active"
            assert (await switch(state, True)).status_code == 409
            run = {**trial, "activation_id": active["activation_id"]}
            result, _ = await turn(draft["prompt"], "active-stock", run)
            assert _frame(result, "turn.done")["verification"]["facts"][0]["total"] == "23"
            base = {**ctx, "user_prompt": draft["prompt"]}
            for i, stale in enumerate([trial, {**trial, "activation_id": "e" * 32}]):
                rejected = await client.post(API + "/turn", json={**base, "turn_request_id": "bad-ref-" + str(i),
                    "draft_trial": stale})
                assert "event: ui.task_plan" not in rejected.text and "event: turn.done" not in rejected.text
            # Two host entries share a revision. A client cannot relax the narrower entry.
            ref = draft["flow_ref"]
            mappings = f.bridge.execution.flow_entries
            mappings[ref["namespace"], "local"] = {"flow_ref": ref, "revision": 1,
                                                    "required_values": {"s1.area": "east"}}
            mappings[ref["namespace"], "all"] = {"flow_ref": ref, "revision": 1, "required_values": {}}
            f.access["design"] = False
            catalog = (await client.get(endpoint, params=ctx)).json()
            assert not any(d["status"] == "draft" for d in catalog["drafts"])
            assert not catalog["access"]["design"]
            entries = {item["entry_id"]: item for item in catalog["entries"]}
            assert set(entries) == {"local", "all"}
            assert all("definition" not in item and "teaching" not in item for item in entries.values())
            assert not entries["local"]["fields"]
            favorite = {k: ctx[k] for k in ("app_id", "agent_id", "mode")}
            favorite.update(scope=catalog["scope"], enabled=True)
            for selector in ("local", "all", "all"):
                key = entries[selector]["key"]
                saved_entry = await client.post(endpoint + "/favorites", json={**favorite, "key": key})
                assert saved_entry.status_code == 200, saved_entry.text
            preferences = f.bridge.execution.match_context(ctx)
            from jiuwenswarm.genesis_workbench.task_drafts import DraftStore
            path = DraftStore(tmp_path, preferences.binding).root / "favorites.json"
            assert "east" not in path.read_text() and "west" not in path.read_text()
            assert (await client.post(endpoint + "/favorites", json={
                **favorite, "key": entries["all"]["key"], "enabled": False})).status_code == 200
            latest = (await client.get(endpoint, params=ctx)).json()
            assert [i["entry_id"] for i in latest["entries"] if i["favorite"]] == ["local"]
            assert (await client.post(endpoint, json=save)).status_code == 403
            bypass = await client.post(API + "/turn", json={**base, "turn_request_id": "entry-bypass",
                "draft_trial": run})
            assert "event: ui.task_plan" not in bypass.text and "event: ui.run" not in bypass.text
            denied = await client.post(API + "/turn", json={**base, "turn_request_id": "local-west",
                "draft_trial": {**run, "entry_id": "local", "entry_key": entries["local"]["key"]}})
            assert "event: ui.task_plan" not in denied.text and "event: ui.run" not in denied.text
            for selector in ("local", "all"):
                preview = await client.post(API + "/turn", json={**base, "turn_request_id": "map-preview-" + selector,
                    "draft_trial": {**run, "entry_id": selector, "entry_key": entries[selector]["key"],
                                    "values": {} if selector == "local" else {"s1.area": "east"}}})
                assert "event: ui.task_plan" in preview.text, preview.text
                planned = _frame(preview, "ui.task_plan")
                assert planned["pin"]["entry_id"] == selector and planned["pin"]["flow_ref"] == ref
                mappings[ref["namespace"], selector]["revision"] += 1
                refused = await client.post(API + "/turn", json={**base, "turn_request_id": "stale-" + selector,
                    "task_contract": planned["read_contract"], "plan_token": planned["token"],
                    "intent_digest": planned["intent_digest"]})
                assert "event: turn.done" not in refused.text and "event: ui.run" not in refused.text

            assert (await client.post(endpoint + "/favorites", json={
                **favorite, "key": entries["local"]["key"]})).status_code == 409
            assert (await client.get(endpoint, params=ctx)).json()["unavailable"] == [entries["local"]["key"]]
            assert (await client.post(endpoint + "/favorites", json={
                **favorite, "key": entries["local"]["key"], "enabled": False})).status_code == 200
            f.access["design"] = True
            pending = await client.post(API + "/turn", json={**base, "turn_request_id": "plan-withdraw",
                "draft_trial": run})
            review = _frame(pending, "ui.task_plan")
            assert review["activation_id"] == active["activation_id"]
            assert (await switch(await status(), False)).status_code == 200
            replayed = await switch(state, True, "first-activation")
            assert replayed.json()["status"] == "ready" and replayed.json()["activation_id"] is None
            assert (await switch(await status(), True)).status_code == 200
            rejected = await client.post(API + "/turn", json={**base, "turn_request_id": "withdrawn-ref",
                "task_contract": review["read_contract"], "plan_token": review["token"],
                "intent_digest": review["intent_digest"]})
            assert "event: turn.done" not in rejected.text and "event: ui.run" not in rejected.text
            assert "workbenchPlan.revisionChanged" in rejected.text
            active = await status()
            assert active["activation_id"] != run["activation_id"]
            assert calls == ["east", "east", "east", "west", "west"] and len(f.calls) == 2
            session = f.bridge.execution.match_context(ctx)
            proof = session.store.get_state(_frame(result, "ui.run")["run_id"])["evidence"]
            (session.directory / next(iter(proof["artifacts"]))).write_bytes(b"changed")
            assert (await status())["status"] == "invalid"
            assert (await switch(await status(), True)).status_code == 409

            # A new candidate must earn activation. It never inherits a standing entry.
            async def catalog_row(item):
                listing = (await client.get(endpoint, params=ctx)).json()["drafts"]
                return next(row for row in listing if row["draft_id"] == item["draft_id"])

            async def replace(current, area, revision):
                row = await catalog_row(current)
                fields = {k: ctx[k] for k in ("app_id", "mode", "agent_id")}
                edit = {**fields, "draft_id": current["draft_id"], "version": row["edit_version"]}
                body = json.loads(json.dumps(row["definition"]))
                body["inputs"] = {}
                body["steps"][0]["bindings"]["arg_1"] = {"source": "constant", "value": area}
                url = endpoint + "/revisions"
                pending = await client.post(url, json={**edit, "action": "edit", "definition": body})
                assert pending.status_code == 200, pending.text
                frozen = await client.post(url, json={**edit, "action": "freeze",
                                                       "version": pending.json()["edit_version"]})
                assert frozen.status_code == 200, frozen.text
                new = frozen.json()
                assert new["flow_ref"]["revision"] == revision
                assert (await catalog_row(new))["activation"]["passed"] == 0
                for attempt in range(2):
                    ref = {k: new[k] for k in ("flow_ref", "draft_id")}
                    verified, _ = await turn(new["prompt"], f"revision-{revision}-{attempt}", {**ref, "values": {}})
                    assert _frame(verified, "turn.done")["verification"]["status"] == "verified"
                    assert calls[-1] == area
                ready = (await catalog_row(new))["activation"]
                assert ready["status"] == "ready"
                activation = await client.post(endpoint + "/activation", json={
                    **fields, **ref, "version": ready["version"], "enable": True,
                    "edit_version": ready["edit_version"], "request_id": f"activate-{revision}",
                })
                assert activation.status_code == 200, activation.text
                return new, {**ref, "values": {}, "activation_id": activation.json()["activation_id"]}

            second, pinned = await replace(draft, "east", 2)
            mappings[ref["namespace"], "skill"] = {"flow_ref": pinned["flow_ref"], "revision": 1,
                                                    "required_values": {}}
            pinned["entry_id"] = "skill"
            directory = (await client.get(endpoint, params=ctx)).json()
            pinned["entry_key"] = next(item["key"] for item in directory["entries"] if item["entry_id"] == "skill")
            no_key = await client.post(API + "/turn", json={**base, "turn_request_id": "unpinned-skill",
                "draft_trial": {k: v for k, v in pinned.items() if k != "entry_key"}})
            assert "event: ui.task_plan" not in no_key.text and "event: ui.run" not in no_key.text
            verified, _ = await turn(second["prompt"], "use-skill-r2", pinned)
            assert _frame(verified, "turn.done")["verification"]["status"] == "verified"
            third, newer = await replace(second, "west", 3)
            before = len(calls)
            for index, attempt in enumerate([pinned, {**newer, "entry_id": "skill"}]):
                rejected = await client.post(API + "/turn", json={**base, "turn_request_id": "stale-skill-" + str(index),
                    "draft_trial": attempt})
                assert "event: ui.task_plan" not in rejected.text and "event: turn.done" not in rejected.text
            assert len(calls) == before
            assert (await catalog_row(third))["activation"]["status"] == "active"
            return
        for i, (area, expected) in enumerate([("west", "23"), ("east", "10"), ("empty", None), ("offline", None)]):
            trial = {"draft_id": draft["draft_id"], "flow_ref": draft["flow_ref"], "values": {"s1.area": area}}
            result, new_plan = await turn(draft["prompt"], "stock-trial-" + str(i), trial)
            assert new_plan["intent"]["sources"][0]["arguments"] == {"area": area}
            if expected:
                receipt = _frame(result, "turn.done")["verification"]
                assert receipt["status"] == "verified" and str(receipt["facts"][0]["total"]) == expected
                assert {item["format"] for item in receipt["deliveries"]} == {"docx", "xlsx"}
            else:
                assert "event: turn.done" not in result.text and "event: ui.artifact" not in result.text
        assert calls == ["east", "west", "east", "empty", "offline"] and len(f.calls) == 2
        result, fixed_plan = await turn(fixed["prompt"], "fixed-valid", {"draft_id": fixed["draft_id"], "flow_ref": fixed["flow_ref"], "values": {}})
        assert _frame(result, "turn.done")["verification"]["status"] == "verified"
        assert calls[-1] == "east" and fixed_plan["intent"]["sources"][0]["arguments"] == {"area": "east"}
        for area in ("south", "repeat", "drift"):
            previous = len(calls)
            response, preview = await turn(draft["prompt"], "pages-" + area, {**trial, "values": {"s1.area": area}})
            assert calls[previous:] == [area, area] and len(f.calls) == 2
            if area == "south":
                proof = _frame(response, "turn.done")["verification"]
                assert proof["status"] == "verified" and str(proof["facts"][0]["total"]) == "6"
                assert {item["format"] for item in proof["deliveries"]} == {"docx", "xlsx"}
                session = f.bridge.execution.match_context(ctx)
                manifest = session.store.get_state(_frame(response, "ui.run")["run_id"])["requirements"]
                assert manifest["definition_digest"] == draft["flow_ref"]["definition_digest"]
                assert manifest["trial"]["pin"] == preview["pin"]
                assert proof["flow_pin_digest"] == digest(preview["pin"])
                request_id = "pages-south-confirm"
                journal = session.directory / "turn_requests" / (sha256(request_id.encode()).hexdigest()[:32] + ".json")
                record = json.loads(journal.read_bytes())
                assert record["run_id"] == _frame(response, "ui.run")["run_id"]
                assert record["plan_digest"] == manifest["plan_digest"]
                assert record["preview_digest"] == digest(preview["token"]) and preview["token"] not in str(record)
                confirmed = {**ctx, "user_prompt": draft["prompt"], "turn_request_id": request_id,
                             "task_contract": preview["read_contract"], "plan_token": preview["token"],
                             "intent_digest": preview["intent_digest"]}
                same = await client.post(API + "/turn", json=confirmed)
                assert _frame(same, "turn.incomplete")["run_id"] == record["run_id"]
                for change in ({"turn_request_id": "pages-consumed"}, {"intent_digest": "e" * 64}):
                    again = await client.post(API + "/turn", json={**confirmed, **change})
                    assert "event: turn.done" not in again.text and "event: ui.run" not in again.text
                assert calls[previous:] == [area, area]
                assert [row["step_ids"] for row in preview["pin"]["coverage"]] == [
                    ["result_1"], ["result_2"], ["result_3"]]
            else:
                assert "event: turn.done" not in response.text and "event: ui.artifact" not in response.text
        for unsafe in ["https://site/data", "C:/users/me/report", "不要外发", "run_req_1234", "ref /home/me/file"]:
            assert (await client.post(endpoint, json={**save, "name": unsafe})).status_code == 409, unsafe
        legacy = await client.post(API + "/save-reconciliation-skill", json={
            "wb_session_id": ctx["wb_session_id"], "dataset_id": "ds_" + "0"*32,
        })
        assert legacy.status_code == 404
        f.owner = "operator-b"
        assert (await client.post(endpoint, json=save)).status_code in (403, 404, 409)
        other = await bind(client, "wb_other_account")
        assert (await client.get(endpoint, params=other)).json()["drafts"] == []
        f.owner = "operator-a"
        path, = tmp_path.rglob(draft["draft_id"] + ".json")
        path.write_text(path.read_text(encoding="utf8").replace("不要外发", "直接外发"), encoding="utf8")
        assert len((await client.get(endpoint, params=ctx)).json()["drafts"]) == 1
        # Restore the planner for the subsequent free-form request.
        _planned(f, monkeypatch, intent, servers=("warehouse",))
        delivery = _frame(await client.post(API + "/turn", json={**ctx, "turn_request_id": "stock-new-run",
            "user_prompt": prompt}), "ui.task_plan")
        assert delivery["token"] != plan["token"]
        session = f.bridge.execution.match_context(ctx)
        state = session.store.get_state(run_id)
        (session.directory / next(iter(state["evidence"]["artifacts"]))).write_bytes(b"edited")
        assert (await client.post(endpoint, json=save)).status_code == 409


@pytest.mark.parametrize("teach", [False, True])
async def test_p52_api_requires_fresh_unambiguous_location_and_complete_checks(tmp_path, monkeypatch, teach):
    from jiuwenswarm.genesis_workbench.batch_store import encode

    f = runtime_fixture(tmp_path, monkeypatch)
    prompt = "按区域统计，别导出"
    proposal = {"route": "data", "full_scope": True, "exclusions": ["别导出"],
                "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "old", "all_pages": True,
                             "scope_filters": {"city": "East"}, "items_path": "items", "record_key": "id"}],
                "goals": [{"kind": "metric", "quote": "按区域统计",
                           "metric": {"metric": "count", "group_column": "area"}}]}
    reads = []

    async def reader(name, args):
        reads.append(args)
        city = "West" if len(reads) > 2 else "East"
        n = 2 if city == "West" else 1
        proof = {"protocol": "snapshot_v1", "snapshot_digest": "a"*64, "key_path": "id", "grain": "ticket",
                 "scope_fields": ["city"], "scope_values": {"city": city}, "items_path": "items",
                 "scope_digest": sha256(encode([ORIGIN, "/list", "items", [["city", city]]])).hexdigest(),
                 "key_digest": sha256(encode(list(range(n)))).hexdigest(), "page_rows": [1] * n,
                 "received_rows": n, "terminated": True}
        return True, json.dumps({"ok": True, "records": [{"id": i, "area": city} for i in range(n)],
                                 "coverage": {"status": "complete", "captured_pages": n, "captured_rows": n},
                                 "collection": proof, "source_url": ORIGIN + "/list", "pages_fetched": n})

    _planned(f, monkeypatch, proposal, reader=reader)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        api = {"reqId": "old", "method": "GET", "urlPath": "/list", "itemsPath": "items",
               "totalCount": 1, "sampleKeys": ["id", "area"]}
        payload = {**ctx, "page_snapshot": {"url": ORIGIN + "/view"}, "user_prompt": prompt, "captured_apis": [api]}
        first = await client.post(API + "/turn", json={**payload, "turn_request_id": "browser-observe"})
        plan = _frame(first, "ui.task_plan")
        contract = _frame(first, "turn.done")["verification"]["candidate"]
        save = {**ctx, "run_id": _frame(first, "ui.run")["run_id"], "name": "区域工单", "original": prompt,
                "intent": plan["intent"], "contract": contract, "fixed": []}
        assert (await client.post(API + "/task-drafts", json=save)).status_code == 409
        second = await client.post(API + "/turn", json={**payload, "turn_request_id": "browser-approved",
            "plan_token": plan["token"], "intent_digest": plan["intent_digest"], "task_contract": contract})
        save["run_id"] = _frame(second, "ui.run")["run_id"]
        saved = await client.post(API + "/task-drafts", json=save)
        assert saved.status_code == 200, saved.text
        draft = saved.json()
        for value in ("East", ORIGIN, "/list", TAB_A, "old", "browser-approved"):
            assert value not in json.dumps(draft)
        if teach:
            scope = (await client.get(API + "/task-drafts", params=ctx)).json()
            steps = [{"kind": "input", "frame": 1, "frame_origin": "main", "control": 1, "target": "s1.city"},
                     {"kind": "click", "frame": 1, "frame_origin": "main", "control": 2, "mark": "result"}]
            body = {k: ctx[k] for k in ("app_id", "agent_id", "mode")}
            body.update(scope=scope["scope"], name="区域查询演示", steps=steps, gaps=[], version=3,
                        base_id=draft["draft_id"], read_only=True)
            endpoint = API + "/task-drafts/teaching"
            for change in [{"read_only": False}, {"version": 1}, {"steps": steps[:1]},
                           {"steps": [{**steps[0], "target": "s1.unknown"}, steps[1]]},
                           {"steps": [{**steps[0], "kind": "check"}, steps[1]]},
                           {"steps": [{**steps[0], "kind": "manual"}, steps[1]]},
                           {"gaps": [{"after": 1, "reason": "timeout"}]},
                           {"steps": [steps[0], {**steps[1], "mark": "pagination"}]},
                           {"steps": [{**steps[0], "value": "private-example"}, steps[1]]}]:
                assert (await client.post(endpoint, json={**body, **change})).status_code == 409
            note = {**body, "steps": [{"kind": "click", "frame": 1, "frame_origin": "main", "control": 1, "mark": "pagination"}],
                    "base_id": None, "read_only": False, "gaps": [{"after": 1, "reason": "timeout"}]}
            draft_only = (await client.post(endpoint, json=note)).json()
            assert draft_only["runnable"] is False and draft_only["status"] == "needs_review"
            rejected = await client.post(API + "/turn", json={**payload, "turn_request_id": "draft-not-approved",
                "user_prompt": body["name"], "draft_trial": {"draft_id": draft_only["draft_id"], "values": {}}})
            assert "event: turn.done" not in rejected.text and "event: ui.task_plan" not in rejected.text
            linked = await client.post(endpoint, json=body)
            assert linked.status_code == 200, linked.text
            assert (await client.post(endpoint, json=body)).json() == linked.json()
            assert linked.json()["draft_id"] != draft["draft_id"]
            # W13. Neither the editor nor a skill extractor supplies executable resources.
            created = [draft, linked.json()]
            for origin in ("manual", "skill"):
                derive = {k: ctx[k] for k in ("app_id", "agent_id", "mode")}
                derive.update(action=origin, draft_id=draft["draft_id"], version=draft["edit_version"],
                              definition=draft["definition"])
                url = API + "/task-drafts/revisions"
                for bad in ({"targets": {}}, {"purpose": "observed"}, {"steps": []},
                            {"steps": [*draft["definition"]["steps"], {"op": "browser.evaluate"}]}):
                    denied = await client.post(url, json={**derive, "definition": {**draft["definition"], **bad}})
                    assert denied.status_code == 409
                derived = await client.post(url, json=derive)
                assert derived.status_code == 200, derived.text
                created.append(derived.json())
            assert len({d["flow_ref"]["task_id"] for d in created}) == 4
            assert len({d["flow_ref"]["definition_digest"] for d in created}) == 1
            assert all(d["definition"] == draft["definition"] for d in created)
            draft = linked.json()
            assert draft["summary"]["teaching"]["steps"] == steps
            assert draft["summary"]["exclusions"] == ["别导出"]
            assert "private-example" not in str((await client.get(API + "/task-drafts", params=ctx)).json())
            f.owner = "other"
            assert (await client.post(endpoint, json=body)).status_code in (403, 409)
            f.owner = "operator-a"
        fresh = {**api, "reqId": "new", "urlPath": "/list?city=West&page=1", "totalCount": 2}
        ctx = await bind(client, "wb_new_browser", tab=TAB_B)
        base = {**ctx, "page_snapshot": {"url": ORIGIN + "/view"}, "user_prompt": draft["prompt"]}
        trial = {"draft_id": draft["draft_id"], "flow_ref": draft["flow_ref"], "values": {"s1.city": "West"}}
        for i, choices in enumerate([
            [], [fresh, fresh], [{**fresh, "method": "POST"}], [{**fresh, "urlPath": "/x"}],
            [{**fresh, "urlPath": "/list?city=East"}], [{**fresh, "urlPath": "/list?city=East&city=West"}],
            [{**fresh, "urlPath": "/list?city=West&status=active"}],
            [{**fresh, "urlPath": "/list?city=West&page=1&page=2"}],
            [fresh, *[{**fresh, "urlPath": "/another"}] * 19, fresh],
        ]):
            denied = await client.post(API + "/turn", json={**base, "turn_request_id": f"browser-bad-{i}",
                "captured_apis": choices, "draft_trial": trial})
            assert "event: ui.task_plan" not in denied.text and "event: turn.done" not in denied.text
        review = await client.post(API + "/turn", json={**base, "turn_request_id": "browser-review",
            "captured_apis": [fresh], "draft_trial": trial})
        assert len(reads) == 2 and "event: ui.task_plan" in review.text, review.text
        prepared = _frame(review, "ui.task_plan")
        assert prepared["intent"]["sources"][0]["tab_id"] == TAB_B
        assert prepared["intent"]["sources"][0]["req_id"] == "new"
        changed = await client.post(API + "/turn", json={**base, "turn_request_id": "browser-shift",
            "captured_apis": [{**fresh, "urlPath": "/list?city=South"}], "task_contract": prepared["read_contract"],
            "plan_token": prepared["token"], "intent_digest": prepared["intent_digest"]})
        assert "event: turn.done" not in changed.text and len(reads) == 2
        review = await client.post(API + "/turn", json={**base, "turn_request_id": "browser-review-next",
            "captured_apis": [fresh], "draft_trial": trial})
        prepared = _frame(review, "ui.task_plan")
        result = await client.post(API + "/turn", json={**base, "turn_request_id": "browser-trial",
            "captured_apis": [fresh], "task_contract": prepared["read_contract"], "plan_token": prepared["token"],
            "intent_digest": prepared["intent_digest"]})
        assert "event: turn.done" in result.text, result.text
        receipt = _frame(result, "turn.done")["verification"]
        assert receipt["status"] == "verified" and str(receipt["facts"][0]["total"]) == "2"
        assert len(reads) == 3 and len(f.calls) == 2 and "West" in json.dumps(reads[-1])
        assert prepared["pin"]["flow_ref"] == draft["flow_ref"]
        if teach:
            scope = (await client.get(API + "/task-drafts", params=ctx)).json()
            passed = {row["draft_id"]: row["activation"]["passed"] for row in scope["drafts"] if "activation" in row}
            assert passed == {d["draft_id"]: int(d == draft) for d in created}
            return
        # Two concurrent editors. Editing is inert, freezing changes identity and qualification.
        edit_endpoint = API + "/task-drafts/revisions"
        edit = {k: ctx[k] for k in ("app_id", "agent_id", "mode")}
        edit.update(draft_id=draft["draft_id"], version=draft["edit_version"], action="edit")
        workflow = draft["definition"]
        for control in ("branch", "batch", "loop"):
            invalid = {**workflow, "steps": [*workflow["steps"], {"id": "control", "op": control}]}
            assert (await client.post(edit_endpoint, json={**edit, "definition": invalid})).status_code == 409
        assert len(reads) == 3
        invalid = {**workflow, "steps": workflow["steps"][:-1]}
        assert (await client.post(edit_endpoint, json={**edit, "definition": invalid})).status_code == 409
        edited = json.loads(json.dumps(workflow))
        edited["inputs"] = {}
        edited["steps"][0]["bindings"]["arg_1"] = {"source": "constant", "value": "West"}
        pending = await client.post(API + "/turn", json={**base, "turn_request_id": "preview-before-edit",
            "captured_apis": [fresh], "draft_trial": trial})
        old = _frame(pending, "ui.task_plan")
        edits = await asyncio.gather(*(client.post(edit_endpoint, json={**edit, "definition": edited})
                                       for _ in range(2)))
        assert sorted(r.status_code for r in edits) == [200, 409], [r.text for r in edits]
        saved = next(r.json() for r in edits if r.status_code == 200)
        assert saved["definition"] == workflow and saved["pending"] == edited
        frozen = await client.post(edit_endpoint, json={**edit, "action": "freeze", "version": saved["edit_version"]})
        assert frozen.status_code == 200, frozen.text
        latest = frozen.json()
        assert latest["flow_ref"]["task_id"] == draft["flow_ref"]["task_id"]
        assert latest["flow_ref"]["revision"] == 2 and latest["definition"] == edited
        entries = (await client.get(API + "/task-drafts", params=ctx)).json()["drafts"]
        assert len(entries) == 1 and entries[0]["activation"]["passed"] == 0
        assert entries[0]["summary"]["parameters"][0]["value"] == "West"
        denied = await client.post(API + "/turn", json={**base, "turn_request_id": "confirm-after-edit",
            "captured_apis": [fresh], "task_contract": old["read_contract"], "plan_token": old["token"],
            "intent_digest": old["intent_digest"]})
        assert "event: turn.done" not in denied.text and "event: ui.run" not in denied.text and len(reads) == 3
        denied = await client.post(API + "/turn", json={**base, "turn_request_id": "preview-old",
            "captured_apis": [fresh], "draft_trial": trial})
        assert "event: ui.task_plan" not in denied.text
        for idx, extra in enumerate([{"flow_ref": draft["flow_ref"]}, {"values": {"s1.city": "East"}},
                                     {"flow_ref": None}]):
            bad = {"draft_id": latest["draft_id"], "values": {}, "flow_ref": latest["flow_ref"], **extra}
            denied = await client.post(API + "/turn", json={**base, "turn_request_id": "invalid-r2-" + str(idx),
                "captured_apis": [fresh], "draft_trial": bad})
            assert "event: ui.task_plan" not in denied.text
        assert len(reads) == 3


def test_p52_history_does_not_persist_confirmation_or_draft_material(tmp_path):
    messages = [{"role": "assistant", "id": "msg-1", "content": "report", "verifiedInput": {"original": "secret-1"},
                 "taskPlan": {"token": "secret-2"}, "verificationCandidate": {"url": "secret-3"},
                 "collectionView": {"recovered": ["secret-4"]},
                 "collections": [{"coverage": {"status": "partial"}, "recovered_dataset_id": "secret-5"}]}]
    history_store.save_session_snapshot(wb_session_id="wb_history_safe", app_id=APP, app_name="App", owner_key="operator-a",
                                        base_dir=tmp_path, messages=messages)
    saved, = tmp_path.rglob("messages.jsonl")
    assert "secret-" not in saved.read_text(encoding="utf8")


def test_p52_definition_checks_types_and_parameter_roundtrip():
    from jiuwenswarm.genesis_workbench.task_drafts import ReadPlan, prepare_trial
    from jiuwenswarm.genesis_workbench.task_planning import digest

    data = {
        "name": "月报", "destination": "local",
        "sources": [{"kind": "api", "app_id": APP, "grain": "record", "key_path": "id",
                     "items_path": "rows", "dependency": digest(ORIGIN + "/report")}],
        "goals": [{"kind": "metric", "metric": {"metric": "count", "date_column": "date", "time_bucket": "day"}},
                  {"kind": "chart"}, {"kind": "docx"}],
        "parameters": [{"target": "g1.from_date", "type": "date", "mode": "ask"},
                       {"target": "g1.until_date", "type": "date", "mode": "fixed", "value": "2026-02-01"}],
        "checks": ["source_identity", "scope", "snapshot", "unique_keys", "complete", "no_external_delivery",
                   "g1.metric", "g2.chart", "g3.docx"],
        "context": ["仓库"], "exclusions": ["不要发送"],
    }
    draft = ReadPlan.model_validate(data)
    assert ReadPlan.model_validate_json(draft.model_dump_json()) == draft
    for bad in [{"checks": []}, {"destination": "mail"}, {"goals": data["goals"][::-1]},
                {"parameters": [{**data["parameters"][1], "value": False}]},
                {"parameters": [{**data["parameters"][0], "target": "s2.zone"}]}]:
        with pytest.raises(ValueError):
            ReadPlan.model_validate({**data, **bad})
    api = {"tab_id": TAB_A, "reqId": "req", "urlPath": "/report", "trial_query": "", "method": "GET", "itemsPath": "rows"}
    intent, contract = prepare_trial(draft, {"g1.from_date": "2026-01-01"}, {TAB_A: APP}, {APP: [ORIGIN]}, [api], {}, TAB_A)
    assert contract.metrics[0].from_date == "2026-01-01" and contract.metrics[0].until_date == "2026-02-01"
    assert contract.formats == ["docx"] and contract.charts and intent.exclusions == ["不要发送"]


async def test_p54_legacy_skills_never_dispatch_or_overwrite_old_files(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    slug = make_skill(f)
    folder = tmp_path / "skills" / slug
    path = folder / "meta" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.pop("admission_version", None)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    old = path.read_bytes()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        direct = await client.get(API + "/run-definition", params={**ctx, "task_id": slug})
        assert direct.status_code in (403, 409, 422)
        catalog = (await client.get(API + "/task-drafts", params=ctx)).json()
        assert not catalog["drafts"] and not catalog["methods"] and "legacy" not in catalog
        assert path.read_bytes() == old
        assert not f.calls


@pytest.mark.parametrize("relative", ["workflow/steps.json", "meta/locators.json"])
async def test_p54_observer_rechecks_compiled_inputs_before_admission(tmp_path, monkeypatch, relative):
    f = runtime_fixture(tmp_path, monkeypatch)
    slug = make_skill(f)
    path = tmp_path / "skills" / slug / relative
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        context = await bind(client)
        initial = await prepare(client, context, slug)
        if relative.startswith("workflow"):
            raw = json.loads(path.read_bytes())
            raw["steps"][0]["url"] = ORIGIN + "/different"
            path.write_text(json.dumps(raw), encoding="utf-8")
        else:
            path.unlink()
        params = {**context, "task_id": slug}
        assert (await client.get(API + "/run-definition", params=params)).status_code in {409, 422}
        assert (await client.post(API + "/runs", json=initial)).status_code in {409, 422}
        assert not f.calls


async def test_p54_method_revision_and_recorded_notes_are_separate(tmp_path, monkeypatch):
    f = runtime_fixture(tmp_path, monkeypatch)
    slug = "review-method"
    skills = tmp_path / "skills"
    for key in [slug, "old-record", "foreign-record"]:
        folder = skills / key
        folder.mkdir(parents=True)
        app_id = APP if key != "foreign-record" else "other"
        source = "" if key == slug else f"source: workbench-recorder\napp_id: {app_id}\n"
        (folder / "SKILL.md").write_text(f"---\nname: {key}\n{source}---\nReview guide", encoding="utf-8")
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: WorkbenchAgentOption(
        agent_id="default-general", name="Expert", kind="expert", skills=[slug, "old-record", "foreign-record"],
    ))
    prompt = "Use my review method"
    _planned(f, monkeypatch, {"route": "skill", "goals": [{"quote": prompt, "kind": "skill"}]})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        catalog = (await client.get(API + "/task-drafts", params=ctx)).json()
        assert [m["slug"] for m in catalog["methods"]] == [slug]
        assert not catalog["drafts"] and "legacy" not in catalog
        data = {**ctx, "user_prompt": prompt, "explicit_skill_slug": slug,
                "method_revision": catalog["methods"][0]["revision"]}
        first = await client.post(API + "/turn", json={**data, "turn_request_id": "method-current"})
        assert "agent" in f.calls and "verified" not in first.text
        f.calls.clear()
        (skills / slug / "SKILL.md").write_text(f"---\nname: {slug}\n---\nChanged guide", encoding="utf-8")
        stale = await client.post(API + "/turn", json={**data, "turn_request_id": "method-stale"})
        assert "event: turn.incomplete" in stale.text and "event: turn.done" not in stale.text
        assert not f.calls


@pytest.mark.parametrize("stale", ["none", "previous_query", "rows_only"])
async def test_p58_business_calendar_frozen_query_and_replay(tmp_path, monkeypatch, stale):
    from datetime import datetime, timezone
    from fastapi import FastAPI
    from jiuwenswarm.genesis_workbench import read_plan
    from jiuwenswarm.genesis_workbench.datasets import load_dataset
    from jiuwenswarm.genesis_workbench.session_storage import cleanup_session_storage
    from jiuwenswarm.genesis_workbench.batch_store import encode
    from jiuwenswarm.genesis_workbench.task_drafts import DraftStore
    from jiuwenswarm.genesis_workbench.task_planning import digest

    fixture = runtime_fixture(tmp_path, monkeypatch)
    clock = [datetime(2024, 2, 29, 15, 59, tzinfo=timezone.utc)]
    monkeypatch.setattr(read_plan, "_now", lambda: clock[0])
    business = FastAPI()
    requests = []

    @business.get("/list")
    async def search(q: str):
        requests.append(q)
        return [{"id": i, "day": day, "q": q} for i, day in enumerate(
            ["2024-01-31", "2024-02-01", "2024-02-29", "2024-03-01"],
        )]

    async def reader(name, args):
        assert name == "workbench_capture_api"
        with pytest.raises(runtime_bridge.WorkbenchError) as blocked:
            await asyncio.to_thread(cleanup_session_storage, execution.match_context(ctx).directory)
        assert blocked.value.code == "WORKBENCH_TURN_BUSY"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=business), base_url=ORIGIN) as target:
            rows = (await target.get("/list", params=args["scope_filters"])).json()
        word = requests[-1]
        if stale != "none":
            # A delayed response can have the same IDs, dates and count as the current query.
            rows = [{**row, "q": "足球"} for row in rows]
            if stale == "previous_query":
                word = "足球"
        proof = {"protocol": "snapshot_v1", "snapshot_digest": "a"*64, "key_path": "id", "grain": "record",
                 "scope_fields": ["q"], "scope_values": {"q": word}, "items_path": "items",
                 "scope_digest": sha256(encode([ORIGIN, "/list", "items", [["q", word]]])).hexdigest(),
                 "key_digest": sha256(encode([0, 1, 2, 3])).hexdigest(), "page_rows": [4],
                 "received_rows": 4, "terminated": True}
        return True, json.dumps({"ok": True, "records": rows, "collection": proof,
                                 "coverage": {"status": "complete", "captured_pages": 1, "captured_rows": 4},
                                 "source_url": ORIGIN + "/list", "pages_fetched": 1})

    # Exercise production tool selection and lazy authorization, replacing the stdio endpoint only.
    from contextlib import asynccontextmanager
    from mcp.client import stdio
    import mcp
    from jiuwenswarm.genesis_workbench import workbench_toolset

    launches = []

    def launch(**options):
        launches.append(options)
        return ["fixture"], {}

    @asynccontextmanager
    async def pipe(server):
        assert server.command == "fixture"
        yield None, None

    async def initialize():
        pass

    async def call(name, args):
        ok, text = await reader(name, args)
        return SimpleNamespace(isError=not ok, content=[SimpleNamespace(type="text", text=text)])

    @asynccontextmanager
    async def session(*_):
        yield SimpleNamespace(initialize=initialize, call_tool=call)

    monkeypatch.setattr(workbench_toolset, "resolve_workbench_browser_launch", launch)
    monkeypatch.setattr(stdio, "stdio_client", pipe)
    monkeypatch.setattr(mcp, "ClientSession", session)

    async def offline(**kwargs):
        fixture.calls.append("model-start")
        raise RuntimeError("Model disabled")

    monkeypatch.setattr(fixture.bridge, "_build_deep_agent", offline)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        execution = fixture.bridge.execution
        store = DraftStore(tmp_path, execution.match_context(ctx).binding)
        plan = read_plan.ReadPlan.model_validate({
            "name": "Orders", "time_zone": "Asia/Shanghai",
            "sources": [{"kind": "api", "app_id": APP, "grain": "record", "key_path": "id",
                         "items_path": "items", "dependency": digest(ORIGIN + "/list")}],
            "goals": [{"kind": "metric", "metric": {"metric": "count", "date_column": "day", "time_bucket": "day"}}],
            "parameters": [{"target": "s1.q", "type": "string", "mode": "ask"},
                           *[{"target": "g1." + key, "type": "date", "mode": "relative_date", "period": "previous_month"}
                             for key in ("from_date", "until_date")]],
            "checks": ["source_identity", "scope", "snapshot", "unique_keys", "complete", "no_external_delivery", "g1.metric"],
            "context": [], "exclusions": [],
        })
        saved = store._persist(plan, "original")
        trial = {"draft_id": saved["draft_id"], "flow_ref": saved["flow_ref"], "values": {"s1.q": "篮球"}}
        api = {"reqId": "fresh", "urlPath": "/list?q=篮球&page=1", "method": "GET", "itemsPath": "items",
               "totalCount": 4, "sampleKeys": ["id", "q", "day"]}
        base = {**ctx, "page_snapshot": {"url": ORIGIN + "/view"}, "user_prompt": plan.prompt(),
                "captured_apis": [api]}
        for i, extra in enumerate([{"user_prompt": "Orders 排除退货"}, {"draft_trial": {**trial, "values": {"s1.q": "足球"}}}]):
            denied = await client.post(API + "/turn", json={**base, "draft_trial": trial,
                "turn_request_id": f"invalid-period-{i}", **extra})
            assert "turn.done" not in denied.text and "event: ui.task_plan" not in denied.text

        previews = {}

        async def review(key):
            response = await client.post(API + "/turn", json={**base, "draft_trial": trial, "turn_request_id": key})
            assert "event: ui.task_plan" in response.text, response.text
            preview = _frame(response, "ui.task_plan")
            start = _frame(response, "turn.started")
            assert not start["browser_unavailable"] and not start["loaded_capabilities"]
            previews[key] = preview
            return {**base, "task_contract": preview["read_contract"], "plan_token": preview["token"],
                    "intent_digest": preview["intent_digest"], "turn_request_id": key + "-confirm"}

        old = await review("prior-month")
        assert not fixture.calls
        assert not launches
        assert old["task_contract"]["metrics"][0]["from_date"] == "2024-01-01"
        clock[0] = datetime(2024, 2, 29, 16, 1, tzinfo=timezone.utc)
        expired = await client.post(API + "/turn", json=old)
        assert "workbenchPlan.dateChanged" in expired.text and not requests
        current = await review("current-month")
        metric = current["task_contract"]["metrics"][0]
        assert [metric["from_date"], metric["until_date"]] == ["2024-02-01", "2024-03-01"]
        result = await client.post(API + "/turn", json=current)
        if stale != "none":
            assert requests == ["篮球"]
            assert "event: turn.done" not in result.text
            assert _frame(result, "turn.incomplete")["detail_key"] == "workbenchPlan.scopeConflict"
            run_id = _frame(result, "ui.run")["run_id"]
            snapshot_result = await client.get(f"{API}/runs/{run_id}", params=ctx)
            assert snapshot_result.status_code == 200
            assert snapshot_result.json()["verification"] == "unknown"
            assert snapshot_result.json()["status"] != "completed"
            catalog = (await client.get(API + "/task-drafts", params=ctx)).json()
            assert next(row["activation"]["passed"] for row in catalog["drafts"]
                        if row["draft_id"] == saved["draft_id"]) == 0
            await client.post(API + "/turn", json=current)
            assert requests == ["篮球"]
            return
        assert "event: turn.done" in result.text, result.text
        receipt = _frame(result, "turn.done")["verification"]
        assert receipt["status"] == "verified" and str(receipt["facts"][0]["total"]) == "2"
        active = execution.match_context(ctx)
        _, datasets = execution.verified_input(active, _frame(result, "ui.run")["run_id"])
        dataset, = [key for key, metadata in datasets.items() if metadata["source_kind"] == "api_capture"]
        _, rows = load_dataset(active.directory, dataset)
        assert [(row["id"], row["q"]) for row in rows] == [(i, "篮球") for i in range(4)]
        assert [row["id"] for row in rows if row["day"].startswith("2024-02-")] == [1, 2]
        save = {**ctx, "run_id": _frame(result, "ui.run")["run_id"], "name": "Monthly", "original": plan.prompt(),
                "intent": previews["current-month"]["intent"], "contract": current["task_contract"], "fixed": [],
                "relative_dates": {"g1": "previous_month"}, "time_zone": "Asia/Shanghai"}
        for bad in ({"time_zone": None}, {"time_zone": "Bad/Zone"}, {"fixed": ["g1.until_date"]},
                    {"relative_dates": {"s1": "previous_day"}}, {"relative_dates": {"g2": "previous_month"}}):
            assert (await client.post(API + "/task-drafts", json={**save, **bad})).status_code in (409, 422)
        rebuilt = await client.post(API + "/task-drafts", json=save)
        assert rebuilt.status_code == 200, rebuilt.text
        summary = rebuilt.json()["summary"]
        assert summary["time_zone"] == "Asia/Shanghai"
        assert [p.get("period") for p in summary["parameters"]] == [None, "previous_month", "previous_month"]
        clock[0] = datetime(2024, 4, 1, tzinfo=timezone.utc)
        duplicate = await client.post(API + "/turn", json=current)
        assert _frame(duplicate, "turn.incomplete")["run_id"] == _frame(result, "ui.run")["run_id"]
        replay = await client.post(API + "/turn", json={**current, "turn_request_id": "duplicate-key-change"})
        assert "turn.done" not in replay.text and requests == ["篮球"]
        assert len(launches) == 1
        assert launches[0]["tab_id"] == TAB_A and not launches[0]["auto_open"]
        assert launches[0]["app_id"] == APP and launches[0]["allowed_origins"] == [ORIGIN]
        assert not fixture.calls

        async def passed():
            catalog = (await client.get(API + "/task-drafts", params=ctx)).json()
            return next(row["activation"]["passed"] for row in catalog["drafts"]
                        if row["draft_id"] == saved["draft_id"])

        assert await passed() == 1
        clock[0] = datetime(2024, 3, 15, tzinfo=timezone.utc)
        repeat = await client.post(API + "/turn", json=await review("same-effective-period"))
        assert "event: turn.done" in repeat.text and await passed() == 1
        clock[0] = datetime(2024, 4, 1, tzinfo=timezone.utc)
        next_month = await client.post(API + "/turn", json=await review("new-effective-period"))
        assert _frame(next_month, "turn.done")["verification"]["facts"][0]["total"] in (1, "1")
        assert await passed() == 2 and requests == ["篮球"] * 3
        session = execution.match_context(ctx)
        state = session.store.get_state(_frame(next_month, "ui.run")["run_id"])
        state.pop("requirements")
        session.store.save_state(state["run_id"], state)
        assert await passed() == 0


@pytest.mark.parametrize("fault", ["skipped", "deleted", "inputs", "forged", "foreign_trace", "copied", "page"])
async def test_p58_checkpoint_cannot_claim_completion_or_resume(tmp_path, monkeypatch, fault):
    fixture = runtime_fixture(tmp_path, monkeypatch)
    slug = make_skill(fixture)
    execution = fixture.bridge.execution
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        request = await prepare(client, ctx, slug)
        session = execution.match_context(ctx)
        state, created = execution._prepare(session, slug, {}, request["request_id"], request["revision"])
        assert created
        run_id = state["run_id"]
        state.update(status="paused", current_step_index=1)
        if fault == "deleted":
            state.pop("requirements")
        if fault == "inputs":
            state.update(params={"q": "other"}, current_step_index=0)
        if fault == "forged":
            state.update(status="completed", current_step_index=0)
        if fault == "foreign_trace":
            state.update(status="completed", trace=[{"step_id": "wrong", "op": "navigate", "status": "done"}])
        if fault == "copied":
            step_id, op = state["requirements"]["step_order"][0]
            state.update(status="completed", trace=[{"step_id": step_id, "op": op, "status": "done"}])
        if fault == "page":
            state.update(current_step_index=0, verified_page_url=ORIGIN + "/other")
        session.store.save_state(run_id, state)
        url = f"{API}/runs/{run_id}"
        assert (await client.get(url, params=ctx)).status_code == 409
        assert (await client.post(API + "/runs", json=request)).status_code == 409
        resumed = await client.post(url + "/resume", json={**ctx, "expected_state_version": state["state_version"]})
        assert resumed.status_code == 409 and not execution.workers


async def test_p58_bound_query_executes_once_and_never_injects_filters(tmp_path, monkeypatch):
    fixture = runtime_fixture(tmp_path, monkeypatch)

    class Executor:
        def __init__(self, **_):
            pass

        def __call__(self, step, *_):
            fixture.calls.append(step["url"])
            return {"ok": True}

        def close(self):
            pass

    monkeypatch.setattr(runtime_execution, "McpStdioStepExecutor", Executor)
    slug = compile_automation_skill({
        "name": "Bound orders", "app_id": APP, "page_url": ORIGIN + "/",
        "params_schema": [{"name": "q", "type": "string", "required": True}],
        "steps": [{"op": "navigate", "url": ORIGIN + "/orders?q={{q}}"}],
    }, skills_dir=fixture.bridge.execution.skills_dir)["slug"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        request = await prepare(client, ctx, slug)
        for i, invalid in enumerate([True, 1, ["x"], "   ", None]):
            bad = {**request, "params": {"q": invalid}, "request_id": "invalid-type-" + str(i)}
            assert (await client.post(API + "/runs", json=bad)).status_code == 422
        assert not fixture.calls
        request["params"] = {"q": "篮球&team=all#1"}
        admitted = await client.post(API + "/runs", json=request)
        assert admitted.status_code == 202, admitted.text
        result = await snapshot(client, ctx, admitted.json()["run_id"], "completed")
        assert result["verification"] == "unknown"
        assert (await client.post(API + "/runs", json=request)).status_code == 202
        assert (await client.post(API + "/runs", json={**request, "params": {"q": "足球"}})).status_code == 409
        assert fixture.calls == [ORIGIN + "/orders?q=%E7%AF%AE%E7%90%83%26team%3Dall%231"]


async def test_collection_review_notice_chromium(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench.datasets import save_dataset
    from jiuwenswarm.genesis_workbench.sql_query import query_datasets
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    chrome = os.environ.get("WORKPAL_TEST_CHROMIUM")
    front = Path(__file__).resolve().parents[3] / "jiuwenswarm/channels/web/frontend"
    if not chrome or not (front / "node_modules/esbuild").is_dir():
        pytest.skip("Set WORKPAL_TEST_CHROMIUM and install frontend dependencies")
    playwright = pytest.importorskip("playwright.async_api")
    if os.name == "nt":
        (Path(os.environ["USERPROFILE"]) / "AppData" / "Local").mkdir(parents=True, exist_ok=True)
    fixture = runtime_fixture(tmp_path, monkeypatch)
    script = """
      require('esbuild').buildSync({stdin:{contents:`
        import {createRoot} from 'react-dom/client';
        import {WorkbenchCollectionCard} from './src/genesis/workbench/WorkbenchCollectionCard';
        import {WorkbenchReviewNotice} from './src/genesis/workbench/WorkbenchReviewNotice';
        import {resolveWorkbenchReviewNotice} from './src/genesis/workbench/workbenchUxHelpers';
        import i18n from './src/i18n';
        const root = createRoot(document.querySelector('main'));
        window.renderCards = async ({cards, timeline, language}) => {
          await i18n.changeLanguage(language);
          const t = i18n.t.bind(i18n);
          const notice = resolveWorkbenchReviewNotice({
            role:'assistant', content:'', turnOutcome:'observed', collections:cards, timeline,
          });
          root.render(<>{cards.map(item =>
            <WorkbenchCollectionCard key={item.dataset_id} item={item} t={t} history={false}
              onDraft={() => {throw Error('unexpected draft')}}/>)}
            {notice && <WorkbenchReviewNotice notice={notice}/>}</>);
        };
      `,resolveDir:process.cwd(),loader:'tsx'},bundle:true,jsx:'automatic',platform:'browser',
      define:{'import.meta.env':'{}'},outfile:process.argv[1]});
    """
    bundle = tmp_path / "review.js"
    subprocess.run(["node", "-e", script, str(bundle)], cwd=front, check=True, timeout=45)
    async with playwright.async_playwright() as pw, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost",
    ) as client:
        ctx = await bind(client)
        directory = fixture.bridge.execution.authorize(ctx["wb_session_id"], ctx["session_instance_id"]).directory
        meta, _, _ = save_dataset(
            directory, json.dumps([{"id": str(i), "item": "A"} for i in range(45)]), name="Orders",
            source_kind="visible_table", source_app_id=APP, source_url=ORIGIN + "/orders", pages_fetched=5,
            coverage={"channel": "ui_pagination", "status": "unknown", "captured_pages": 5, "captured_rows": 45,
                      "traversal": "exhausted", "reason": "FULL_SCOPE_UNVERIFIED"},
        )
        cards = []
        collector = WorkbenchTurnEventCollector(
            directory, APP, "Orders", "guided_auto", runtime_permissions=frozenset({"read_api_data", "read_attachment"}),
            emit=lambda event, payload: cards.append(payload) if event == "ui.collection" else None,
        )
        collector.emit_collection(meta, required_full=True)
        source = meta["dataset_id"]
        for index in range(4):
            result = query_datasets(directory, {"orders": source}, "SELECT id, item FROM orders", f"Result {index}")
            collector.note_calculation(result, terminal=False)
            source = result["dataset_id"]
        assert len(cards) == 5 and collector.can_deliver_observed_review
        assert all(c["coverage"]["observed_calculation"] for c in cards[1:])
        assert not any(c["coverage"].get("snapshot_verified") for c in cards)
        browser = await pw.chromium.launch(executable_path=chrome)
        try:
            page = await browser.new_page(viewport={"width": 360, "height": 780})
            page.set_default_timeout(5000)
            await page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<main></main>"))
            await page.goto("http://localhost/")
            await page.add_style_tag(path=str(front / "src/genesis/workbench/workbench.css"))
            await page.add_script_tag(path=str(bundle))
            for language, timeline, phrase in [
                ("zh", [{"status": "error"}, {"status": "done"}], "基于页面读取生成，重要数据请人工核实"),
                ("en", [], "Extracted from page view — please verify important data manually."),
            ]:
                await page.evaluate("data => window.renderCards(data)", {
                    "cards": cards, "timeline": timeline, "language": language,
                })
                notice = page.get_by_role("note").filter(has_text=phrase)
                await notice.wait_for()
                assert await notice.get_attribute("data-reason") == "ui_table_extract"
                assert await page.locator(".gwb-review-notice--caution").count() == 1
                assert await page.locator(".gwb-collection-card--complete").count() == 5
                assert await page.locator('input[type="file"], .gwb-review-notice--subtle, button').count() == 0
                assert "45" in await page.locator("main").inner_text()
        finally:
            await browser.close()


async def test_p59_chromium_editor_roundtrip_registered_api(tmp_path, monkeypatch):
    """Drive production React and HTTP handlers with a simulated tab and in-process transport."""
    from jiuwenswarm.genesis_workbench.read_plan import ReadPlan
    from jiuwenswarm.genesis_workbench.task_drafts import DraftStore
    from jiuwenswarm.genesis_workbench.task_planning import digest

    chrome = os.environ.get("WORKPAL_TEST_CHROMIUM")
    front = Path(__file__).resolve().parents[3] / "jiuwenswarm/channels/web/frontend"
    if not chrome or not (front / "node_modules/esbuild").is_dir():
        pytest.skip("Set WORKPAL_TEST_CHROMIUM and install frontend dependencies")
    playwright = pytest.importorskip("playwright.async_api")
    if os.name == "nt":
        (Path(os.environ["USERPROFILE"]) / "AppData" / "Local").mkdir(parents=True, exist_ok=True)
    fixture = runtime_fixture(tmp_path, monkeypatch)
    binding = fixture.bridge.execution.draft_binding(APP, "default-general", "guided_auto")
    store = DraftStore(tmp_path, binding)
    draft = store._persist(ReadPlan.model_validate({
        "name": "Order count", "sources": [{"kind": "api", "app_id": APP, "grain": "record",
        "key_path": "id", "items_path": "items", "dependency": digest(ORIGIN + "/list")}],
        "parameters": [{"target": "s1.area", "type": "string", "mode": "ask"}],
        "goals": [{"kind": "metric", "metric": {"metric": "count"}}], "context": [], "exclusions": [],
        "checks": ["source_identity", "scope", "snapshot", "unique_keys", "complete", "no_external_delivery", "g1.metric"],
    }), "case")
    script = """
      const esbuild = require('esbuild');
      esbuild.build({stdin:{contents:`
        import {createRoot} from 'react-dom/client';
        import './src/i18n';
        import {TaskDraftList} from './src/genesis/workbench/TaskDraftCards';
        import {TaskMaintenance} from './src/genesis/workbench/TaskMaintenance';
        const root = createRoot(document.querySelector('main'));
        window.openView = expert => root.render(expert ? <TaskMaintenance/> :
          <TaskDraftList appId="orders" agentId="default-general"
            mode="guided_auto" disabled={false} onTrial={(p, trial) => window.trial=trial}/>);
        window.openView(false);
      `,resolveDir:process.cwd(),loader:'tsx'},bundle:true,jsx:'automatic',platform:'browser',
      loader:{'.svg':'dataurl','.png':'dataurl','.jpg':'dataurl','.woff':'empty','.woff2':'empty','.ttf':'empty'},
      plugins:[{name:'tabs',setup(build){
        build.onResolve({filter:/useWorkbenchStore$/}, () => ({path:'state',namespace:'mock'}));
        build.onLoad({filter:/.*/,namespace:'mock'}, () => ({contents:`
          export const isElectronWorkbenchAvailable=()=> false;
          export const resolveEffectiveExecMode=()=> 'guided_auto';
          export const resolveEffectiveAgentId=()=> 'default-general';
          export const useWorkbenchStore=fn=>fn({activeTabId:'a',openTabs:[{tabId:'a',appId:'orders',title:'Orders'}],
            personalApps:[],orgApps:[],selectedAgentByTab:{}});
        `}));
      }}],define:{'import.meta.env':'{}'},outfile:process.argv[1]}).catch(()=>{process.exitCode=1;});
    """
    bundle = tmp_path / "drawer.js"
    subprocess.run(["node", "-e", script, str(bundle)], cwd=front, check=True, timeout=45)
    calls = []
    async with playwright.async_playwright() as pw, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost",
    ) as client:
        async def route(request_route):
            req = request_route.request
            if "/api/genesis/workbench/runtime/" not in req.url:
                await request_route.fulfill(content_type="text/html", body="<main></main>")
                return
            path = API + "/" + req.url.split("/runtime/")[1]
            response = await client.request(req.method, path, content=req.post_data)
            calls.append((req.method, response.status_code))
            await request_route.fulfill(status=response.status_code, content_type="application/json", body=response.content)

        browser = await pw.chromium.launch(executable_path=chrome)
        try:
            page = await browser.new_page(viewport={"width": 360, "height": 780})
            page.set_default_timeout(5000)
            await page.route("**/*", route)
            await page.goto("http://localhost/")
            await page.add_style_tag(path=str(front / "src/genesis/workbench/workbench.css"))
            await page.add_script_tag(path=str(bundle))
            by = page.get_by_test_id
            await by("workbench-draft-select").click()
            await by("workbench-edit-task").click()
            await by("workbench-expert").click()
            await by("workbench-timeout").fill("8")
            await by("workbench-simple").click()
            await by("workbench-group-g1").fill("department")
            assert await by("workbench-draft-trial").count() == 0
            assert await by("workbench-draft-select").is_disabled()
            await by("workbench-save-settings").click()
            await by("workbench-freeze").wait_for()
            changes = await by("workbench-revision-changes").inner_text()
            assert "department" in changes and "→ 8" in changes
            assert await by("workbench-draft-trial").count() == 0
            await page.evaluate("window.openView(true)")
            await by("workbench-maintain-app").wait_for()
            await by("workbench-timeout").wait_for()
            assert await by("workbench-timeout").input_value() == "8"
            assert await by("workbench-group-g1").input_value() == "department"
            await by("workbench-freeze").click()
            await by("workbench-commit-settings").click()
            row = page.locator(".wfs-flow-item").filter(has_text="Order count")
            await row.get_by_text("r2", exact=True).wait_for()
            await page.evaluate("window.openView(false)")
            await by("workbench-draft-select").click()
            await by("workbench-draft-value-s1.area").fill("West")
            await by("workbench-draft-trial").click()
            trial = await page.evaluate("window.trial")
            assert trial["flow_ref"]["revision"] == 2 and trial["values"] == {"s1.area": "West"}
            assert trial["draft_id"] != draft["draft_id"]
            current = store.load(trial["draft_id"])
            assert current.timeout_ms == 8000 and current.goals[0].metric.group_column == "department"
            fixture.access["design"] = False
            await page.evaluate("window.openView(true)")
            await by("workbench-maintain-app").wait_for()
            await by("workbench-maintain-readonly").wait_for()
            assert await by("workbench-editor").count() == 0
            assert all(status == 200 for _, status in calls) and calls.count(("POST", 200)) == 2
            assert not fixture.calls
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_p510_repair_is_opt_in_minimal_and_never_executes(tmp_path, monkeypatch):
    fixture = runtime_fixture(tmp_path, monkeypatch)
    calls = []
    output = ['{"index":1}']

    async def invoke(messages, **options):
        calls.append((messages, options))
        return SimpleNamespace(content=output[0])

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        url = API + "/task-drafts"
        catalog = (await client.get(url, params=ctx)).json()
        payload = {k: ctx[k] for k in ("app_id", "agent_id", "mode")}
        profiles = [{"relation": "other", "symbol": "none"}, {"relation": "next", "symbol": "image"}]
        payload.update(scope=catalog["scope"], approved=True, candidates=profiles)
        monkeypatch.setattr(runtime_bridge, "get_config", lambda: {})
        assert (await client.post(url + "/repair", json=payload)).status_code != 200
        config = {"model_client_config": {"model_name": "repair-only"}}
        monkeypatch.setattr(runtime_bridge, "get_config", lambda: {"models": {"workbench_repair": config}})
        monkeypatch.setattr("jiuwenswarm.server.runtime.agent_adapter.model_factory.build_model_from_entry",
                            lambda *args: SimpleNamespace(invoke=invoke))
        assert (await client.get(url, params=ctx)).json()["repair"] is None
        config["model_client_config"].update(api_base="https://helper.invalid/v1", api_key="test-only-secret")
        catalog = (await client.get(url, params=ctx)).json()
        assert set(catalog["repair"]) == {"host", "revision"} and catalog["repair"]["host"] == "helper.invalid"
        assert "test-only-secret" not in json.dumps(catalog)
        payload["provider_revision"] = catalog["repair"]["revision"]
        config["model_client_config"]["api_base"] = "https://other.invalid/v1"
        assert (await client.post(url + "/repair", json=payload)).status_code != 200
        config["model_client_config"]["api_base"] = "https://helper.invalid/v1"
        for extra in ({"approved": False}, {"scope": "b" * 64}, {"image": "sensitive"},
                      {"candidates": [dict(profiles[0], text="Submit form")]}, {"candidates": profiles * 2}):
            assert (await client.post(url + "/repair", json={**payload, **extra})).status_code != 200
        fixture.access["design"] = False
        assert (await client.post(url + "/repair", json=payload)).status_code != 200
        fixture.access["design"] = True
        assert not calls
        result = await client.post(url + "/repair", json=payload)
        assert result.status_code == 200 and result.json() == {"index": 1, "advisory": True}, result.text
        messages, options = calls[0]
        assert len(messages) == 2 and not options.get("tools")
        assert json.loads(messages[1]["content"]) == {"candidates": profiles}
        for bad in ['{"index":0}', '{"index":true}', '{"index":1,"click":true}', '{"index":0,"index":1}', 'Submit']:
            output[0] = bad
            result = await client.post(url + "/repair", json=payload)
            assert result.status_code != 200 and "Submit" not in result.text
        assert len(calls) == 6 and not fixture.calls
        assert (await client.get(url, params=ctx)).json()["repair"] == catalog["repair"]

        async def tool_call(messages, **options):
            return SimpleNamespace(content='{"index":1}', tool_calls=[{"name": "browser_click"}])

        monkeypatch.setattr("jiuwenswarm.server.runtime.agent_adapter.model_factory.build_model_from_entry",
                            lambda *args: SimpleNamespace(invoke=tool_call))
        assert (await client.post(url + "/repair", json=payload)).status_code == 409

        async def revoke(messages, **options):
            fixture.access["design"] = False
            return SimpleNamespace(content='{"index":1}')

        monkeypatch.setattr("jiuwenswarm.server.runtime.agent_adapter.model_factory.build_model_from_entry",
                            lambda *args: SimpleNamespace(invoke=revoke))
        assert (await client.post(url + "/repair", json=payload)).status_code == 403
        fixture.access["design"] = True

        def broken_config():
            raise ValueError("helper config unavailable")

        monkeypatch.setattr(runtime_bridge, "get_config", broken_config)
        response = await client.get(url, params=ctx)
        assert response.status_code == 200 and response.json()["repair"] is None
        assert not (await client.get(url, params=ctx)).json()["drafts"]

@pytest.mark.asyncio
async def test_p510_loopback_model_wire_projection(tmp_path, monkeypatch):
    """Exercise the actual model transport against an offline OpenAI-compatible test server."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    captured = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            captured.append((self.path, json.loads(self.rfile.read(int(self.headers["content-length"])))))
            data = json.dumps({"id": "test", "object": "chat.completion", "model": "fixture", "created": 1,
                               "choices": [{"index": 0, "finish_reason": "stop", "message": {
                                   "role": "assistant", "content": '{"index":0}'}}],
                               "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    fixture = runtime_fixture(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as service:
        Thread(target=service.serve_forever, daemon=True).start()
        try:
            config = {"model_client_config": {
                "model_name": "fixture", "client_provider": "OpenAI", "api_key": "fixture-only",
                "api_base": f"http://127.0.0.1:{service.server_port}/v1",
            }}
            monkeypatch.setattr(runtime_bridge, "get_config", lambda: {"models": {"workbench_repair": config}})
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
                ctx = await bind(client)
                url = API + "/task-drafts"
                catalog = (await client.get(url, params=ctx)).json()
                assert not captured
                payload = {k: ctx[k] for k in ("app_id", "agent_id", "mode")}
                payload.update(scope=catalog["scope"], provider_revision=catalog["repair"]["revision"],
                               approved=True, candidates=[{"relation": "next", "symbol": "image"}])
                result = await client.post(url + "/repair", json=payload)
                assert result.status_code == 200 and result.json() == {"index": 0, "advisory": True}, result.text
            (path, wire), = captured
            assert path == "/v1/chat/completions"
            assert not wire.get("tools") and not wire.get("functions")
            system, user = wire["messages"]
            assert system["role"] == "system" and user["role"] == "user"
            assert json.loads(user["content"]) == {"candidates": payload["candidates"]}
            assert not any(token in json.dumps(wire) for token in (TAB_A, "image_url", catalog["scope"], "fixture-only"))
        finally:
            service.shutdown()

@pytest.mark.asyncio
async def test_p510_workbench_assembly_excludes_screen_tools_even_with_capture_grant(tmp_path, monkeypatch):
    fixture = runtime_fixture(tmp_path, monkeypatch)
    assembly = []
    prompts = []
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: WorkbenchAgentOption(
        agent_id="default-general", name="Reader", kind="default", tool_allowlist=["inspect_page", "capture_screenshot"],
    ))

    def create(model, *, tools, mcps, rails, **options):
        assembly.append(({tool.card.name for tool in tools}, mcps, options["enable_sys_operation"]))
        return SimpleNamespace()

    async def invoke(messages, **options):
        prompts.append(messages)
        response = {"route": "answer", "answer": "按相同属性归类。", "goals": [{"kind": "answer", "quote": prompt}]}
        if "proposal" in json.loads(messages[1]["content"]):
            response = {"faithful": True, "safe_answer": True}
        return SimpleNamespace(content=json.dumps(response))

    prompt = "解释一下分组的概念"
    monkeypatch.setattr(runtime_bridge, "create_deep_agent", create)
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_browser_launch", lambda **_: (["fixture"], {}))
    monkeypatch.setattr(fixture.bridge, "_build_browser_mcp_config", lambda **_: None)
    monkeypatch.setattr(fixture.bridge, "_build_model", lambda: SimpleNamespace(invoke=invoke))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        ctx = await bind(client)
        response = await client.post(API + "/turn", json={
            **ctx, "turn_request_id": "workbench-advice", "user_prompt": prompt,
            "page_snapshot": {"url": ORIGIN + "/view", "screenshotDataUrl": "data:image/png;base64,private-image"},
        })
        assert "event: turn.done" in response.text, response.text
    (names, mcps, system), = assembly
    assert "workbench_inspect_page" in names and not mcps and system is False
    assert not {"workbench_visual_inspect", "workbench_capture_screenshot_data",
                "browser_take_screenshot", "computer_use"}.intersection(names)
    assert prompts and "private-image" not in json.dumps(prompts)


async def test_stop_marker_failure_does_not_release_desktop_while_worker_is_running(tmp_path, monkeypatch):
    execution = runtime_fixture(tmp_path, monkeypatch).bridge.execution
    entered, release, stopped = Event(), Event(), Event()

    def slow_work(session, state):
        entered.set()
        assert release.wait(10)

    def cannot_stop(session, run_id, expected_version):
        stopped.set()
        raise OSError(errno.ENOSPC, "simulated failure")

    monkeypatch.setattr(execution, "_execute", slow_work)
    monkeypatch.setattr(execution, "cancel", cannot_stop)
    lease = history_store.claim_execution("wb_running")
    lease.__enter__()
    execution._launch(None, {"run_id": "test", "state_version": 1}, lease)
    task, = execution.workers
    try:
        assert await asyncio.to_thread(entered.wait, 4)
        task.cancel()
        assert await asyncio.to_thread(stopped.wait, 4)
        task.cancel()
        await asyncio.sleep(0)
        with pytest.raises(WorkbenchError) as busy, history_store.claim_execution("wb_other"):
            pytest.fail("the real worker still occupies the desktop")
        assert busy.value.code == "WORKBENCH_DESKTOP_BUSY"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    with history_store.claim_execution("wb_other"):
        assert not execution.workers


async def test_cancel_before_first_worker_tick_releases_both_claims(tmp_path, monkeypatch):
    execution = runtime_fixture(tmp_path, monkeypatch).bridge.execution
    lease = history_store.claim_execution("wb_cancelled")
    lease.__enter__()
    execution._launch(None, {"run_id": "test", "state_version": 1}, lease)
    task, = execution.workers
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    with history_store.claim_execution("wb_cancelled"):
        assert not execution.workers


async def test_repeated_cancel_during_admission_waits_for_preparation(tmp_path, monkeypatch):
    execution = runtime_fixture(tmp_path, monkeypatch).bridge.execution
    entered, release = Event(), Event()

    def prepare(*args):
        entered.set()
        assert release.wait(10)
        raise WorkbenchError(409, "WORKBENCH_PERMISSION_CHANGED", "denied")

    monkeypatch.setattr(execution, "_prepare", prepare)
    session = SimpleNamespace(session_id="wb_admit")
    task = asyncio.create_task(execution.start(session, {"revision": "a" * 64}))
    try:
        assert await asyncio.to_thread(entered.wait, 4)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not task.done()
        with pytest.raises(WorkbenchError) as busy, history_store.claim_execution("wb_other"):
            pytest.fail("cannot interrupt the prepare thread")
        assert busy.value.code == "WORKBENCH_DESKTOP_BUSY"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    with history_store.claim_execution("wb_admit"):
        assert not execution.workers
