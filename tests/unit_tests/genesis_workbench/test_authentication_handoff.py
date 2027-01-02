"""Authentication handoff via the real Workbench HTTP and Electron MCP paths."""

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
from types import SimpleNamespace

import httpx
import pytest

from jiuwenswarm.genesis_workbench import runtime_bridge as bridge
from jiuwenswarm.genesis_workbench.authentication_handoff import verify_handoff
from test_workbench_execution_acceptance import API, bind, runtime_fixture


@pytest.mark.parametrize("failure", ["limit", "timeout", "identity_unverified"])
async def test_handoff_budget_and_failure(failure):
    prompts = []

    async def probe(action):
        if action == "verify" and failure == "identity_unverified":
            return {"state": failure}
        return {"state": "verification", "availability": "visible"}

    async def wait(prompt):
        prompts.append(prompt)
        return "" if failure == "timeout" else str(len(prompts))

    result = await verify_handoff(
        "tab", probe=probe, wait=wait, authorize=lambda: asyncio.sleep(0),
        emit=lambda *_: None, attempts={}, timeout=10,
    )
    assert result == failure
    assert len(prompts) == (3 if failure == "limit" else 1)
    assert len({p.deadline for p in prompts}) == 1


async def test_handoff_revoked_while_reading():
    checked = []
    statuses = []

    async def probe(action):
        if action == "verify":
            return {"state": "ready", "availability": "visible"}
        return {"state": "verification", "availability": "visible"}

    async def authorize():
        checked.append(True)
        if len(checked) == 3:
            raise PermissionError

    with pytest.raises(PermissionError):
        await verify_handoff(
            "tab", probe=probe, wait=lambda _: asyncio.sleep(0, "one"), authorize=authorize,
            emit=lambda event, _: statuses.append(event), attempts={}, timeout=2,
        )
    assert statuses == ["handoff.checking"]


async def test_handoff_cancel_during_verification():
    started = asyncio.Event()
    events = []

    async def probe(action):
        if action == "verify":
            started.set()
            await asyncio.Event().wait()
        return {"state": "verification", "availability": "visible"}

    task = asyncio.create_task(verify_handoff(
        "tab", probe=probe, wait=lambda _: asyncio.sleep(0, "one"), authorize=lambda: asyncio.sleep(0),
        emit=lambda event, _: events.append(event), attempts={}, timeout=3,
    ))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["handoff.checking"]


@pytest.mark.parametrize("reason", ["unavailable", "stale", "timeout"])
async def test_handoff_never_publishes_a_late_success(reason):
    prompts = []
    statuses = []

    async def probe(action):
        if action == "begin":
            return {"state": "sign_in", "availability": "visible" if reason != "unavailable" else "unavailable"}
        if action == "verify":
            return {"state": "ready", "availability": "visible"}
        if reason == "timeout":
            await asyncio.Event().wait()
        return {"state": "unavailable"}

    async def wait(prompt):
        prompts.append(prompt)
        return "id"

    async def check():
        return await verify_handoff(
            "tab", probe=probe, wait=wait, authorize=lambda: asyncio.sleep(0),
            emit=lambda name, _: statuses.append(name), attempts={}, timeout=.2,
        )

    if reason == "timeout":
        with pytest.raises(TimeoutError):
            await check()
    else:
        assert await check() == "unavailable"
    assert len(prompts) == int(reason != "unavailable")
    assert "handoff.verified" not in statuses


