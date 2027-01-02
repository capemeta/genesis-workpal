"""Isolated WorkPal reload protocol tests using real MCP stdio and a synthetic host."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool
from jiuwenswarm.genesis_workbench.recovery_policy import RecoveryBudget
from jiuwenswarm.genesis_workbench.runtime_bridge import _INTERNAL_BROWSER_TOOLS
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector
from tests.unit_tests.genesis_workbench.reload_stdio_probe import ORIGIN, OTHER, TAB, TurnProbe

pytestmark = pytest.mark.asyncio

HOST = Path(__file__).with_name("reload_stdio_host.py")
PREPARE = "workbench_prepare_reload"
EXECUTE = "workbench_reload_current_page"
CLOSE = "workbench_close_reload"
PROFILE = "workbench_page_profile"
APIS = "workbench_list_apis"


def host_args(path: Path, case: str) -> list[str]:
    return ["-I", "-S", str(HOST), str(path / "trace"), case]


def events(path: Path) -> list[str]:
    return [json.loads(line)["event"] for line in (path / "trace").read_text(encoding="utf-8").splitlines()]


@asynccontextmanager
async def connection(path: Path, case: str):
    params = StdioServerParameters(command=sys.executable, args=host_args(path, case))
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        async with asyncio.timeout(10):
            await session.initialize()
        yield session


def turn(path: Path) -> WorkbenchTurnEventCollector:
    return WorkbenchTurnEventCollector(
        path, "fixture", "Fixture", "guided_auto", context_tab_id=TAB, turn_id="turn",
        owner_key="a" * 64, read_target_tabs={TAB: "fixture"}, read_targets={"fixture": [ORIGIN]},
        check_runtime_access=AsyncMock(return_value=[ORIGIN]), runtime_permissions=frozenset({"navigate", "read_api_data"}),
    )


async def test_compare_public_clients(tmp_path: Path) -> None:
    from openjiuwen.core.foundation.tool import McpServerConfig
    from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient

    config = McpServerConfig(
        server_name="fixture", server_path=sys.executable, client_type="stdio",
        params={"command": sys.executable, "args": host_args(tmp_path, "projection")},
    )
    client = BrowserMoveStdioClient(config)
    try:
        assert await client.connect(timeout=8)
        assert PROFILE in {card.name for card in await client.list_tools(timeout=5)}
        projected = await client.call_tool(PROFILE, {}, timeout=5)
    finally:
        await client.disconnect(timeout=5)
    # Detect a future upstream contract change so the local adapter can be reconsidered.
    assert projected == "display only"
    assert events(tmp_path) == ["initialize", "tools/list", PROFILE]
    async with connection(tmp_path, "projection") as session:
        await session.list_tools()
        original = await session.call_tool(PROFILE, {})
    assert original.content[0].text == projected
    assert original.structuredContent["documentGeneration"] == 7
    assert events(tmp_path) == ["initialize", "tools/list", PROFILE] * 2


@pytest.mark.parametrize("name", [PREPARE, EXECUTE, CLOSE])
async def test_no_generic_path_for_reload_controls(tmp_path: Path, name: str) -> None:
    assert name in _INTERNAL_BROWSER_TOOLS
    collector = turn(tmp_path)
    client = AsyncMock()
    pool = WorkbenchBrowserPool(client, collector, lambda *_: pytest.fail("unexpected secondary"))
    for tab in (TAB, OTHER):
        result = await pool.call_tool(name, {"tab_id": tab})
        assert not result.success and "READ_ONLY_POLICY_BLOCKED" in result.error
        async with collector.browser_read_lock:
            ok, error = await pool.read_tab_unlocked(tab, name, {})
        assert not ok and "READ_ONLY_POLICY_BLOCKED" in error
    client.call_tool.assert_not_awaited()


@pytest.mark.parametrize("case", [
    "success", "empty", "blocked", "skipped", "wrong_id", "bool_seq", "old_obs", "wrong_doc", "scope",
    "unsafe", "conflict", "pending", "legacy_close", "false_zero", "text", "ambiguous", "error", "coerce",
    "disconnect",
])
async def test_execution_and_release_are_both_required(tmp_path: Path, case: str) -> None:
    async with connection(tmp_path, case) as session:
        probe = TurnProbe(turn(tmp_path), {TAB: session})
        result = await probe.run(TAB)
        replay = await probe.run(TAB)
    expected = {"success": "completed", "empty": "completed", "blocked": "blocked", "skipped": "skipped"}
    assert result == expected.get(case, "unverified")
    assert replay == ("unverified" if result == "unverified" else "skipped")
    assert bool(probe.pending) == (result == "unverified")
    calls = ["initialize", "tools/list", PROFILE, APIS, PREPARE, EXECUTE]
    assert events(tmp_path) == (calls if case == "disconnect" else [*calls, CLOSE])
    assert probe.collector.recovery_budget.used_readonly_retries == 1
    controls = [json.loads(line) for line in (tmp_path / "trace").read_text().splitlines()][4:]
    budgets = [entry["budget"] for entry in controls]
    assert budgets == sorted(budgets, reverse=True) and 0 < min(budgets) <= max(budgets) <= 25000
    if case != "disconnect":
        expected_mode = "close" if case in expected or case in {"legacy_close", "pending", "false_zero"} else "stop"
        assert controls[-1]["mode"] == expected_mode


@pytest.mark.parametrize("case", [
    "missing_" + name for name in (PROFILE, APIS, PREPARE, EXECUTE, CLOSE)
] + ["optional", "duplicate", "partial", "type", "old", "drift", "query", "warm", "truncated", "unpaired", "no_stop"])
async def test_no_reservation_without_capability_and_matching_cold_pair(tmp_path: Path, case: str) -> None:
    async with connection(tmp_path, case) as session:
        probe = TurnProbe(turn(tmp_path), {TAB: session})
        result = await probe.run(TAB)
    assert result == "skipped" and not probe.pending and not probe.attempted
    observations = {"warm": [PROFILE], "truncated": [PROFILE], "drift": [PROFILE, APIS], "query": [PROFILE, APIS]}
    assert events(tmp_path) == ["initialize", "tools/list", *observations.get(case, [])]
    assert probe.collector.recovery_budget.used_readonly_retries == 0


@pytest.mark.parametrize("case", ["bad_prepare", "refuse", "revoked", "replaced", "expired"])
async def test_preparation_failure_consumes_attempt_but_never_dispatches(tmp_path: Path, case: str) -> None:
    async with connection(tmp_path, case) as session:
        collector = turn(tmp_path)
        probe = TurnProbe(collector, {TAB: session})

        async def check() -> list[str]:
            if PREPARE in events(tmp_path):
                if case == "revoked":
                    collector.runtime_permissions = frozenset()
                if case == "replaced":
                    probe.slots.clear()
            return [ORIGIN]

        collector.check_runtime_access = check
        result = await probe.run(TAB)
        probe.slots[TAB] = session
        replay = await probe.run(TAB)
    assert result == replay == "skipped" and not probe.pending
    calls = ["initialize", "tools/list", PROFILE, APIS, PREPARE]
    assert events(tmp_path) == [*calls, CLOSE]
    assert collector.recovery_budget.used_readonly_retries == 1


async def test_no_budget_or_time_to_dispatch(tmp_path: Path) -> None:
    async with connection(tmp_path, "success") as session:
        collector = turn(tmp_path)
        probe = TurnProbe(collector, {TAB: session})
        async with collector.browser_read_lock:
            assert await probe.run(TAB, timeout=0.01) == "skipped"
        assert await probe.run(TAB, timeout=1) == "skipped"
        collector.recovery_budget = RecoveryBudget(parent=RecoveryBudget(max_readonly_retries=0))
        assert await probe.run(TAB) == "skipped"
    assert not probe.attempted
    assert events(tmp_path) == ["initialize"]


@pytest.mark.parametrize("case", ["hang", "hang_close", "cancel_bad_close"])
async def test_cancel_in_flight_keeps_uncertainty_and_releases_lock(tmp_path: Path, case: str) -> None:
    async with connection(tmp_path, case) as session:
        probe = TurnProbe(turn(tmp_path), {TAB: session})
        task = asyncio.create_task(probe.run(TAB))
        async with asyncio.timeout(6):
            while (CLOSE if case == "hang_close" else EXECUTE) not in events(tmp_path):
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert probe.pending[TAB] and not probe.collector.browser_read_lock.locked()
    assert events(tmp_path) == ["initialize", "tools/list", PROFILE, APIS, PREPARE, EXECUTE, CLOSE]


async def test_execution_timeout_stops_once_without_reconnect(tmp_path: Path) -> None:
    async with connection(tmp_path, "hang") as session:
        probe = TurnProbe(turn(tmp_path), {TAB: session})
        result = await probe.run(TAB, timeout=5.5)
    assert result == "unverified" and probe.pending
    assert events(tmp_path) == ["initialize", "tools/list", PROFILE, APIS, PREPARE, EXECUTE, CLOSE]
    wire = [json.loads(line) for line in (tmp_path / "trace").read_text().splitlines()]
    assert wire[-1]["mode"] == "stop"
    assert 0 < wire[-1]["budget"] <= 2000


async def test_authority_changes_after_execution_cannot_deliver(tmp_path: Path) -> None:
    async with connection(tmp_path, "success") as session:
        collector = turn(tmp_path)
        probe = TurnProbe(collector, {TAB: session})

        async def check() -> list[str]:
            if CLOSE in events(tmp_path):
                collector.turn_id = "replacement"
            return [ORIGIN]

        collector.check_runtime_access = check
        result = await probe.run(TAB)
    assert result == "unverified" and probe.pending
    assert events(tmp_path) == ["initialize", "tools/list", PROFILE, APIS, PREPARE, EXECUTE, CLOSE]


async def test_slot_alias_and_unbound_target_cannot_borrow_primary(tmp_path: Path) -> None:
    async with connection(tmp_path, "success") as session:
        collector = turn(tmp_path)
        probe = TurnProbe(collector, {TAB: session, "alias": session})
        assert await probe.run(TAB) == "skipped"
        del probe.slots[TAB]
        assert await probe.run("alias") == "skipped"
    assert not probe.attempted and events(tmp_path) == ["initialize"]


async def test_shared_budget_across_distinct_target_connections(tmp_path: Path) -> None:
    other = tmp_path / OTHER
    other.mkdir()
    async with connection(tmp_path, "success") as primary, connection(other, "success") as secondary:
        collector = turn(tmp_path)
        collector.read_target_tabs = {TAB: "fixture", OTHER: "fixture"}
        parent = RecoveryBudget(max_readonly_retries=1)
        collector.recovery_budget = RecoveryBudget(parent=parent)
        probe = TurnProbe(collector, {TAB: primary, OTHER: secondary})
        results = await asyncio.gather(probe.run(TAB), probe.run(OTHER))
    assert sorted(results) == ["completed", "skipped"]
    assert parent.used_readonly_retries == collector.recovery_budget.used_readonly_retries == 1
    assert (events(tmp_path) + events(other)).count(EXECUTE) == 1
    assert events(tmp_path).count("initialize") == events(other).count("initialize") == 1


async def test_ordinary_secondary_cold_projection_cannot_mask_private_pair_drift(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_workbench.live_source_hydration import recover_current_page_cdp_apis

    collector = turn(tmp_path)
    collector.read_target_tabs[OTHER] = "fixture"
    collector.read_registered_browser = AsyncMock(side_effect=AssertionError("primary must not be used"))
    collector.read_secondary_browser = AsyncMock(return_value=(True, json.dumps({"url": ORIGIN + "/list", "apis": []})))
    async with connection(tmp_path, "drift") as session:
        probe = TurnProbe(collector, {OTHER: session})
        *old, result = await recover_current_page_cdp_apis(
            collector, context_tab_id=TAB, target_tab_id=OTHER, referenced_tabs=[{"tab_id": OTHER}],
            allowed_origins=[ORIGIN], live_url=ORIGIN + "/list", trial_requested=False, allow_reload=True,
            merge_alignments=lambda current, _: current, reload_turn=probe.turn,
        )
    assert not any(old) and result.state == "skipped" and not result.can_reuse
    assert not collector.read_registered_browser.called and not probe.attempted
    assert [call.args[:2] for call in collector.read_secondary_browser.await_args_list] == [(OTHER, PROFILE), (OTHER, APIS)]
    assert events(tmp_path) == ["initialize", "tools/list", PROFILE, APIS]
    assert collector.recovery_budget.used_readonly_retries == 0


async def test_three_recovery_paths_contend_for_one_target(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_workbench.live_source_hydration import (
        hydrate_page_tap_api_sources, recover_current_page_cdp_apis,
    )
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    tab = "tab_" + "a" * 32
    origin = "https://fixture.invalid"
    prompt = "统计订单数"
    intent = TaskIntent.parse(prompt, {
        "route": "data", "full_scope": True,
        "sources": [{"kind": "api", "tab_id": tab, "req_id": "api-9", "items_path": "rows", "all_pages": True}],
        "goals": [{"quote": prompt, "kind": "metric", "metric": {"metric": "count"}}],
    })
    choices = [{"tab_id": tab, "reqId": "api-9", "source": "page_tap", "urlPath": "/rows", "itemsPath": "rows"}]
    collector = turn(tmp_path)
    collector.context_tab_id = tab

    async def cold_read(tool: str, args: dict) -> tuple[bool, str]:
        assert tool in {PROFILE, APIS}
        return True, json.dumps({"apis": [], "url": origin + "/list"})

    async with connection(tmp_path, "refuse") as session:
        probe = TurnProbe(collector, {tab: session})
        collector.read_registered_browser = cold_read
        async with asyncio.timeout(12):
            direct, recovery, hydration = await asyncio.gather(
                probe.run(tab),
                recover_current_page_cdp_apis(
                    collector, context_tab_id=tab, referenced_tabs=[], allowed_origins={origin},
                    live_url=origin + "/list", trial_requested=False, allow_reload=True,
                    merge_alignments=lambda current, _: current, reload_turn=probe.turn,
                ),
                hydrate_page_tap_api_sources(
                    intent, choices, collector, context_tab_id=tab, allowed_origins={origin},
                    live_url=origin + "/list", trial_requested=False, allow_reload=True, reload_turn=probe.turn,
                ),
            )
    assert direct == "skipped" and recovery[-1].state == "skipped"
    assert hydration[-1] is None or not hydration[-1].can_reuse
    assert events(tmp_path) == ["initialize", "tools/list", PROFILE, APIS, PREPARE, CLOSE]
    assert collector.recovery_budget.used_readonly_retries == 1


