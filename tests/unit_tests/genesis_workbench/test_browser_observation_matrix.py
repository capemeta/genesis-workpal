"""Opt-in paired Chromium / stdio comparison using an immutable pre-A3 wrapper."""

import asyncio
from contextlib import AsyncExitStack
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from time import perf_counter
from types import SimpleNamespace

import pytest

from jiuwenswarm.genesis_workbench.browser_pool import LazyPrimaryBrowserClient, WorkbenchBrowserPool
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.live_source_hydration import discover_unlocked
from jiuwenswarm.genesis_workbench.page_observation import CAPTURE, LIST, PROFILE, PageReader
from jiuwenswarm.genesis_workbench.recipe_freshness import select_live_api_for_recipe
from jiuwenswarm.genesis_workbench.source_binding import SourceRead
from jiuwenswarm.genesis_workbench.task_planning import api_catalog
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

_ROOT = Path(__file__).resolve().parents[3]
_BASE = "006b88e8958a5f1a4a1793a3cbde9d22a065f447"
_ELECTRON = "jiuwenswarm/channels/desktop/electron"
_WRAPPER = "target_mcp_wrapper.cjs"
_TAB = "tab_" + "a" * 32


def _base_wrapper(directory: Path) -> Path:
    # Materialize only the old wrapper and its local imports, never change the working tree.
    for name in (_WRAPPER, "workbench_targets.cjs", "workbench_nav/index.cjs", "workbench_nav/act.cjs",
                 "workbench_nav/safety.cjs", "workbench_nav/scan.cjs", "workbench_nav/scan_dom.cjs",
                 "workbench_nav/shot.cjs", "workbench_nav/verify.cjs"):
        target = directory / name
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(subprocess.check_output(["git", "show", f"{_BASE}:{_ELECTRON}/{name}"], cwd=_ROOT))
    return directory / _WRAPPER


