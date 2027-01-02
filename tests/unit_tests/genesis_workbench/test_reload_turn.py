"""A1b-3c. Real desktop transport, ephemeral synthetic site, no production switch."""

import asyncio
from contextlib import asynccontextmanager, contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from threading import Thread
from types import SimpleNamespace

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import history_store
from jiuwenswarm.genesis_workbench import reload_operations as ro
from jiuwenswarm.genesis_workbench.live_source_hydration import recover_current_page_cdp_apis
from jiuwenswarm.genesis_workbench.automation_flow import validate_automation_document
from jiuwenswarm.genesis_workbench.automation_runner import UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.datasets import list_datasets, load_dataset
from jiuwenswarm.genesis_workbench.flow_contract import FlowError
from tests.unit_tests.genesis_workbench.test_automation_m2_m3 import (
    _compile_single_submit_doc,
    _upgrade_to_conditional_batch,
)
from tests.unit_tests.genesis_workbench import test_workbench_execution_acceptance as acceptance
from tests.unit_tests.genesis_workbench.reload_stdio_probe import InvalidReceipt, Observation, Reader, Success
from tests.unit_tests.genesis_workbench.reload_turn_capture import CurrentList
from tests.unit_tests.genesis_workbench.reload_stdio_probe import APIS, CLOSE, EXECUTE, PREPARE, PROFILE, _raw

WRAPPER = Path(__file__).resolve().parents[2] / "electron/workbench_reload_turn.stdio.cjs"
TAB = acceptance.TAB_A
OWNER = "a" * 64
ELECTRON = WRAPPER.parents[2] / "jiuwenswarm/channels/desktop/electron/node_modules/electron"
desktop = pytest.mark.skipif(
    not (ELECTRON / "path.txt").is_file() or not shutil.which("node"),
    reason="Requires the desktop Electron installation and Node.js",
)


@contextmanager
def site(case: str):
    hits = []
    cold = b'<title>Orders</title><link rel="icon" href="data:,">'
    read = 'fetch("/rows").then(r => r.json())'
    write = 'fetch("/mark",{method:"POST"}).catch(()=>{})'
    script = read
    if case == "delayed":
        script = f'setTimeout(()=>{read},150);'
    if case == "blocked":
        script = f'{read}.then(()=>{write});'
    if case == "blocked_first":
        # Once a request has been denied, even a later list GET must stay local.
        script = f'{write}.then(()=>{read}).catch(()=>{{}});'
    if case == "late":
        script = read + '.then(()=>setTimeout(()=>fetch("/mark").catch(()=>{}),100));'
    if case == "no_source":
        script = ""
    hot = cold + f'<script nonce="fixture">{script}</script>'.encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            hits.append((self.command, self.path))
            if self.path == "/rows":
                rows = [{"id": 731, "label": "new-document"}]
                if case == "empty":
                    rows = []
                if case == "overflow":
                    rows = rows * 1001
                body = json.dumps({"items": rows, "total": len(rows)}).encode()
                mime = "application/json"
            elif self.path == "/list":
                mime = "text/html"
                body = cold if len(hits) == 1 else hot
                if len(hits) > 1 and case == "login":
                    body = b"<title>Login</title>"
                if len(hits) > 1 and case == "redirect":
                    self.send_response(303)
                    self.send_header("Location", "/login")
                    self.end_headers()
                    return
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'nonce-fixture'; "
                             "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; worker-src 'none'")
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield {
                "port": server.server_port, "templates": [sha256(body).hexdigest() for body in (cold, hot)],
                "scenario": case, "tab": TAB,
            }, hits
        finally:
            server.shutdown()
            thread.join(timeout=3)


