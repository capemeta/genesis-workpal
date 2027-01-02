"""A2 admission, cancellation and scope boundaries without a browser process."""

import asyncio
import json
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.live_source_hydration import recover_current_page_cdp_apis
from jiuwenswarm.genesis_workbench.recovery_policy import RecoveryBudget
from jiuwenswarm.genesis_workbench.reload_operations import ReloadOperations, ReloadPolicy
from jiuwenswarm.genesis_workbench.reload_turn import (
    Channel, CurrentListBinding, ReloadRequest, ReloadTurn, safe_reload_current_page,
)
from tests.unit_tests.genesis_workbench import test_workbench_execution_acceptance as acceptance
from tests.unit_tests.genesis_workbench.reload_stdio_probe import ORIGIN, OTHER, TAB
from tests.unit_tests.genesis_workbench.test_reload_stdio import turn as make_collector

pytestmark = pytest.mark.asyncio
URL = ORIGIN + "/list"
REQUEST = ReloadRequest("discovery", "turn", TAB, TAB, "fixture", URL, "guided_auto", False, "current_list")


@pytest.fixture
def reader(tmp_path):
    collector = make_collector(tmp_path)
    collector.read_target_tabs[OTHER] = "fixture"
    channel = Mock(spec=Channel)
    channel.observe.return_value = channel.close.return_value = channel.stage.return_value = True
    channel.execute.return_value = "completed"
    store = Mock(spec=ReloadOperations)
    pin = Mock(return_value=channel)
    turn = ReloadTurn(
        collector, store, "wb_wire", "e" * 32, collector.owner_key, lambda: True,
        tuple(CurrentListBinding("fixture", tab, ORIGIN, URL, pin) for tab in (TAB, OTHER)),
    )
    return SimpleNamespace(turn=turn, collector=collector, channel=channel, store=store, pin=pin)


@pytest.mark.parametrize("change", [
    {"trial": True}, {"trial": 0}, {"mode": "read_only"}, {"turn_id": "old"}, {"tab_id": ""},
    {"tab_id": "tab_" + "c" * 32}, {"app_id": ""}, {"app_id": "other"}, {"scope": "paginated"},
    {"scope": "unknown"}, {"context_tab_id": OTHER}, {"url": URL + "?page=2"},
])
async def test_ineligible_requires_no_capability_or_cost(reader, change):
    request = replace(REQUEST, **change)
    assert await safe_reload_current_page(reader.turn, request) is None
    assert not reader.pin.called and not reader.store.mock_calls
    assert not reader.turn.attempts and not reader.collector.check_runtime_access.called


@pytest.mark.parametrize("case", ["pending", "evidence", "resume", "scope", "origin", "permission", "unbound"])
async def test_local_scope_fails_before_probe(reader, case):
    c = reader.collector
    if case == "pending":
        c.pending_effects.append({})
    elif case == "evidence":
        c.evidence.pending_operations["id"] = ("fill", TAB)
    elif case == "resume":
        c.resume_dom_dataset_id = "checkpoint"
    elif case == "scope":
        c.requested_full_scope = True
    elif case == "origin":
        c.read_targets.clear()
    elif case == "permission":
        c.runtime_permissions = frozenset({"navigate"})
    else:
        reader.turn.bindings = ()
    assert await safe_reload_current_page(reader.turn, REQUEST) is None
    assert not reader.pin.called and not reader.store.mock_calls and not reader.turn.attempts


@pytest.mark.parametrize("profile,apis", [
    ({"tables": [{"headers": ["a"]}]}, []), ({"truncated": True}, []), ({"url": URL + "?changed"}, []),
    ({"apis": [{}]}, []), ({}, None), ({}, [{"source": "page_tap"}]), ({}, [{}]),
])
async def test_ordinary_probe_does_not_promote_ambiguous_data(reader, profile, apis):
    reader.collector.read_registered_browser = AsyncMock(side_effect=[
        (True, json.dumps({"url": URL, **profile})), (True, json.dumps({"apis": apis})),
    ])
    *_, result = await recover_current_page_cdp_apis(
        reader.collector, context_tab_id=TAB, referenced_tabs=[], allowed_origins=[ORIGIN], live_url=URL,
        trial_requested=False, allow_reload=True, merge_alignments=lambda items, _: items, reload_turn=reader.turn,
    )
    assert result is None and not reader.pin.called


@pytest.mark.parametrize("quota,used,expected", [(0, 0, 0), (1, 0, 1), (2, 0, 2), (2, 1, 1)])
async def test_conflicting_callers_share_rpa_parent_and_never_refund(reader, quota, used, expected):
    parent = RecoveryBudget(max_readonly_retries=quota)
    budget = RecoveryBudget(parent=parent)
    reader.turn.budget = reader.collector.recovery_budget = budget
    if used:
        child = budget.create_shared_child(max_model_calls=0, max_vision_calls=0, max_readonly_retries=2)
        assert child.acquire("readonly_retry", caller="automation")["granted"]
    reader.channel.prepare.side_effect = ValueError
    results = await asyncio.gather(*(
        safe_reload_current_page(reader.turn, replace(REQUEST, tab_id=tab))
        for tab in (TAB, TAB, OTHER, OTHER)
    ))
    assert all(item.state == "skipped" for item in results)
    assert len(reader.turn.attempts) == reader.channel.prepare.await_count == expected
    assert budget.used_readonly_retries == parent.used_readonly_retries == expected + used
    assert not reader.store.register.called and reader.channel.close.await_count == expected
    reader.collector.pending_effects.clear()
    await safe_reload_current_page(reader.turn, REQUEST)
    assert reader.channel.prepare.await_count == expected


