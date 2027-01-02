"""Regression tests for the private observation protocol over the public stdio client."""

import asyncio
import json
import os
import shutil
import socket
from pathlib import Path

import pytest

from jiuwenswarm.genesis_workbench.browser_pool import LazyPrimaryBrowserClient, WorkbenchBrowserPool
from jiuwenswarm.genesis_workbench.page_observation import InvalidObservation, PageReader, classify, decode
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

PROFILE = "workbench_page_profile"
LIST = "workbench_list_apis"
VERSION = {"observation_version": 1}


@pytest.mark.skipif(not os.getenv("SWARM_TEST_MODULES") or not os.getenv("SWARM_TEST_BROWSER"),
                    reason="Requires a local @playwright/mcp installation and Chromium")
async def test_observation_real_stdio(tmp_path: Path) -> None:
    from openjiuwen.core.foundation.tool import McpServerConfig
    from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient
    from playwright.async_api import async_playwright

    wrapper = Path(__file__).resolve().parents[3] / "jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs"
    node = shutil.which("node")
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    calls = []
    pages = []

    async def serve(request):
        calls.append(request.method)
        params = await request.json() if request.method == "POST" else request.query
        pages.append(int(params["page"]))
        return web.json_response({"rows": [{"n": int(params.get("page", "1"))}], "total": 2})

    app = web.Application()
    app.router.add_route("*", "/data", serve)
    tab = "tab_" + "b" * 32
    async with TestServer(app) as server, async_playwright() as playwright:
        origin = str(server.make_url("/")).rstrip("/")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        context = await playwright.chromium.launch_persistent_context(
            str(tmp_path), executable_path=os.environ["SWARM_TEST_BROWSER"], headless=True,
            args=[f"--remote-debugging-port={port}"], timeout=15000,
        )
        try:
            page = context.pages[0]
            await page.route(origin + "/**", lambda route: route.fulfill(
                content_type="text/html", body="<html>Fixture</html>",
            ) if route.request.resource_type == "document" else route.fulfill(json={"rows": [{"n": 1}], "total": 1}))
            await page.goto(origin + "/")
            await page.route(origin + "/data*", lambda route: route.continue_())
            session = await context.new_cdp_session(page)
            target = (await session.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
            env = {
                "NODE_PATH": os.environ["SWARM_TEST_MODULES"], "PLAYWRIGHT_MCP_TARGET_ID": target,
                "PLAYWRIGHT_MCP_CDP_ENDPOINT": f"http://127.0.0.1:{port}",
                "PLAYWRIGHT_MCP_SESSION_ID": "workbench:fixture", "WORKBENCH_EXPECTED_APP_ID": "",
                "WORKBENCH_ACTION_POLICY": "guided_auto", "WORKBENCH_ALLOWED_ORIGINS": origin,
            }
            config = McpServerConfig(
                server_name="fixture", server_path=node, client_type="stdio",
                params={"command": node, "args": [str(wrapper)], "env": env},
            )
            primary = LazyPrimaryBrowserClient(config, client_factory=BrowserMoveStdioClient)
            collector = WorkbenchTurnEventCollector(
                tmp_path, "app", "App", "guided_auto", context_tab_id=tab, turn_id="turn", owner_key="a" * 64,
                allowed_origins=[origin], read_targets={"app": [origin]}, read_target_tabs={tab: "app", "c": "app"},
                browser_snapshot_available=True, runtime_permissions=frozenset({"read_api_data", "fetch_paginated"}),
            )
            secondary = await context.new_page()
            await secondary.route(origin + "/**", lambda route: route.fulfill(content_type="text/html", body="Other"))
            await secondary.goto(origin + "/other")
            secondary_session = await context.new_cdp_session(secondary)
            target_c = (await secondary_session.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
            secondary_config = config.model_copy(update={
                "params": {**config.params, "env": {**env, "PLAYWRIGHT_MCP_TARGET_ID": target_c}},
            })
            pool = WorkbenchBrowserPool(primary, collector, lambda *_: secondary_config)
            collector.read_observation = pool.read_tab_unlocked
            reader = PageReader(collector, tab)
            try:
                assert not primary.is_connected
                async with collector.browser_read_lock:
                    first = await reader.baseline()
                assert first is not None
                client = await primary.ensure_connected()
                cards = {card.name: card for card in await client.list_tools(timeout=5)}
                assert "baseline_only" in cards[LIST].input_params["properties"]
                assert "since_start_seq" in cards[PROFILE].input_params["properties"]
                started = asyncio.Event()
                release = asyncio.Event()

                async def delayed(route):
                    started.set()
                    await release.wait()
                    await route.fulfill(json={"rows": [{"n": 0}], "total": 1})

                await page.route(origin + "/late", delayed)
                await page.evaluate("() => { window.late = fetch('/late').then(r => r.json()); }")
                await asyncio.wait_for(started.wait(), timeout=5)
                baseline = json.loads(await client.call_tool(LIST, {**VERSION, "baseline_only": True}, timeout=5))
                release.set()
                await page.evaluate("window.late")
                await page.evaluate("fetch('/api/orders?private=1').then(r => r.json())")
                for _ in range(30):
                    legacy = json.loads(await client.call_tool(LIST, {}, timeout=5))
                    assert "observation" not in legacy and "candidates" not in legacy
                    if len(legacy["apis"]) == 2:
                        break
                    await asyncio.sleep(0.05)
                else:
                    pytest.fail("No response received from Chromium")
                window = {**VERSION, "since_seq": baseline["seq"], "since_start_seq": baseline["startSeq"],
                          "bindingId": baseline["bindingId"]}
                raw = await client.call_tool(PROFILE, window, timeout=5)
                assert isinstance(raw, str), repr(raw)
                profile = json.loads(raw)
                args = {**window, "observation_id": profile["observation"]["observation_id"]}
                result = json.loads(await client.call_tool(LIST, args, timeout=5))
                assert profile["observation"] == result["observation"]
                assert [api["urlPath"] for api in result["candidates"]] == ["/api/orders"]
                failure = await client.call_tool(LIST, args, timeout=5)
                assert not isinstance(failure, str) and failure.success is False
                async with collector.browser_read_lock:
                    proof, display, apis = await reader.pair(first.meta(), lambda: None)
                    assert proof.has_target_business_api is True and proof.complete
                    assert len(proof.current_ids) == 2
                    assert proof.binding == baseline["bindingId"]
                    assert "observation" not in display and "candidates" not in display
                    assert apis[0]["reqId"] == proof.current_ids[0]
                    from jiuwenswarm.genesis_workbench.source_binding import SourceRead

                    rid = next(record.req_id for record in proof.records if record.path == "/api/orders")
                    args = {"req_id": rid}
                    bound = SourceRead(collector, tab)
                    ok, data = await bound.read_unlocked("workbench_capture_api", args)
                    assert ok and json.loads(data)["records"] == [{"n": 1}] and "bindingId" not in data
                    ok, data = await SourceRead(collector, tab).read_unlocked("workbench_inspect_api_schema", args)
                    assert ok and "n" in json.loads(data)["sampleKeys"]
                    other = PageReader(collector, "c")
                    other_base = await other.baseline()
                    assert other_base.binding != first.binding
                    await pool.evict_tab_unlocked("c")
                    with pytest.raises(InvalidObservation):
                        await other.pair(other_base.meta(), lambda: None)
                    again = await PageReader(collector, "c").baseline()
                    assert again.binding not in (other_base.binding, first.binding)
                denied = await pool.call_tool(LIST, {**VERSION, "baseline_only": True})
                assert denied.success is False
                await bound.verify()
                from jiuwenswarm.genesis_workbench.errors import WorkbenchError
                from jiuwenswarm.genesis_workbench.workbench_toolset import build_workbench_host_tools

                tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
                capture = tools["workbench_capture_api_dataset"]
                single = json.loads(await capture.invoke({"req_id": rid, "dataset_name": "Orders"}))
                assert single["ok"] and single["total_records"] == 1, single
                async with collector.browser_read_lock:
                    before_change = await reader.baseline()
                await page.evaluate("fetch('/api/orders?private=2').then(r => r.json())")
                with pytest.raises(WorkbenchError):
                    await bound.verify()

                from jiuwenswarm.genesis_workbench.source_binding import project_sequences
                from jiuwenswarm.genesis_workbench.task_execution import collect_browser_source, validate_sources
                from jiuwenswarm.genesis_workbench.task_planning import BrowserRead, TaskIntent, api_catalog

                async def observe(method):
                    # Fetch completion in the renderer does not imply the CDP response body has been indexed.
                    # Wait for the changed order, the GET and (when applicable) both POST bodies.
                    expected = before_change.seq + (2 if method == "GET" else 4)
                    async with asyncio.timeout(5):
                        while True:
                            async with collector.browser_read_lock:
                                after = await reader.baseline()
                            if after.seq >= expected:
                                break
                            await asyncio.sleep(0.02)
                    assert after.seq == expected
                    async with collector.browser_read_lock:
                        current, _, listing = await PageReader(collector, tab).pair({}, lambda: None)
                    assert any(r.path == "/data" and r.method == method and (method == "GET" or r.chain)
                               for r in current.records)
                    return project_sequences(collector, tab, api_catalog(tab, listing, []), full=True)

                await page.evaluate("fetch('/data?page=1').then(r => r.json())")
                catalog = await observe("GET")
                request_id = next(i["reqId"] for i in catalog if i["urlPath"] == "/data")
                for limit in (50, 51):
                    result = json.loads(await capture.invoke({
                        "req_id": request_id, "dataset_name": "Pages", "fetch_all_pages": True,
                        "max_pages": limit, "scope_filters": {}, "record_key": "n", "page_param": "page",
                    }))
                    assert result["ok"] and result["total_records"] == 2, result
                    if limit == 50:
                        ordinary_scope = result["coverage"]["scope_digest"]
                assert calls == ["GET"] * 9

                # A historical ordinary interruption must restart at the origin, with no saved cursor.
                from jiuwenswarm.genesis_workbench.datasets import save_dataset

                partial, _, _ = save_dataset(
                    tmp_path, '[{"n":1}]', name="old", source_app_id="app", source_tab_id=tab,
                    source_url=origin + "/data", pages_fetched=1, source_kind="api_capture",
                    coverage={"channel": "api_capture", "status": "partial", "reason": "COLLECTION_INTERRUPTED",
                              "scope_digest": ordinary_scope},
                )
                collector.user_turn_prompt = "重采 " + partial["dataset_id"]
                retry = BrowserRead(
                    kind="api", tab_id=tab, req_id=request_id, all_pages=True, scope_filters={},
                    record_key="n", page_param="page", retry_dataset_id=partial["dataset_id"],
                )
                recovered = await collect_browser_source(retry, collector, catalog)
                assert recovered["coverage"]["previous_rows"] == recovered["coverage"]["consistency"] == "matched"
                assert not collector.collections.blocked
                assert calls == ["GET"] * 13
                assert pages[-4:] == [1, 2, 1, 2]
                mismatch, _, _ = save_dataset(
                    tmp_path, '[{"n":1}]', name="changed filters", source_app_id="app", source_tab_id=tab,
                    source_url=origin + "/data", pages_fetched=1, source_kind="api_capture",
                    coverage={**partial["coverage"], "scope_digest": "a" * 64},
                )
                collector.user_turn_prompt = "重采 " + mismatch["dataset_id"]
                rejected = json.loads(await capture.invoke({
                    "req_id": request_id, "dataset_name": "changed filters", "fetch_all_pages": True,
                    "scope_filters": {}, "record_key": "n", "page_param": "page",
                    "retry_dataset_id": mismatch["dataset_id"],
                }))
                assert not rejected["ok"] and rejected["code"] == "COLLECTION_SCOPE_MISMATCH"
                assert calls == ["GET"] * 13
                await page.evaluate("""async () => {
                    for (const page of [1, 2]) await (await fetch('/data', {
                        method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({page})
                    })).json()
                }""")
                catalog = await observe("POST")
                chain = next(i for i in catalog if i.get("observed_page_ids"))
                source = BrowserRead(kind="api", tab_id=tab, req_id=chain["reqId"], all_pages=False,
                                     scope_filters={}, observed_page_ids=chain["observed_page_ids"])
                plan = TaskIntent.model_construct(route="data", goals=[], sources=[source], full_scope=True)
                validate_sources(plan, collector, [], catalog)
                result = await collect_browser_source(source, collector, catalog)
                assert result["total_records"] == 2
                assert calls == ["GET"] * 13 + ["POST", "POST"]
            finally:
                await pool.close_all_secondary()
                await primary.disconnect(timeout=5)
        finally:
            await context.close()


@pytest.mark.parametrize("raw", [
    '{}', '{"ok":true,"observation_version":true}', '{"ok":true,"observation_version":2}',
    '{"ok":false,"ok":true,"observation_version":1}', '{"ok":true,"observation_version":1,"a":1e999}',
    '{"ok":true,"observation_version":1,"a":NaN}', '{"ok":true,"observation_version":1}\n{}',
    'prefix {"ok":true,"observation_version":1}', '{"ok":true,"observation_version":1,"error":null}',
])
def test_reject_non_protocol_payload(raw: str) -> None:
    with pytest.raises(InvalidObservation):
        decode(raw)


def header() -> dict:
    return {
        "version": 1, "bindingId": "b" * 32, "routeKey": "c" * 32, "observation_id": "d" * 32,
        "documentGeneration": 0, "queryGeneration": 42, "revision": 61, "since_seq": 0,
        "since_start_seq": 0, "pending": False, "incomplete": False, "truncated": False,
    }


def candidate(seq: int = 1) -> dict:
    return {
        "reqId": f"cdp-api-{seq}", "method": "GET", "urlPath": "/orders", "itemsPath": "rows",
        "status": 200, "seq": seq, "startSeq": seq, "queryGeneration": 1, "documentGeneration": 0,
        "currentQuery": True, "initiationVerified": True, "rootRequest": True, "paginatable": True,
        "verifiedEmpty": False, "itemCount": 2, "totalCount": 5, "truncated": False, "totalConflict": False,
    }


def test_raw_classification_is_independent_of_display_and_not_a_replay_proof() -> None:
    meta = [dict(candidate(i), urlPath="/getRouters") for i in range(1, 30)]
    assert classify((), header(), meta).has_target_business_api is False
    empty = dict(candidate(30), verifiedEmpty=True, itemCount=0, totalCount=0)
    for gap in ("incomplete", "pending", "truncated"):
        head = {**header(), gap: True}
        assert classify((), head, meta).has_target_business_api is None
        assert classify((), head, [*meta, empty]).has_target_business_api is True
    assert classify((), header(), [dict(empty, totalConflict=True)]).has_target_business_api is None
    assert classify((), header(), [dict(empty, currentQuery=False)]).has_target_business_api is False
    assert classify((), header(), [dict(empty, verifiedEmpty=False)]).has_target_business_api is None
    for broken in ([empty, empty], [*meta, empty, candidate(31)], [dict(empty, source="page_tap")],
                   [dict(empty, seq=True)], [dict(empty, queryGeneration=2**53)], [dict(empty, startSeq=None)],
                   [dict(empty, documentGeneration=2)], [dict(empty, rootRequest=False)], [dict(empty, urlPath="/a?b")]):
        with pytest.raises(InvalidObservation):
            classify((), header(), broken)


@pytest.mark.parametrize("case", ["error", "revision", "login", "cancel", "turn", "tab", "scope", "unknown", "missing"])
async def test_no_half_observation_or_fallback(tmp_path: Path, case: str) -> None:
    c = WorkbenchTurnEventCollector(
        tmp_path, "app", "App", "guided_auto", context_tab_id="b", owner_key="a" * 64, turn_id="turn",
        read_targets={"app": ["https://example.test"]}, read_target_tabs={"b": "app"},
    )
    calls = []

    async def read(tab: str, name: str, args: dict) -> tuple[bool, str]:
        assert c.browser_read_lock.locked() and tab == "b" and args["observation_version"] == 1
        calls.append(name)
        data = {**VERSION, "ok": True, "observation": header(), "apis": [], "candidates": []}
        if name == PROFILE:
            if case == "cancel":
                raise asyncio.CancelledError
            if case == "turn":
                c.turn_id = "other"
            if case == "scope":
                c.read_targets.clear()
            if case == "tab":
                c.context_tab_id = "c"
            if case == "unknown":
                data["observation_version"] = 2
            data.update(url="https://example.test/page", tables=[], page_state="login_suspected" if case == "login" else "ready")
        else:
            assert args["observation_id"] == "d" * 32
            if case == "revision":
                data["observation"]["revision"] += 1
        return case != "error", json.dumps(data)

    c.read_observation = read
    async with c.browser_read_lock:
        with pytest.raises(asyncio.CancelledError if case == "cancel" else InvalidObservation):
            meta = {"nav_start_seq": 1, "nav_binding_id": "b" * 32} if case == "missing" else {}
            await PageReader(c, "b").pair(meta, lambda: None)
    assert calls == ([] if case == "missing" else [PROFILE, LIST] if case == "revision" else [PROFILE])
    assert not c.browser_read_lock.locked()


async def test_legacy_transport_and_wrong_versions_do_not_downgrade_after_dispatch(tmp_path: Path) -> None:
    from types import SimpleNamespace

    class Client:
        def __init__(self, partial: bool) -> None:
            self.partial = partial
            self.calls = []

        async def list_tools(self, *, timeout):
            self.calls.append("cards")
            props = {"observation_version": {"type": "integer", "enum": [2]}} if self.partial else {}
            return [SimpleNamespace(name=PROFILE, input_params={"properties": props})]

        async def call_tool(self, *_args, **_kwargs):
            pytest.fail("No unsupported observation should reach stdio")

    c = WorkbenchTurnEventCollector(tmp_path, "app", "App", "guided_auto", context_tab_id="b",
                                    allowed_origins=["https://example.test"], turn_id="turn")
    legacy = Client(False)
    pool = WorkbenchBrowserPool(legacy, c, lambda *_: None)
    c.read_observation = pool.read_tab_unlocked
    async with c.browser_read_lock:
        for _ in range(2):
            assert await PageReader(c, "b").baseline() is None
        assert legacy.calls == ["cards"]
        pool.primary = Client(True)
        with pytest.raises(InvalidObservation):
            await PageReader(c, "b").baseline()
        assert pool.primary.calls == ["cards"]


async def test_target_only_schema_expansion_uses_the_exact_tab_for_repeated_ids(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_workbench.runtime_bridge import _try_expand_truncated_api_schema

    calls = []

    async def lookup(tab, name, args):
        calls.append(tab)
        return True, json.dumps({"sampleKeys": ["id", f"field_{tab}"]})

    c = WorkbenchTurnEventCollector(tmp_path, "app", "App", "guided_auto", context_tab_id="b",
                                    read_secondary_browser=lookup,
                                    read_registered_browser=lambda name, args: lookup("b", name, args))
    seen = set()
    for tab in ("c", "b"):
        ctx = {"tab": tab, "apis": [{"reqId": "cdp-api-1", "tab_id": tab, "sampleKeys": ["id"],
                                      "schemaTruncated": True}]}
        await _try_expand_truncated_api_schema(c, ctx, expanded_req_ids=seen)
    assert calls == ["c", "b"]


@pytest.mark.parametrize("trial", [True, False])
@pytest.mark.parametrize("reference_count", [0, 20, 257])
async def test_reference_projection_cannot_change_target_readiness_or_expand_its_scope(
    tmp_path: Path, trial: bool, reference_count: int,
) -> None:
    from jiuwenswarm.genesis_workbench.live_source_hydration import discover_unlocked, target_ready
    from jiuwenswarm.genesis_workbench.task_planning import api_catalog

    calls = []
    target = dict(candidate(), source="cdp", sampleKeys=["id"])
    c = WorkbenchTurnEventCollector(
        tmp_path, "app", "App", "guided_auto", context_tab_id="a", turn_id="turn",
        read_targets={"app": ["https://example.test"]}, read_target_tabs={"b": "app", "c": "app"},
    )

    async def read(tab: str, name: str, args: dict) -> tuple[bool, str]:
        calls.append((tab, name))
        reply = {**VERSION, "ok": True, "observation": header(), "apis": [target]}
        if name == PROFILE:
            reply.update(tables=[], page_state="ready", url="https://example.test/list")
        else:
            reply.update(candidates=[candidate()])
        return True, json.dumps(reply)

    c.read_observation = read
    references = [{"tab_id": "c", "snapshot": {"title": "Customers"}, "apis": [
        dict(candidate(seq + 1), sampleKeys=["customer"], tableAlignment={"matchedColumns": 99})
        for seq in range(reference_count)
    ]}]
    async with c.browser_read_lock:
        proof, _, raw = await discover_unlocked(PageReader(c, "b"), {}, ["https://example.test"], lambda: None)
    catalog = api_catalog("b", raw, references, trial=trial)
    assert target_ready(proof, raw) is True
    assert calls == [("b", PROFILE), ("b", LIST)]
    assert "customer" not in json.dumps(api_catalog("b", raw, []))
    assert bool(catalog) is not (trial and reference_count > 256)
    assert not {"observation", "candidates", "routeKey", "bindingId"}.intersection(
        key for entry in catalog for key in entry
    )


async def test_joint_probe_keeps_navigation_binding_before_projecting_metadata(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from jiuwenswarm.genesis_workbench.multi_source import probe_single_tab
    from jiuwenswarm.genesis_workbench.page_observation import Baseline

    c = WorkbenchTurnEventCollector(
        tmp_path, "app", "App", "guided_auto", context_tab_id="a", turn_id="turn",
        read_targets={"app": ["https://example.test"]}, read_target_tabs={"b": "app"},
    )
    baseline = Baseline("b" * 32, 6, 7)
    calls = []

    async def read(tab: str, name: str, args: dict) -> tuple[bool, str]:
        assert tab == "b" and c.browser_read_lock.locked()
        assert args["bindingId"] == baseline.binding and args["since_seq"] == 6 and args["since_start_seq"] == 7
        calls.append(name)
        head = dict(header(), since_seq=6, since_start_seq=7)
        reply = {**VERSION, "ok": True, "observation": head, "apis": []}
        if name == PROFILE:
            reply.update(tables=[], page_state="ready", url="https://example.test/list")
        else:
            reply.update(candidates=[candidate(8)])
        return True, json.dumps(reply)

    c.read_observation = read
    ctx = SimpleNamespace(collector=c, context_tab_id="a", guard_page=None,
                          merge_profile_api_alignments=lambda raw, _: raw)
    reader = PageReader(c, "b")
    _, _, catalog = await probe_single_tab(ctx, "b", 6, reader=reader, nav_meta=baseline.meta())
    assert not catalog and reader.last.has_target_business_api is True
    assert calls == [PROFILE, LIST]