@pytest.mark.skipif(not os.getenv("SWARM_TEST_MODULES"), reason="Requires Playwright MCP and Electron")
@pytest.mark.parametrize("case", ["resume", "end", "changed", "revoked", "permission"])
async def test_electron_login_resume(tmp_path, monkeypatch, case):
    root = Path(__file__).resolve().parents[3]
    desktop = root / "jiuwenswarm/channels/desktop/electron"
    installed = desktop / "node_modules/electron"
    if not (installed / "path.txt").exists():
        pytest.skip("Requires local Electron")
    exe = installed / "dist" / (installed / "path.txt").read_text().strip()
    if not exe.exists():
        pytest.skip("Requires local Electron")
    monkeypatch.delenv("ELECTRON_RUN_AS_NODE", raising=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    info = tmp_path / "host.json"
    host = subprocess.Popen(
        [str(exe), str(root / "tests/electron/workbench_handoff.integration.cjs")],
        env={**os.environ, "WORKPAL_HANDOFF_PORT": port, "WORKPAL_HANDOFF_FILE": str(info)},
        stdin=subprocess.PIPE,
    )
    try:
        for _ in range(200):
            if info.exists():
                break
            assert host.poll() is None
            await asyncio.sleep(.05)
        target = json.loads(info.read_text())
        origin, tab = target["origin"], target["tabId"]
        for key, value in {
            "JIUWENSWARM_ELECTRON": "1",
            "PLAYWRIGHT_MCP_CDP_TIMEOUT": "10000",
            "PLAYWRIGHT_MCP_DIAGNOSTIC_LOG": str(tmp_path / "mcp.log"),
            "PLAYWRIGHT_MCP_CDP_ENDPOINT": "http://127.0.0.1:" + port,
            "PLAYWRIGHT_MCP_TARGET_RESOLVER": target["resolver"],
            "PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN": "fixture",
            "PLAYWRIGHT_MCP_COMMAND": "node",
            "PLAYWRIGHT_MCP_ARGS": json.dumps([str(desktop / "target_mcp_wrapper.cjs")]),
            "PLAYWRIGHT_MCP_ENV_JSON": "{}",
            "PATH": str(Path(os.environ["SWARM_TEST_MODULES"]) / ".bin") + os.pathsep + os.environ["PATH"],
        }.items():
            monkeypatch.setenv(key, value)
        f = runtime_fixture(tmp_path, monkeypatch, origin=origin)
        async def invoke(messages, **options):
            data = json.loads(messages[1]["content"])
            proposal = {"route": "action", "goals": [{"quote": "查看订单页面", "kind": "action"}]}
            return SimpleNamespace(content=json.dumps(
                {"faithful": True, "safe_answer": True} if "proposal" in data else proposal,
            ))

        monkeypatch.setattr(f.bridge, "_build_model", lambda: SimpleNamespace(invoke=invoke))
        done = []
        prompts = []
        encode_frame = bridge._sse_frame

        def record_frame(event, data):
            frame = encode_frame(event, data)
            if event == "approval.required":
                prompts.append(json.loads(frame.splitlines()[1].removeprefix("data: ")))
            return frame

        monkeypatch.setattr(bridge, "_sse_frame", record_frame)
        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://localhost") as client,
            httpx.AsyncClient(base_url=target["resolver"], trust_env=False) as site,
        ):
            def agent(*args, tools, **kwargs):
                registered = {tool.card.name: tool for tool in tools}

                async def stream(_inputs):
                    snapshot = registered["browser_snapshot"]
                    await snapshot.invoke({})
                    await site.post("/login")
                    done.append(await snapshot.invoke({}))
                    router = f.bridge._sessions[ctx["wb_session_id"]].browser_router
                    done.append(await router.call_tool("browser_click", {"ref": "e2", "element": "Old target"}))
                    done.append(await snapshot.invoke({}))
                    yield {"type": "answer", "payload": {"content": "完成"}}

                return SimpleNamespace(stream=stream)

            monkeypatch.setattr(bridge, "create_deep_agent", agent)
            ctx = await bind(client, tab=tab)
            task = asyncio.create_task(client.post(API + "/turn", json={
                **ctx, "turn_request_id": "login-001", "user_prompt": "查看订单页面",
            }))
            try:
                for index in range(2 if case == "resume" else 1):
                    for _ in range(400):
                        if task.done():
                            pytest.fail(str(done)[:350] + (await task).text[-310:])
                        pending = next(iter(f.bridge._approvals.values()), None)
                        if pending and not pending.event.is_set():
                            break
                        await asyncio.sleep(.05)
                    assert pending and pending.kind == "auth_handoff"
                    payload = dict(wb_session_id=ctx["wb_session_id"], turn_id=pending.turn_id,
                                   approval_id=pending.approval_id, decision="verify")
                    for _ in range(100):
                        if len(prompts) > index:
                            break
                        await asyncio.sleep(.02)
                    ui = await site.post('/card', json=prompts[index], timeout=10)
                    assert ui.status_code == 200, ui.text
                    assert ui.json() == {"request": payload, "checking": True, "cards": 1}
                    route = API + "/approval"
                    assert (await client.post(route, json={**payload, "decision": "approve_once"})).status_code == 404
                    assert (await client.post(route, json={**payload, "extra": 1})).status_code == 400
                    if not index:
                        assert (await site.post("/enter-login-code")).text == "0"
                        assert "fixture-private-46" not in json.dumps(prompts)
                    if case == "end":
                        stop = {key: payload[key] for key in ("wb_session_id", "turn_id")}
                        response = await client.post(API + "/cancel", json=stop)
                        assert response.json()["cancelled"]
                        assert (await client.post(route, json=payload)).status_code == 404
                        break
                    if case == "permission":
                        from jiuwenswarm.genesis_workbench.errors import WorkbenchError

                        def deny(*args, **kwargs):
                            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "revoked")

                        monkeypatch.setattr(f.bridge.execution, "authorize", deny)
                        assert (await client.post(route, json=payload)).status_code == 404
                        assert (await client.post(API + "/cancel", json={
                            k: payload[k] for k in ("wb_session_id", "turn_id")
                        })).json()["cancelled"]
                        break
                    if case == "revoked":
                        monkeypatch.setattr(bridge, "_active_owner_key", lambda: "other")
                        assert (await client.post(route, json=payload)).status_code == 404
                        monkeypatch.setattr(bridge, "_active_owner_key", lambda: f.owner)
                        assert (await client.post(API + "/cancel", json={
                            k: payload[k] for k in ("wb_session_id", "turn_id")
                        })).json()["cancelled"]
                        break
                    if index or case == "changed":
                        await site.post("/complete")
                    if case == "changed":
                        await site.post("/change-org")
                    responses = await asyncio.gather(*(client.post(route, json=ui.json()["request"]) for _ in range(2)))
                    assert sorted(r.status_code for r in responses) == [200, 404]
                for _ in range(100):
                    if task.done() or (case == "resume" and f.bridge._approvals):
                        break
                    await asyncio.sleep(.05)
                assert not f.bridge._approvals, done
                result = await asyncio.wait_for(task, 20)
                if case != "resume":
                    assert "TURN_CANCELLED" in result.text
                    assert "handoff.verified" not in result.text
                    assert not done
                    if case == "changed":
                        assert "workbenchHandoff.identity_unverified" in result.text
                    return
                assert "fixture-private-46" not in result.text
                assert "fixture-private-46" not in (tmp_path / "mcp.log").read_text()
                assert result.text.count("event: approval.required") == 2
                assert result.text.count("event: handoff.verified") == 1, result.text[-1500:]
                assert "PAGE_CHANGED" in str(done[0])
                assert "FRESH_SNAPSHOT_REQUIRED" in str(done[1])
                assert "Order 1" in str(done[-1])
                assert len(done) == 3
                assert not f.bridge._approvals
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await f.bridge._destroy_session(ctx["wb_session_id"])
    finally:
        info.unlink(missing_ok=True)
        host.stdin.close()
        try:
            host.wait(timeout=5)
        except subprocess.TimeoutExpired:
            host.kill()
            host.wait()