@asynccontextmanager
async def connection(tmp_path: Path, config: dict):
    # Keep the host outside the MCP process group so an actual wrapper crash
    # cannot substitute OS process-tree termination for a verified close.
    config = {
        **config, "profile": str(tmp_path / "profile"), "trace": str(tmp_path / "host.jsonl"),
        "secret": secrets.token_hex(32),
    }
    electron = ELECTRON / "dist" / (ELECTRON / "path.txt").read_text().strip()
    env = {**os.environ, "RELOAD_TEST": json.dumps(config)}
    env.pop("ELECTRON_RUN_AS_NODE", None)
    host = subprocess.Popen(
        [str(electron), str(WRAPPER.with_name("workbench_reload_turn.host.cjs"))],
        env=env, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        async with asyncio.timeout(15):
            while True:
                line = await asyncio.to_thread(host.stdout.readline)
                if not line or line.strip():
                    config["hostPort"] = int(line)
                    break
        server = StdioServerParameters(
            command=shutil.which("node") or "node", args=[str(WRAPPER)], env={"RELOAD_TEST": json.dumps(config)},
        )
        async with stdio_client(server) as streams, ClientSession(*streams) as session:
            async with asyncio.timeout(12):
                await session.initialize()
            yield session
    finally:
        try:
            await asyncio.to_thread(host.wait, 5)
        except subprocess.TimeoutExpired:
            host.kill()
            await asyncio.to_thread(host.wait)
            pytest.fail("Host failed to exit")
        finally:
            host.stdout.close()
    assert host.returncode == 0


@pytest.mark.asyncio
async def test_snapshot_budget_counts_the_stored_utf8_bytes():
    origin = "https://fixture.invalid"
    capture = CurrentList(origin, TAB, "orders")
    before = Observation(
        observation_id="a" * 32, documentGeneration=1, queryGeneration=1,
        routeKey="list", truncated=False, hasCurrentBusinessApi=False,
    )
    result = Success(
        ok=True, dispatch="dispatched", unsafe_effect=False, reloaded=True, nav_start_seq=1,
        url=capture.url, new_list_apis=1, document_generation=2, observation_id="b" * 32,
    )
    row = {"id": 1, "label": "单" * 180000}

    async def reply(name, args):
        return {
            **args, "req_id": "cdp-api-1", "document_generation": 2, "query_generation": 2,
            "scope": sha256(b"[]").hexdigest()[:32],
            "snapshot": {
                "ok": True, "source_url": origin + "/rows", "items_path": "items", "columns": ["id", "label"],
                "pages_fetched": 1, "records": [row], "total_count": 1, "coverage": {
                    "status": "unknown", "channel": "api_capture", "reason": "FULL_SCOPE_UNVERIFIED",
                    "captured_pages": 1, "captured_rows": 1, "expected_rows": 1,
                },
            },
        }

    attempt = SimpleNamespace(turn=SimpleNamespace(turn_id="turn"), operation="c" * 32, tab=TAB, _call=reply)
    staged = await capture.stage(attempt, result, before)
    assert len(staged.records.encode()) <= 1024 * 1024 and json.loads(staged.records) == [row]
    row["label"] *= 2
    with pytest.raises(InvalidReceipt):
        await capture.stage(attempt, result, before)


@pytest.mark.parametrize("name", [PREPARE, EXECUTE, CLOSE])
def test_nested_private_tools(tmp_path, name):
    namespace = "b" * 64
    doc = _upgrade_to_conditional_batch(_compile_single_submit_doc(namespace), namespace, with_dialog=True)
    validate_automation_document(doc, namespace)
    branch = doc["revision"]["definition"]["steps"][0]["body"][1]["then"]
    branch.append({"op": name, "id": "bad_reload"})
    runner = UnifiedAutomationRunner(run_store=RunStateStore(tmp_path / "runs"))
    with pytest.raises(FlowError, match="unsupported_automation_op"):
        runner.preflight(document=doc, namespace=namespace, tab_id=TAB, expected_origin=None)
    with pytest.raises(FlowError, match="unsupported_automation_op"):
        runner.execute_single_step(document=doc, namespace=namespace, tab_id=TAB, step_id="bad_reload")
    for mode in ("dry_run", "sample_trial", "execute"):
        with pytest.raises(FlowError, match="unsupported_automation_op"):
            runner.execute(document=doc, namespace=namespace, tab_id=TAB, execution_mode=mode)


def verify_restart(root: Path, origin: str, payload: dict) -> None:
    script = Path(__file__).with_name("reload_turn_restart.py")
    subprocess.run(
        [sys.executable, "-B", str(script), str(root), OWNER, origin],
        check=True, timeout=100, input=json.dumps(payload).encode(),
        env={**os.environ, "JIUWENSWARM_DATA_DIR": str(root.parent / "child-data"),
             "PYTHONPATH": str(WRAPPER.parents[2])},
    )


@desktop
@pytest.mark.asyncio
@pytest.mark.parametrize("body_before_commit", [False, True])
async def test_transport(tmp_path, body_before_commit):
    with site("success") as (config, hits):
        config["bodyBeforeCommit"] = body_before_commit
        async with connection(tmp_path, config) as session:
            profile = await _raw(session, PROFILE, {})
            args = {"observation_id": profile["observation_id"]}
            assert profile == await _raw(session, APIS, args)
            common = {"operation_id": "a" * 32, "protocol": 1, "budget_ms": 18000}
            bound = {**common, **args, "expected_document_generation": 1}
            assert (await _raw(session, PREPARE, bound))["prepared"]
            receipt = await _raw(session, EXECUTE, {**bound, "budget_ms": 17000})
            assert receipt == await _raw(session, EXECUTE, {**bound, "budget_ms": 16500})
            result = await _raw(session, "workbench_capture_api_dataset", {
                **common, "budget_ms": 16000, "observation_id": receipt["observation_id"],
                "nav_start_seq": receipt["nav_start_seq"],
            })
            assert result["snapshot"]["records"][0]["id"] == 731
            released = await _raw(session, CLOSE, {**common, "mode": "close", "budget_ms": 15000})
            assert released["destroyed"]
            assert released == await _raw(session, CLOSE, {**common, "mode": "close", "budget_ms": 14500})
        assert hits == [("GET", "/list"), ("GET", "/list"), ("GET", "/rows")]
        proof = json.loads((tmp_path / "host.jsonl.release").read_bytes())
        assert proof["generation"] == 2 and proof["nativeCalls"] == 1 and not proof.get("rejectedAt")
        if body_before_commit:
            assert proof["initialOrder"] == "network_first"


@desktop
@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "success", "empty", "no_source", "blocked", "blocked_first", "late", "redirect", "login", "lost_close", "stale",
    "overflow", "disconnect", "compete", "revoked", "delivery_failed", "cancel", "delayed",
])
async def test_real_turn(tmp_path, monkeypatch, case):
    with site(case) as (config, hits):
        origin = f"http://127.0.0.1:{config['port']}"
        fixture = acceptance.runtime_fixture(tmp_path, monkeypatch, origin=origin)
        fixture.owner = OWNER
        execution = fixture.bridge.execution
        root = tmp_path / "workbench_sessions"
        audit = tmp_path / "host.jsonl.release"

        def authorize(ref):
            if case == "revoked" and audit.exists():
                return False
            return ref.tab_id == TAB and ref.app_id == "orders"

        policy = ro.ReloadPolicy(
            execution.owner, {"orders": "synthetic"},
            authorize, lambda _: False,
        )
        service = ro.ReloadOperations(root, policy)
        service.initialize()
        execution.reload_operations = service
        capture = CurrentList(origin, TAB, "orders")
        if case == "delivery_failed":
            def fail_save(*args, **kwargs):
                raise OSError("Dataset storage unavailable")

            monkeypatch.setattr("tests.unit_tests.genesis_workbench.reload_turn_capture.save_dataset", fail_save)
        outcomes = []
        request_id = "read-current-list"
        stem = sha256(request_id.encode()).hexdigest()[:32]

        original_factory = fixture.bridge._make_reload_turn
        turns = []

        def bind_reader(entry, runtime_session, path, store):
            turn = original_factory(entry, runtime_session, path, store)
            assert turn is not None and turn.request_stem == stem and turn.service is service
            turn.bindings = (Reader(turn.collector, {TAB: session}, capture).binding(TAB),)
            turns.append(turn)
            return turn

        monkeypatch.setattr(fixture.bridge, "_make_reload_turn", bind_reader)

        async def build(*, entry, agent, allowed_origins, collector):
            async def stream(inputs):
                turn, = turns
                profile = None

                async def read(name, args):
                    nonlocal profile
                    assert collector.browser_read_lock.locked() and not args
                    if name == PROFILE:
                        profile = Observation.model_validate(await _raw(session, PROFILE, {}))
                    else:
                        assert name == APIS and profile is not None
                        paired = await _raw(session, APIS, {"observation_id": profile.observation_id})
                        assert Observation.model_validate(paired) == profile
                    assert not profile.hasCurrentBusinessApi and not profile.truncated
                    return True, json.dumps({"url": capture.url, "apis": []})

                collector.read_registered_browser = read

                async def recover():
                    *old, result = await recover_current_page_cdp_apis(
                        collector, context_tab_id=TAB, target_tab_id=TAB, referenced_tabs=[],
                        allowed_origins=allowed_origins, live_url=capture.url, trial_requested=False,
                        allow_reload=True, merge_alignments=lambda current, _: current, reload_turn=turn,
                    )
                    assert result and not any(old)
                    return result

                if case == "compete":
                    results = await asyncio.gather(*(recover() for _ in range(3)))
                    assert sorted(item.state for item in results) == ["completed", "skipped", "skipped"]
                    result = next(item for item in results if item.state == "completed")
                elif case == "cancel":
                    task = asyncio.create_task(recover())
                    while not task.done() and ("GET", "/rows") not in hits:
                        await asyncio.sleep(0.01)
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        outcomes.append(("cancelled", None))
                        raise
                    raise AssertionError("Cancellation was lost")
                else:
                    result = await recover()
                outcomes.append((result.state, result.reason))
                if result.reason != "delivered":
                    raise result.incomplete()
                assert capture.delivered
                yield {"type": "answer", "payload": {"content": "Observed list"}}
            return SimpleNamespace(stream=stream)

        monkeypatch.setattr(fixture.bridge, "_build_deep_agent", build)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
            context = await acceptance.bind(client)
            directory = root / context["wb_session_id"]
            payload = {**context, "turn_request_id": request_id, "user_prompt": "Read the current list"}
            async with connection(tmp_path, config) as session:
                response = await client.post(acceptance.API + "/turn", json=payload)
                assert turns and turns[0].attempts, response.text[-1400:]
                assert turns[0].closed and turns[0].budget.used_readonly_retries == 1
                # Check the independent host before MCP tears down the process group.
                async with asyncio.timeout(7):
                    while not audit.exists():
                        await asyncio.sleep(0.05)
            trace = [json.loads(line) for line in (tmp_path / "host.jsonl").read_text().splitlines()]
            proof = json.loads(audit.read_bytes())
            assert proof["nativeCalls"] == 1 and proof["pending"] == proof["remainingViews"] == 0
            assert proof["released"] and proof["destroyed"]
            assert hits[:2] == [("GET", "/list")] * 2, (trace, outcomes, response.text[-800:])
            no_list = case in {"redirect", "login", "no_source", "blocked_first"}
            assert hits[2:] == ([] if no_list else [("GET", "/rows")])
            assert sum(event["event"] == EXECUTE for event in trace) == 1
            calls = [event["event"] for event in trace]
            assert calls.count(PROFILE) >= 2 and calls.count(APIS) >= 2
            assert calls.count(PREPARE) == 1
            if CLOSE in calls:
                assert not {PROFILE, APIS, PREPARE, EXECUTE}.intersection(calls[calls.index(CLOSE) + 1:])
            assert all(secret not in response.text for secret in ("grant", "observation_id", "new-document", "leaseId"))
            request = ro.read_request(directory / "turn_requests" / (stem + ".json"))
            state = request["reload_operations"][0]["state"]
            if case in {"success", "empty", "compete", "delayed"}:
                assert state == "completed" and capture.delivered, (outcomes, trace, response.text[-900:])
                assert "event: turn.done" in response.text and "event: ui.collection" in response.text, response.text[-900:]
                _, rows = load_dataset(directory, capture.delivered)
                assert rows == ([] if case == "empty" else [{"id": 731, "label": "new-document"}])
            else:
                assert not list_datasets(directory) and "event: ui.collection" not in response.text
                assert "event: turn.done" not in response.text
                if case == "cancel":
                    assert "TURN_CANCELLED" in response.text and outcomes[0][0] == "cancelled"
                    history = history_store.get_session_detail(context["wb_session_id"], owner_key=OWNER, base_dir=root)
                    message = history["messages"][-1]
                    assert message["turnOutcome"] == "cancelled" and message["errorCode"] == "TURN_CANCELLED"
                    assert message["errorDetailKey"] == "workbenchRuntime.outcomeUnverified"
                    assert "new-document" not in json.dumps(history)
                else:
                    assert "event: turn.incomplete" in response.text
                assert "event: text.final" not in response.text
                expected = {
                    "no_source": "completed", "delivery_failed": "completed", "blocked": "blocked", "late": "blocked",
                }.get(case, "pending")
                assert state == expected, (trace, outcomes)
                key = {"completed": "workbenchPlan.reloadSourceMissing", "blocked": "workbenchPlan.readOnlyRequestBlocked"}
                if case == "delivery_failed":
                    assert "workbenchPlan.reloadDeliveryFailed" in response.text
                elif case != "cancel":
                    assert key.get(state, "workbenchRuntime.outcomeUnverified") in response.text
                if case == "revoked":
                    assert "pending_reload" not in response.text
                elif state == "pending":
                    assert request["reload_operations"][0]["operation_id"] in response.text
            original_hits = hits.copy()
            if case == "disconnect":
                await asyncio.to_thread(verify_restart, root, origin, payload)
            execution.reload_operations = ro.ReloadOperations(root, policy)
            execution.reload_operations.recover()
            replay = await client.post(acceptance.API + "/turn", json=payload)
            assert (ro.UNVERIFIED if state == "pending" else "WORKBENCH_REQUEST_ALREADY_ACCEPTED") in replay.text
            if state == "pending":
                assert '"recoverable":false' in replay.text.replace(" ", "")
            assert len(outcomes) == len(turns) == 1
            assert hits == original_hits
