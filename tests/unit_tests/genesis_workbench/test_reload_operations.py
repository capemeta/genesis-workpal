"""Isolated desktop admission, crash recovery and authorized review."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_workbench import history_store, reload_operations as ro, runtime_bridge
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from tests.unit_tests.genesis_workbench import test_workbench_execution_acceptance as acceptance
from tests.unit_tests.genesis_workbench.reload_stdio_probe import TAB, TurnProbe
from tests.unit_tests.genesis_workbench.test_reload_stdio import EXECUTE, connection, events, turn

OWNER = "a" * 64
REF = ro.Locator(
    wb_session_id="wb_recovery", turn_id="turn", request_stem="b" * 32, operation_id="c" * 32,
    app_id="fixture", tab_id=TAB,
)
DOMAINS = {"fixture": "sales", "orders": "sales", "reports": "accounting"}


def write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def policy(context: SimpleNamespace) -> ro.ReloadPolicy:
    return ro.ReloadPolicy(lambda: context.owner, DOMAINS, lambda _: context.allowed, lambda _: context.stopped)


@pytest.fixture
def workspace(tmp_path: Path) -> SimpleNamespace:
    root = tmp_path / "workbench_sessions"
    path = root / REF.wb_session_id / "turn_requests" / (REF.request_stem + ".json")
    write(path.parent.parent / "binding.json", {"app_id": REF.app_id, "owner": OWNER})
    write(path, {"turn_id": REF.turn_id, "fingerprint": "d" * 64, "tabs_fingerprint": "e" * 64, "future": 47})
    ctx = SimpleNamespace(
        owner=OWNER, allowed=True, stopped=False, root=root, path=path, index=root / ".reload-pending.json",
    )
    ctx.service = ro.ReloadOperations(root, policy(ctx))
    ctx.service.initialize()
    return ctx


def restart(ctx: SimpleNamespace) -> ro.ReloadOperations:
    service = ro.ReloadOperations(ctx.root, policy(ctx))
    service.recover()
    return service


def claim(ctx: SimpleNamespace):
    return history_store.claim_execution(REF.wb_session_id, base_dir=ctx.root)


def delete(ctx: SimpleNamespace) -> None:
    history_store.delete_session(REF.wb_session_id, owner_key=OWNER, base_dir=ctx.root)


def test_pending_survives_alias_rebinding_disable_and_deletion(workspace):
    ctx = workspace
    with claim(ctx):
        ctx.service.register(REF)
        with pytest.raises(WorkbenchError, match="正在执行"):
            delete(ctx)
    service = restart(ctx)
    for apps in [{"fixture"}, {"orders"}, {"reports", "orders"}, {"unknown"}]:
        with pytest.raises(WorkbenchError):
            service.check(OWNER, apps)
    service.check(OWNER, {"reports"})
    with pytest.raises(WorkbenchError):
        ro.require_available(ctx.root, None, OWNER, {"orders"})
    with pytest.raises(WorkbenchError):
        delete(ctx)
    ctx.owner = "f" * 64
    with pytest.raises(WorkbenchError):
        service.inspect(REF.wb_session_id, REF.turn_id, REF.operation_id, review=True)
    ctx.owner = OWNER
    ctx.stopped = True
    ctx.allowed = False
    with pytest.raises(WorkbenchError):
        service.inspect(REF.wb_session_id, REF.turn_id, REF.operation_id, review=True)
    ctx.allowed = True
    result = service.inspect(REF.wb_session_id, REF.turn_id, REF.operation_id, review=True)
    assert result["state"] == "reviewed"
    with claim(ctx):
        with pytest.raises(WorkbenchError):
            service.register(REF.model_copy(update={"operation_id": "0" * 32}))
        with pytest.raises(WorkbenchError):
            service.register(REF.model_copy(update={"tab_id": "other"}))
    assert json.loads(ctx.index.read_bytes())["entries"] == {}
    delete(ctx)
    assert not ctx.path.exists()


@pytest.mark.parametrize("fault", ["index", "duplicate", "version", "path", "lost", "binding", "state", "request", "owner"])
def test_recovery_refuses_damaged_or_conflicting_evidence(workspace, fault):
    ctx = workspace
    with claim(ctx):
        ctx.service.register(REF)
    data = json.loads(ctx.index.read_bytes())
    if fault == "index":
        ctx.index.unlink()
    elif fault == "duplicate":
        ctx.index.write_text('{"schema":1,"entries":{},"entries":{}}')
    elif fault == "version":
        write(ctx.index, {**data, "schema": True})
    elif fault == "path":
        next(iter(data["entries"].values()))["request_stem"] = "../other"
        write(ctx.index, data)
    elif fault == "lost":
        write(ctx.index, {**data, "entries": {}})
    elif fault == "binding":
        write(ctx.path.parent.parent / "binding.json", {"owner": "0" * 64, "app_id": REF.app_id})
    elif fault == "request":
        ctx.path.unlink()
    else:
        request = ro.read_request(ctx.path)
        request["reload_operations"][0][fault] = "invented"
        write(ctx.path, request)
    with pytest.raises(WorkbenchError):
        restart(ctx)
    with pytest.raises(WorkbenchError):
        ctx.service.initialize()
    with pytest.raises(WorkbenchError):
        delete(ctx)


def test_concurrent_run_merge_and_registration(workspace):
    ctx = workspace

    def reserve():
        with ro.update_request(ctx.path, REF.turn_id) as data:
            data.update(run_id="run", preview_digest="preview", plan_digest="plan")

    with claim(ctx), ThreadPoolExecutor(2) as pool:
        tasks = [pool.submit(reserve), pool.submit(ctx.service.register, REF)]
        for task in tasks:
            task.result(timeout=10)
        ctx.service.finish(REF, "blocked")
    record = ro.read_request(ctx.path)
    assert record["future"] == 47 and record["preview_digest"] == "preview" and record["run_id"] == "run"
    assert record["plan_digest"] == "plan" and record["reload_operations"][0]["state"] == "blocked"
    ctx.stopped = True
    with pytest.raises(WorkbenchError):
        ctx.service.inspect(REF.wb_session_id, REF.turn_id, REF.operation_id, review=True)


_CHILD = """
import os, sys
from pathlib import Path
from jiuwenswarm.genesis_workbench import history_store, reload_operations as ro
root = Path(sys.argv[1])
ref = ro.Locator.model_validate_json(sys.argv[2])
domains = {"fixture": "sales", "orders": "sales", "reports": "accounting"}
service = ro.ReloadOperations(root, ro.ReloadPolicy(lambda: "a" * 64, domains, lambda _: True, lambda _: False))
service.recover()
real = ro.atomic_write
point = int(sys.argv[3])
counter = 0
def replace(path, raw):
    global counter
    if point == 2 * counter:
        os._exit(71)
    real(path, raw)
    if point == 2 * counter + 1:
        os._exit(71)
    counter += 1