@pytest.mark.parametrize("point", ["queue", "authorize", "prepare", "registered", "delivery"])
async def test_stale_waiter_cannot_borrow_a_new_turn(reader, point):
    def advance(*args):
        reader.turn.closed = True
        reader.collector.turn_id = "next"
        reader.collector.recovery_budget = RecoveryBudget()
        return [ORIGIN]

    if point == "queue":
        async with reader.collector.browser_read_lock:
            task = asyncio.create_task(safe_reload_current_page(reader.turn, REQUEST))
            await asyncio.sleep(0)
            advance()
        assert not (await task).can_reuse
    else:
        if point == "authorize":
            reader.collector.check_runtime_access.side_effect = advance
        if point == "prepare":
            reader.channel.prepare.side_effect = advance
        if point == "registered":
            reader.store.register.side_effect = advance
        if point == "delivery":
            reader.store.check_delivery.side_effect = advance
        with pytest.raises(WorkbenchError) as exc:
            await safe_reload_current_page(reader.turn, REQUEST)
        assert exc.value.code == "WORKBENCH_PERMISSION_CHANGED"
        if point == "delivery":
            assert reader.turn.stop_reason.reason == "delivery_failed"
    assert reader.channel.execute.await_count == int(point == "delivery")
    assert not reader.channel.deliver.called and reader.collector.recovery_budget.used_readonly_retries == 0
    if point == "registered":
        reader.store.cancelled_before_send.assert_called_once()


@pytest.mark.parametrize("timeout", [0, -1, None, True, float("inf"), float("nan"), 4.4])
async def test_invalid_or_floor_budget_never_prepares(reader, timeout):
    result = await safe_reload_current_page(reader.turn, REQUEST, timeout=timeout)
    assert result.state == "skipped" and not reader.pin.called and not reader.turn.attempts