def _summary(values: list[float]) -> dict:
    values = sorted(values)
    return {f"p{p}": round(values[(len(values) * p - 1) // 100], 3) for p in (50, 95)}


@pytest.mark.parametrize(("script", "copy_pattern", "required_pattern"), [
    ("scripts/build-electron-exe.ps1", r'Copy-Item -Path \(Join-Path \$DesktopDir "([\w.-]+\.cjs)"\)',
     r'\(Join-Path \$AppDir "([\w.-]+\.cjs)"\)'),
    ("scripts/build-electron-exe.sh", r'cp "\$DESKTOP_DIR/([\w.-]+\.cjs)" "\$APP_DIR/"',
     r'\b([\w.-]+\.cjs)\b'),
    ("packaging/linux/common/build-payload.sh", r'^    ([\w.-]+\.cjs)\s*$',
     r'"resources/app/([\w.-]+\.cjs)"'),
])
def test_desktop_payload_can_load_wrapper(tmp_path, script, copy_pattern, required_pattern):
    node = shutil.which("node")
    if not node:
        pytest.skip("Requires Node")
    manifest = (_ROOT / script).read_text(encoding="utf-8")
    copied = set(re.findall(copy_pattern, manifest, re.MULTILINE))
    if script.endswith(".ps1"):
        manifest = manifest.split("$RequiredFiles = @(", 1)[1].split("\n)", 1)[0]
    else:
        section = "REQUIRED_FILES=(" if script.endswith("exe.sh") else "REQUIRED_PAYLOAD_PATHS=("
        manifest = manifest.split(section, 1)[1].split(")", 1)[0]
    required = set(re.findall(required_pattern, manifest))
    # Load from a detached payload, where a missing local import cannot resolve against the checkout.
    for file in copied:
        if file == _WRAPPER or file.startswith("workbench_"):
            shutil.copyfile(_ROOT / _ELECTRON / file, tmp_path / file)
    shutil.copytree(_ROOT / _ELECTRON / "workbench_nav", tmp_path / "workbench_nav")
    loaded = subprocess.check_output([
        node, "-e",
        "const w = require('./target_mcp_wrapper.cjs');"
        "if (!w.createNetworkRingCollector || !w.executeBoundSource) process.exit(1);"
        "console.log(JSON.stringify(Object.keys(require.cache).map(p => require('path').relative(process.cwd(), p))))",
    ], cwd=tmp_path, text=True, timeout=10)
    imports = {name for name in json.loads(loaded) if len(Path(name).parts) == 1}
    assert imports and imports <= copied and imports <= required


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("WORKPAL_TEST_A3_BASE") != "1", reason="Requires local Chromium, Node and pre-A3 Git history")
async def test_legacy_current_and_busy_page(tmp_path):
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from openjiuwen.core.foundation.tool import McpServerConfig
    from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient
    from playwright.async_api import async_playwright

    hits = []

    async def serve(request):
        if request.path == "/":
            return web.Response(text="<html><link rel='icon' href='data:,'><body>Orders</body></html>",
                                content_type="text/html")
        hits.append(request.path)
        return web.json_response({"rows": [{"id": 1}], "total": 1})

    app = web.Application()
    app.router.add_get("/{tail:.*}", serve)
    async with AsyncExitStack() as stack:
        server = await stack.enter_async_context(TestServer(app))
        origin = str(server.make_url("/")).rstrip("/")
        playwright = await stack.enter_async_context(async_playwright())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        browser = await playwright.chromium.launch_persistent_context(
            str(tmp_path / "profile"), executable_path=os.environ["SWARM_TEST_BROWSER"],
            args=[f"--remote-debugging-port={port}"], headless=True, timeout=15000,
        )
        stack.push_async_callback(browser.close)
        page = browser.pages[0]
        await page.goto(origin)
        session = await browser.new_cdp_session(page)
        target = (await session.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
        env = {
            "NODE_PATH": os.environ["SWARM_TEST_MODULES"], "PLAYWRIGHT_MCP_TARGET_ID": target,
            "PLAYWRIGHT_MCP_CDP_ENDPOINT": f"http://127.0.0.1:{port}", "WORKBENCH_ACTION_POLICY": "guided_auto",
            "PLAYWRIGHT_MCP_SESSION_ID": "workbench:matrix", "WORKBENCH_EXPECTED_APP_ID": "",
            "WORKBENCH_ALLOWED_ORIGINS": origin,
        }

        async def connect(wrapper: Path):
            node = shutil.which("node")
            config = McpServerConfig(server_name="matrix", server_path=node, client_type="stdio",
                                     params={"command": node, "args": [str(wrapper)], "env": env})
            lazy = LazyPrimaryBrowserClient(config, client_factory=BrowserMoveStdioClient)
            stack.push_async_callback(lazy.disconnect, timeout=5)
            c = WorkbenchTurnEventCollector(
                tmp_path, "orders", "Orders", "guided_auto", context_tab_id=_TAB, turn_id="one",
                allowed_origins=[origin], read_targets={"orders": [origin]}, read_target_tabs={_TAB: "orders"},
                runtime_permissions=frozenset({"read_api_data", "fetch_paginated"}),
            )
            pool = WorkbenchBrowserPool(lazy, c, lambda *_: None)
            calls = []

            async def read(tab, name, args):
                ok, raw = await pool.read_tab_unlocked(tab, name, args)
                if ok:
                    calls.append((name, len(raw.encode())))
                return ok, raw

            c.read_observation = read
            c.read_registered_browser = lambda name, args: read(_TAB, name, args)
            async with c.browser_read_lock:
                baseline = await PageReader(c, _TAB).baseline()
            return c, calls, baseline, await lazy.ensure_connected()

        old, old_calls, legacy, old_client = await connect(_base_wrapper(tmp_path / "old"))
        current, new_calls, base, client = await connect(_ROOT / _ELECTRON / _WRAPPER)
        assert legacy is None and base

        async def wait_for_indexed(count):
            async with asyncio.timeout(6):
                while True:
                    async with current.browser_read_lock:
                        after = await PageReader(current, _TAB).baseline()
                    if after.seq >= base.seq + count:
                        assert after.binding == base.binding and after.seq == base.seq + count
                        return
                    await asyncio.sleep(0.02)

        # Populate a full but lossless ring for the timing comparison. The overload case is tested separately.
        for start in range(0, 30, 5):
            await page.evaluate("""async start => {
                for (let i = start; i < start + 5; i++) await (await fetch('/orders/' + i)).json();
            }""", start)
            await wait_for_indexed(start + 5)
        async with asyncio.timeout(6):
            while True:
                prior = json.loads(await old_client.call_tool(LIST, {}, timeout=5))
                if any(item["urlPath"] == "/orders/29" for item in prior["apis"]):
                    break
                await asyncio.sleep(0.02)
        assert len(hits) == 30
        for name in (PROFILE, LIST):
            display = json.loads(await client.call_tool(name, {}, timeout=10))
            assert not {"observation", "candidates", "bindingId", "routeKey"}.intersection(display)
        async with old.browser_read_lock:
            with pytest.raises(WorkbenchError):
                await SourceRead(old, _TAB).read_unlocked(CAPTURE, {"req_id": "cdp-api-1", "fetch_all_pages": True})
        assert not any(name == CAPTURE for name, _ in old_calls)

        async def scan(c, calls, path=""):
            reader = PageReader(c, _TAB, preferred_get_path=path)
            start = perf_counter()
            async with c.browser_read_lock:
                acquired = perf_counter()
                before = len(calls)
                proof, profile, apis = await discover_unlocked(reader, {}, [origin], reader.check)
                elapsed = (perf_counter() - acquired) * 1000
            assert [name for name, _ in calls[before:]] == [PROFILE, LIST]
            assert profile["page_state"] == "ready" and len(apis) <= 20
            if proof:
                assert len(proof.records) == 30
            return proof, apis, (acquired - start) * 1000, elapsed, sum(size for _, size in calls[before:])

        for path in ("/orders/0", "/orders/9"):
            proof, apis, *_ = await scan(current, new_calls, path)
            assert proof.complete and apis[0]["urlPath"] == path and len(apis) == 20
            recipe = SimpleNamespace(
                full_scope=True, target_url_path="/", api_url_path=path, items_path="rows",
                required_columns=lambda: ["id"], ai_callable=True,
            )
            for choices in (apis, api_catalog(_TAB, apis, [])):
                selection = select_live_api_for_recipe(
                    recipe, choices, _TAB, current_page_url=origin + "/", catalog_truncated=True,
                    exec_mode="guided_auto", runtime_permissions=current.runtime_permissions, require_ai_callable=True,
                )
                assert selection.ok and selection.matched_api["reqId"] == apis[0]["reqId"]
                assert not {"observation", "candidates", "bindingId", "routeKey"}.intersection(selection.matched_api)
        samples = {"old": [], "current": []}
        for i in range(21):
            endpoints = [(old, old_calls, "old"), (current, new_calls, "current")]
            for c, calls, label in endpoints if i % 2 else reversed(endpoints):
                proof, apis, *stats = await scan(c, calls)
                assert (proof is None) == (c is old)
                if i:
                    samples[label].append(stats)
        assert len(hits) == 30
        print("warm_ms_and_bytes", {name: [_summary(list(column)) for column in zip(*values)]
                                    for name, values in samples.items()})
        proof, apis, *_ = await scan(current, new_calls)
        args = {"req_id": next(api["reqId"] for api in apis if api["urlPath"] == "/orders/29")}
        async with current.browser_read_lock:
            source = SourceRead(current, _TAB)
            await source.read_unlocked(CAPTURE, args)
        # A real request after the profile invalidates its paired list, but cannot change a different selected endpoint.
        for i in range(8):
            raw = await client.call_tool(PROFILE, {"observation_version": 1}, timeout=5)
            assert isinstance(raw, str), (i, type(raw))
            profile = json.loads(raw)
            await page.evaluate("fetch('/background').then(r => r.json())")
            result = await client.call_tool(LIST, {
                "observation_version": 1, "observation_id": profile["observation"]["observation_id"],
            }, timeout=5)
            assert result.success is False
            await source.verify()
            await wait_for_indexed(31 + i)
        assert hits.count("/background") == 8 and len(hits) == 38
        # The exact-GET consumer used by manual flows must consider all starts, even if only one is current.
        expected = origin + "/"
        exact = {"expected_url": expected, "keyword": "/orders/29"}
        matches = json.loads(await client.call_tool(LIST, exact, timeout=5))["apis"]
        assert len(matches) == 1 and matches[0]["reqId"] == args["req_id"]
        await page.evaluate("fetch('/orders/29').then(r => r.json())")
        await wait_for_indexed(39)
        assert json.loads(await client.call_tool(LIST, exact, timeout=5))["apis"] == []
        with pytest.raises(WorkbenchError):
            await source.verify()
        async with current.browser_read_lock:
            next_proof, _, listing = await PageReader(current, _TAB).pair({}, lambda: None)
            replacement = next(api["reqId"] for api in listing if api["urlPath"] == "/orders/29")
            assert next_proof.binding == base.binding and replacement != args["req_id"]
            source = SourceRead(current, _TAB)
            await source.read_unlocked(CAPTURE, {"req_id": replacement})
        await page.reload()
        with pytest.raises(WorkbenchError):
            await source.verify()