ro.atomic_write = replace
with history_store.claim_execution(ref.wb_session_id, base_dir=root):
    if point == -1:
        print("claimed", flush=True)
        sys.stdin.readline()
    service.register(ref)
    (root / ".sent").write_text("1")
    service.finish(ref, "completed")
"""


def child(ctx, point: int) -> list[str]:
    return [sys.executable, "-B", "-c", _CHILD, str(ctx.root), REF.model_dump_json(), str(point)]


@pytest.mark.parametrize("point", range(8))
def test_process_exit_before_and_after_each_replace(workspace, point):
    ctx = workspace
    result = subprocess.run(child(ctx, point), capture_output=True, timeout=90)
    assert result.returncode == 71, result.stderr[-500:]
    service = restart(ctx)
    assert (ctx.root / ".sent").exists() == (point >= 4)
    record = ro.read_request(ctx.path)
    assert record["future"] == 47
    pending = 1 <= point <= 4
    assert bool(json.loads(ctx.index.read_bytes())["entries"]) == pending
    assert service.replay_pending(ctx.path, record) == pending
    if point == 0:
        assert "reload_operations" not in record
    elif point in (1, 2):
        assert record["reload_operations"][0]["reason"] == "registration_interrupted"
        with claim(ctx), pytest.raises(WorkbenchError):
            service.finish(REF, "completed")
    else:
        assert record["reload_operations"][0]["state"] == ("pending" if pending else "completed")
    if pending:
        with pytest.raises(WorkbenchError):
            service.check(OWNER, {"orders"})
    else:
        service.check(OWNER, {"orders"})


def test_process_competition_excludes_second_session_and_delete(workspace):
    ctx = workspace
    with subprocess.Popen(child(ctx, -1), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as peer:
        try:
            assert peer.stdout.readline().strip() == "claimed"
            with pytest.raises(WorkbenchError) as conflict, history_store.claim_execution("wb_other", base_dir=ctx.root):
                pytest.fail("duplicate desktop admission")
            assert conflict.value.code == "WORKBENCH_DESKTOP_BUSY"
            with pytest.raises(WorkbenchError) as busy:
                delete(ctx)
            assert busy.value.code == "WORKBENCH_TURN_BUSY"
        finally:
            peer.communicate("\n", timeout=40)
    assert peer.returncode == 0
    assert ro.read_request(ctx.path)["reload_operations"][0]["state"] == "completed"


@pytest.mark.parametrize("case", ["success", "disconnect", "legacy_close", "disk", "after_replace"])
async def test_stdio_dispatch_requires_confirmed_admission(workspace, tmp_path, monkeypatch, case):
    ctx = workspace
    original = ro.atomic_write

    def inject(path, content):
        if path == ctx.path and case == "disk":
            raise OSError("disk full")
        original(path, content)
        if path == ctx.path and case == "after_replace":
            raise OSError("sync failed")

    monkeypatch.setattr(ro, "atomic_write", inject)
    async with connection(tmp_path, case) as session:
        with claim(ctx):
            probe = TurnProbe(turn(tmp_path), {TAB: session}, (ctx.service, REF.wb_session_id, REF.request_stem))
            result = await probe.run(TAB)
    monkeypatch.setattr(ro, "atomic_write", original)
    service = restart(ctx)
    assert result == ("completed" if case == "success" else "unverified")
    assert events(tmp_path).count(EXECUTE) == (0 if case in {"disk", "after_replace"} else 1)
    assert service.replay_pending(ctx.path, ro.read_request(ctx.path)) == (case != "success")


@pytest.mark.parametrize("case", ["success", "legacy_close"])
async def test_cancel_during_registration_keeps_lease_until_write_settles(workspace, tmp_path, monkeypatch, case):
    ctx = workspace
    writing, release = Event(), Event()
    original = ro.atomic_write

    def slow(path, content):
        if path == ctx.path:
            writing.set()
            assert release.wait(10)
        original(path, content)

    monkeypatch.setattr(ro, "atomic_write", slow)
    async with connection(tmp_path, case) as session:
        async def worker():
            with claim(ctx):
                probe = TurnProbe(turn(tmp_path), {TAB: session}, (ctx.service, REF.wb_session_id, REF.request_stem))
                await probe.run(TAB)

        task = asyncio.create_task(worker())
        try:
            assert await asyncio.to_thread(writing.wait, 10)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            with pytest.raises(WorkbenchError):
                delete(ctx)
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert EXECUTE not in events(tmp_path)
    record = ro.read_request(ctx.path)
    assert restart(ctx).replay_pending(ctx.path, record) == (case == "legacy_close")
    if case == "success":
        assert record["reload_operations"][0]["reason"] == "cancelled_before_send"


async def test_cancellation_after_send_cannot_clear_pending(workspace, tmp_path):
    ctx = workspace
    async with connection(tmp_path, "hang") as session:
        with claim(ctx):
            probe = TurnProbe(turn(tmp_path), {TAB: session}, (ctx.service, REF.wb_session_id, REF.request_stem))
            task = asyncio.create_task(probe.run(TAB))
            async with asyncio.timeout(10):
                while EXECUTE not in events(tmp_path):
                    await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert events(tmp_path).count(EXECUTE) == 1
    assert restart(ctx).replay_pending(ctx.path, ro.read_request(ctx.path))


def test_verifier_failure_never_grants_review(workspace):
    ctx = workspace
    with claim(ctx):
        ctx.service.register(REF)

    def unavailable(_ref):
        raise TimeoutError()

    service = ro.ReloadOperations(ctx.root, ro.ReloadPolicy(lambda: OWNER, DOMAINS, lambda _: True, unavailable))
    service.recover()
    args = (REF.wb_session_id, REF.turn_id, REF.operation_id)
    assert not service.inspect(*args, review=False)["can_review"]
    with pytest.raises(WorkbenchError):
        service.inspect(*args, review=True)
    assert service.replay_pending(ctx.path, ro.read_request(ctx.path))


async def test_http_replay_conflict_cross_session_and_checked_review(tmp_path, monkeypatch):
    f = acceptance.runtime_fixture(tmp_path, monkeypatch)
    f.owner, f.allowed, f.stopped = OWNER, True, False
    root = tmp_path / "workbench_sessions"
    service = ro.ReloadOperations(root, policy(f))
    service.initialize()
    execution = f.bridge.execution
    execution.reload_operations = service
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    calls = []

    async def inject(payload, session_id):
        ref = ro.Locator(
            wb_session_id=session_id, request_stem=payload["_request_path"].stem,
            turn_id=payload["_admitted_turn_id"], tab_id=acceptance.TAB_A, app_id="orders",
            operation_id=REF.operation_id,
        )
        service.register(ref)
        calls.append(ref)
        yield "event: turn.incomplete\ndata: {}\n\n"

    monkeypatch.setattr(f.bridge, "_stream_session_turn", inject)
    api = acceptance.API
    status = api + "/reload-operations/status"
    review = api + "/reload-operations/review"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        context = await acceptance.bind(client)
        other = await acceptance.bind(client, "wb_second", tab=acceptance.TAB_B)
        payload = {**context, "turn_request_id": "request-test", "user_prompt": "Read"}
        first = await client.post(api + "/turn", json=payload)
        assert len(calls) == 1, first.text
        ref = calls[0]
        service = ro.ReloadOperations(root, policy(f))
        service.recover()
        execution.reload_operations = service
        identity = {"wb_session_id": ref.wb_session_id, "turn_id": ref.turn_id, "operation_id": ref.operation_id}
        decision = {**identity, "expected_state": "pending", "decision": "checked_no_issue"}
        conflict = await client.post(api + "/turn", json={**payload, "user_prompt": "Different"})
        assert "WORKBENCH_REQUEST_CONFLICT" in conflict.text
        for request in [payload, {**payload, **other, "turn_request_id": "new-request"}]:
            replay = await client.post(api + "/turn", json=request)
            assert "turn.incomplete" in replay.text and ro.UNVERIFIED in replay.text
            assert "WORKBENCH_REQUEST_ALREADY_ACCEPTED" not in replay.text
            assert ref.operation_id in replay.text and ref.wb_session_id in replay.text
            assert "scope_key" not in replay.text and OWNER not in replay.text
        f.allowed = False
        assert ref.operation_id not in (await client.post(api + "/turn", json=payload)).text
        f.allowed = True
        assert len(calls) == 1
        session = execution.match_context(other)
        with pytest.raises(WorkbenchError) as blocked:
            await execution.start(session, {**other, "revision": "0" * 64, "task_id": "fake"})
        assert blocked.value.code == ro.UNVERIFIED
        monkeypatch.setattr(execution, "_view", lambda *_: {"status": "paused", "state_version": 1})
        with pytest.raises(WorkbenchError) as blocked:
            await execution.resume(session, "run_req_" + "0" * 32, 1)
        assert blocked.value.code == ro.UNVERIFIED
        info = await client.get(status, params=identity)
        assert info.status_code == 200 and info.json()["can_review"] is False
        assert OWNER not in info.text and "scope_key" not in info.text
        assert (await client.post(review, json=decision)).status_code == 403
        client.headers["origin"] = "http://localhost"
        assert (await client.post(review, json=decision)).status_code == 409
        f.stopped = True
        assert (await client.get(status, params=identity)).json()["can_review"]
        for changes in [{"decision": "retry"}, {"stopped": True}, {"turn_id": "stale"}, {"expected_state": "done"}]:
            assert (await client.post(review, json={**decision, **changes})).status_code == 409
        f.owner = "f" * 64
        denied = await client.post(review, json=decision)
        assert denied.status_code in (403, 404) and ref.tab_id not in denied.text
        f.owner = OWNER
        result = await client.post(review, json=decision)
        assert result.json()["state"] == "reviewed" and not result.json()["can_review"]
        path = root / ref.wb_session_id / "turn_requests" / (ref.request_stem + ".json")
        before = path.read_bytes()
        assert (await client.post(review, json=decision)).json() == result.json()
        assert before == path.read_bytes()
        item = ro.read_request(path)["reload_operations"][0]
        assert item["reviewer"] == OWNER and type(item["reviewed_at"]) is int
        assert "WORKBENCH_REQUEST_ALREADY_ACCEPTED" in (await client.post(api + "/turn", json=payload)).text
        assert len(calls) == 1
        execution.check_reload_access(session)


def test_domain_alias_cannot_drift_after_restart(workspace):
    ctx = workspace
    with claim(ctx):
        ctx.service.register(REF)
    changed = ro.ReloadPolicy(lambda: OWNER, {**DOMAINS, "orders": "new"}, lambda _: True, lambda _: True)
    with pytest.raises(WorkbenchError):
        ro.ReloadOperations(ctx.root, changed).recover()


def test_bad_admission_cannot_be_deleted_as_terminal(workspace):
    ctx = workspace
    with claim(ctx):
        ctx.service.register(REF)
        ctx.service.finish(REF, "skipped")
    data = ro.read_request(ctx.path)
    del data["fingerprint"]
    write(ctx.path, data)
    with pytest.raises(WorkbenchError):
        delete(ctx)


def test_review_retry_after_failed_locator_removal(workspace, monkeypatch):
    ctx = workspace
    with claim(ctx):
        ctx.service.register(REF)
    ctx.stopped = True
    atomic = ro.atomic_write

    def fail(path, raw):
        if path == ctx.index:
            raise OSError("disk full")
        atomic(path, raw)

    args = REF.wb_session_id, REF.turn_id, REF.operation_id
    with monkeypatch.context() as patch:
        patch.setattr(ro, "atomic_write", fail)
        with pytest.raises(WorkbenchError):
            ctx.service.inspect(*args, review=True)
    before = ctx.path.read_bytes()
    assert ctx.service.inspect(*args, review=True)["state"] == "reviewed"
    assert before == ctx.path.read_bytes()
    ctx.service.check(OWNER, {"orders"})


def test_direct_draft_and_passive_tab_isolation(workspace):
    ctx = workspace
    with claim(ctx):
        ctx.service.register(REF)
    assert ctx.service.available(OWNER, {"orders", "reports"}) == {"reports"}
    with pytest.raises(WorkbenchError):
        ro.run_automation(ctx.root, ctx.service, {"owner": OWNER, "app_id": "orders"}, lambda: pytest.fail("ran"))

    def other():
        with pytest.raises(WorkbenchError), claim(ctx):
            pytest.fail("draft action must own the desktop")
        return {"ok": True}

    assert ro.run_automation(ctx.root, ctx.service, {"owner": OWNER, "app_id": "reports"}, other)["ok"]


def test_recovered_registration_is_review_only(workspace):
    ctx = workspace
    with claim(ctx):
        ctx.service.register(REF)
    recovered = restart(ctx)
    with claim(ctx), pytest.raises(WorkbenchError):
        recovered.finish(REF, "skipped")


def test_live_service_rechecks_an_unexpected_index_replacement(workspace):
    ctx = workspace
    before = ctx.index.read_bytes()
    with claim(ctx):
        ctx.service.register(REF)
    ctx.index.write_bytes(before)
    with claim(ctx), pytest.raises(WorkbenchError):
        ctx.service.check(OWNER, {"orders"})


def test_second_service_observes_valid_changes_without_restart(workspace):
    ctx = workspace
    peer = restart(ctx)
    with claim(ctx):
        ctx.service.register(REF)
    with claim(ctx), pytest.raises(WorkbenchError):
        peer.check(OWNER, {"orders"})
    ctx.stopped = True
    peer.inspect(REF.wb_session_id, REF.turn_id, REF.operation_id, review=True)
    with claim(ctx):
        ctx.service.check(OWNER, {"orders"})


@pytest.mark.parametrize("case", ["owner", "bytes", "duplicate", "pending", "index"])
def test_capacity_preflight_is_read_only_and_grants_no_authority(workspace, case):
    ctx = workspace
    with claim(ctx):
        ctx.service.preflight(REF, OWNER)
        with pytest.raises(WorkbenchError):
            ctx.service.finish(REF, "completed")
        if case == "bytes":
            with ro.update_request(ctx.path, REF.turn_id) as request:
                request["padding"] = "a" * (ro._LIMIT - len(ro._serialize(request)) - 32)
        elif case == "duplicate":
            ctx.service.register(REF)
            ctx.service.finish(REF, "skipped")
        elif case == "pending":
            ctx.service.register(REF.model_copy(update={"app_id": "reports", "tab_id": "other", "operation_id": "1" * 32}))
        elif case == "index":
            entries = {
                f"{i:064x}": REF.model_copy(update={"operation_id": f"{i:032x}", "tab_id": f"tab{i}"})
                for i in range(256)
            }
            ctx.service._save_entries(entries)
        before = ctx.path.read_bytes(), ctx.index.read_bytes()
        with pytest.raises(WorkbenchError):
            ctx.service.preflight(REF, "f" * 64 if case == "owner" else OWNER)
        if case in {"bytes", "index", "duplicate"}:
            with pytest.raises(WorkbenchError):
                ctx.service.register(REF)
        assert (ctx.path.read_bytes(), ctx.index.read_bytes()) == before


def test_request_and_workspace_limits_do_not_evict(workspace):
    ctx = workspace
    with claim(ctx):
        for count in range(16):
            ref = REF.model_copy(update={"tab_id": f"tab{count}", "operation_id": f"{count:032x}"})
            ctx.service.register(ref)
            ctx.service.finish(ref, "skipped")
        with pytest.raises(WorkbenchError):
            ctx.service.preflight(REF, OWNER)
        with pytest.raises(WorkbenchError):
            ctx.service.register(REF)
    assert len(ro.read_request(ctx.path)["reload_operations"]) == 16
    assert not json.loads(ctx.index.read_bytes())["entries"]
    entries = {
        f"{i:064x}": REF.model_copy(update={"operation_id": f"{i:032x}", "tab_id": f"tab{i}"})
        for i in range(257)
    }
    with history_store.claim_desktop(ctx.root):
        ro._save(ctx.root, dict(list(entries.items())[:256]))
        before = ctx.index.read_bytes()
        with pytest.raises(WorkbenchError):
            ro._save(ctx.root, entries)
        assert before == ctx.index.read_bytes()
        ctx.index.write_bytes(before + b" " * (256 * 1024))
        with pytest.raises(WorkbenchError):
            ctx.service.check(OWNER, {"fixture"})