@pytest.mark.parametrize("point", ["observe", "prepare", "close", "finish"])
async def test_repeated_cancel_and_suppressed_cancellation(reader, point):
    started = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()

    async def hang(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return True

    def wait(*args):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return True

    if point == "finish":
        reader.store.finish.side_effect = wait
    elif point == "close":
        async def close(*args):
            return await asyncio.to_thread(wait)
        reader.channel.close.side_effect = close
    else:
        getattr(reader.channel, point).side_effect = hang
    task = asyncio.create_task(safe_reload_current_page(reader.turn, REQUEST))
    await asyncio.wait_for(started.wait(), timeout=3)
    task.cancel()
    await asyncio.sleep(0)
    if point in {"close", "finish"}:
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done() and reader.collector.browser_read_lock.locked()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not reader.channel.deliver.called and not reader.collector.browser_read_lock.locked()
    assert reader.channel.close.await_count == int(point != "observe")
    assert reader.channel.execute.await_count == int(point in {"close", "finish"})


@pytest.mark.parametrize("point", ["queue", "observe", "prepare", "finish"])
async def test_deadlines_shrink_at_every_async_boundary(reader, point):
    now = [0.0]
    parent = RecoveryBudget(deadline_monotonic=8.0, clock_fn=lambda: now[0])
    reader.turn.budget = reader.collector.recovery_budget = RecoveryBudget(parent=parent)

    def consume(*args):
        now[0] = 8.0 if point == "finish" else 3.6
        return True

    if point == "queue":
        async with reader.collector.browser_read_lock:
            task = asyncio.create_task(safe_reload_current_page(reader.turn, REQUEST))
            await asyncio.sleep(0)
            consume()
        result = await task
    else:
        if point == "finish":
            reader.store.finish.side_effect = consume
        else:
            getattr(reader.channel, point).side_effect = consume
        result = await safe_reload_current_page(reader.turn, REQUEST)
    assert reader.channel.prepare.await_count == int(point in {"prepare", "finish"})
    assert reader.channel.execute.await_count == int(point == "finish")
    assert result.state == ("completed" if point == "finish" else "skipped")
    assert not reader.channel.deliver.called


async def test_rejected_preparations_are_bounded_even_under_a_larger_parent(reader):
    budget = RecoveryBudget(max_readonly_retries=20)
    reader.turn.budget = reader.collector.recovery_budget = budget
    tabs = [f"tab_{i:032x}" for i in range(17)]
    reader.turn.bindings = tuple(replace(reader.turn.bindings[0], tab_id=tab) for tab in tabs)
    reader.collector.read_target_tabs.update(dict.fromkeys(tabs, "fixture"))
    reader.channel.prepare.side_effect = ValueError
    for tab in tabs:
        result = await safe_reload_current_page(reader.turn, replace(REQUEST, tab_id=tab))
        assert result.state == "skipped"
    assert budget.used_readonly_retries == len(reader.turn.attempts) == reader.channel.prepare.await_count == 16
    assert not reader.store.register.called


async def test_prepare_lease_expires_before_registration(reader, monkeypatch):
    loop = asyncio.get_running_loop()
    original = loop.time
    offset = [0.0]
    monkeypatch.setattr(loop, "time", lambda: original() + offset[0])

    async def delayed(_):
        offset[0] = 5.1

    reader.channel.prepare.side_effect = delayed
    result = await safe_reload_current_page(reader.turn, REQUEST)
    assert result.state == "skipped" and not reader.store.register.called
    assert reader.channel.close.await_count == 1 and not reader.channel.execute.called


async def test_unreleased_preparation_stops_all_tabs_without_inventing_a_record(reader):
    reader.channel.prepare.side_effect = TimeoutError
    reader.channel.close.return_value = False
    result = await safe_reload_current_page(reader.turn, REQUEST)
    assert result.state == "unverified" and not reader.store.register.called
    assert await safe_reload_current_page(reader.turn, replace(REQUEST, tab_id=OTHER)) == result
    assert reader.channel.prepare.await_count == 1 and not reader.collector.pending_effects


async def test_waiter_arriving_during_close_does_not_report_premature_failure(reader):
    started, release = asyncio.Event(), asyncio.Event()

    async def closing(mode, budget_ms):
        started.set()
        await release.wait()
        return True

    reader.channel.close.side_effect = closing
    first = asyncio.create_task(safe_reload_current_page(reader.turn, REQUEST))
    await asyncio.wait_for(started.wait(), timeout=3)
    try:
        second = await asyncio.wait_for(safe_reload_current_page(reader.turn, REQUEST), timeout=1)
        assert second.state == "skipped" and not second.can_reuse and not second.operation_id
    finally:
        release.set()
        result = await first
    assert result.reason == "delivered"
    reader.channel.deliver.assert_awaited_once()


async def test_one_offline_consumer_and_monotone_budgets(reader):
    delivered = []

    async def take():
        assert not reader.collector.browser_read_lock.locked()
        reader.store.finish.assert_called_once()
        reader.store.check_delivery.assert_called_once()
        delivered.append(await safe_reload_current_page(reader.turn, REQUEST))

    reader.channel.deliver.side_effect = take
    first, second = await asyncio.gather(*(safe_reload_current_page(reader.turn, REQUEST) for _ in range(2)))
    assert first.reason == "delivered" and second.state == "skipped" and not second.can_reuse
    assert len(delivered) == 1 and delivered[0].state == "skipped"
    assert first.operation_id == reader.store.register.call_args.args[0].operation_id
    budgets = [getattr(reader.channel, step).call_args.args[-1] for step in ("prepare", "execute", "stage", "close")]
    assert budgets == sorted(budgets, reverse=True) and min(budgets) > 0


async def test_new_admissions_reset_only_the_turn_budget(tmp_path, monkeypatch):
    fixture = acceptance.runtime_fixture(tmp_path, monkeypatch)
    fixture.owner = "a" * 64
    execution = fixture.bridge.execution
    service = ReloadOperations(tmp_path / "workbench_sessions", ReloadPolicy(
        execution.owner, {"orders": "orders"}, lambda _: True, lambda _: False,
    ))
    service.initialize()
    execution.reload_operations = service
    turns = []
    original = fixture.bridge._make_reload_turn

    def factory(entry, session, path, store):
        turn = original(entry, session, path, store)
        turns.append(turn)
        return turn

    async def build(*, entry, agent, allowed_origins, collector):
        async def stream(inputs):
            budget = collector.recovery_budget
            assert budget is turns[-1].budget and budget.cancel_event is entry.active_cancel_event
            assert budget.remaining("readonly_retry") == 2
            for _ in range(2):
                assert budget.acquire("readonly_retry", caller="automation")["granted"]
            yield {"type": "answer", "payload": {"content": "Ready"}}
        return SimpleNamespace(stream=stream)

    monkeypatch.setattr(fixture.bridge, "_make_reload_turn", factory)
    monkeypatch.setattr(fixture.bridge, "_build_deep_agent", build)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url="http://localhost") as client:
        context = await acceptance.bind(client)
        for request_id in ("first-turn", "second-turn"):
            response = await client.post(acceptance.API + "/turn", json={
                **context, "turn_request_id": request_id, "user_prompt": "Hello",
            })
            assert "event: turn.done" in response.text, response.text[-600:]
    assert len(turns) == 2 and all(turn.closed for turn in turns)
    assert turns[0].collector is turns[1].collector and turns[0].budget is not turns[1].budget
    assert all(turn.budget.used_readonly_retries == 2 for turn in turns)
