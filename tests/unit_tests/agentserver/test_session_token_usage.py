from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from jiuwenswarm.server.runtime.session.session_token_usage import (
    SessionTokenUsageLedger,
    classify_usage_owner,
)


def test_session_token_usage_aggregates_two_categories_and_deduplicates_calls(tmp_path):
    ledger = SessionTokenUsageLedger(tmp_path, "sess_usage")
    ledger.record("call-main-1", "main", 100, 20)
    ledger.record("call-main-2", "main", 50, 10)
    ledger.record("call-other-1", "others", 80, 15)
    ledger.record("call-main-1", "others", 999, 999)
    duplicate = ledger.snapshot()

    assert duplicate == {
        "schema_version": 1,
        "revision": 3,
        "session_id": "sess_usage",
        "main": {
            "input_tokens": 150,
            "output_tokens": 30,
            "input_calls": 2,
            "output_calls": 2,
            "calls_total": 2,
        },
        "others": {
            "input_tokens": 80,
            "output_tokens": 15,
            "input_calls": 1,
            "output_calls": 1,
            "calls_total": 1,
        },
    }

    reopened = SessionTokenUsageLedger(tmp_path, "sess_usage")
    assert reopened.snapshot() == duplicate


def test_session_token_usage_keeps_missing_values_unknown(tmp_path):
    ledger = SessionTokenUsageLedger(tmp_path, "sess_usage")
    ledger.record("call-without-output", "main", 12, None)
    snapshot = ledger.snapshot()

    assert snapshot["main"] == {
        "input_tokens": 12,
        "output_tokens": None,
        "input_calls": 1,
        "output_calls": 0,
        "calls_total": 1,
    }
    assert snapshot["others"]["input_tokens"] == 0
    assert snapshot["others"]["output_tokens"] == 0


def test_snapshot_treats_an_existing_database_without_ledger_tables_as_empty(tmp_path):
    (tmp_path / "session_token_usage.sqlite3").touch()

    snapshot = SessionTokenUsageLedger(tmp_path, "sess_usage").snapshot()

    assert snapshot == {
        "schema_version": 1,
        "revision": 0,
        "session_id": "sess_usage",
        "main": {
            "input_tokens": None,
            "output_tokens": None,
            "input_calls": 0,
            "output_calls": 0,
            "calls_total": 0,
        },
        "others": {
            "input_tokens": None,
            "output_tokens": None,
            "input_calls": 0,
            "output_calls": 0,
            "calls_total": 0,
        },
    }


def test_concurrent_agents_do_not_lose_session_token_updates(tmp_path):
    ledger = SessionTokenUsageLedger(tmp_path, "sess_usage")

    def record(index):
        ledger.record(f"call-{index}", "others", index, index + 1)

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(record, range(1, 17)))

    snapshot = ledger.snapshot()
    assert snapshot["revision"] == 16
    assert snapshot["others"]["input_tokens"] == 136
    assert snapshot["others"]["output_tokens"] == 152
    assert snapshot["others"]["calls_total"] == 16


def test_usage_owner_groups_leader_as_main_and_team_or_nested_agents_as_others():
    assert classify_usage_owner({"role": "leader", "depth": 0}) == "main"
    assert classify_usage_owner({"role": "teammate", "depth": 0}) == "others"
    assert classify_usage_owner({"role": "leader", "depth": 2}) == "main"
    assert classify_usage_owner({"role": "leader", "delegation_id": "child-call"}) == "others"
    assert classify_usage_owner({"depth": 1, "parent_invocation_id": "parent"}) == "others"
    assert classify_usage_owner({"depth": 0, "agent_path": ["main"]}) == "main"


@pytest.mark.asyncio
@pytest.mark.parametrize("is_subagent, category", [(False, "main"), (True, "others")])
async def test_model_calls_without_usage_remain_in_incomplete_totals(tmp_path, monkeypatch, is_subagent, category):
    from jiuwenswarm.agents.harness.common.rails.session_token_usage_rail import record_model_token_usage
    from jiuwenswarm.server.runtime.session import lifecycle, session_history

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path)
    ctx = SimpleNamespace(
        extra={},
        inputs=SimpleNamespace(
            context_usage_request_id="unreported-call",
            context_usage_attribution={"product_session_id": "sess_usage"},
            response=SimpleNamespace(usage_metadata=None),
        ),
    )
    await record_model_token_usage(ctx, is_subagent=is_subagent)
    await record_model_token_usage(ctx, is_subagent=is_subagent)
    ledger = SessionTokenUsageLedger(tmp_path / "sess_usage", "sess_usage")
    assert ledger.snapshot()[category] == {
        "input_tokens": None,
        "output_tokens": None,
        "input_calls": 0,
        "output_calls": 0,
        "calls_total": 1,
    }

    ctx.inputs.context_usage_request_id = "reported-call"
    ctx.inputs.response.usage_metadata = {"input_tokens": 100, "output_tokens": 20}
    await record_model_token_usage(ctx, is_subagent=is_subagent)
    snapshot = ledger.snapshot()
    assert snapshot["revision"] == 2
    assert snapshot[category] == {
        "input_tokens": 100,
        "output_tokens": 20,
        "input_calls": 1,
        "output_calls": 1,
        "calls_total": 2,
    }


@pytest.mark.asyncio
async def test_model_call_without_response_does_not_create_usage_ledger(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.rails.session_token_usage_rail import record_model_token_usage
    from jiuwenswarm.server.runtime.session import lifecycle, session_history

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path)
    ctx = SimpleNamespace(
        extra={},
        inputs=SimpleNamespace(
            context_usage_request_id="failed-call",
            context_usage_attribution={"product_session_id": "sess_usage"},
            response=None,
        ),
    )
    await record_model_token_usage(ctx)
    assert not (tmp_path / "sess_usage" / "session_token_usage.sqlite3").exists()


@pytest.mark.asyncio
async def test_model_usage_uses_agent_build_context_session_id(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.rails.session_token_usage_rail import record_model_token_usage
    from jiuwenswarm.server.runtime.session import lifecycle, session_history

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path)
    ctx = SimpleNamespace(
        agent=SimpleNamespace(_build_context=SimpleNamespace(session_id="sess_usage", role="leader")),
        extra={},
        inputs=SimpleNamespace(
            context_usage_request_id="build-context-call",
            context_usage_attribution={},
            conversation_id=None,
            response=SimpleNamespace(usage_metadata={"input_tokens": 10, "output_tokens": 2}),
        ),
    )

    await record_model_token_usage(ctx)

    assert SessionTokenUsageLedger(tmp_path / "sess_usage", "sess_usage").snapshot()["revision"] == 1


@pytest.mark.parametrize("mode", ["WAL", "DELETE"])
def test_usage_journal_preserves_totals_on_reopen(tmp_path, mode):
    import sqlite3
    ledger = SessionTokenUsageLedger(tmp_path, "session", journal_mode=mode)
    ledger.record("call", "main", 11, 3)
    assert SessionTokenUsageLedger(tmp_path, "session", journal_mode=mode).snapshot()["main"]["input_tokens"] == 11
    with sqlite3.connect(tmp_path / "session_token_usage.sqlite3") as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].upper() == mode


def test_usage_snapshot_converts_existing_wal_without_losing_totals(tmp_path):
    import sqlite3
    SessionTokenUsageLedger(tmp_path, "session").record("call", "others", 9, 2)
    assert SessionTokenUsageLedger(tmp_path, "session", journal_mode="DELETE").snapshot()["others"]["input_tokens"] == 9
    with sqlite3.connect(tmp_path / "session_token_usage.sqlite3") as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_public_usage_read_and_write_follow_workspace_journal(tmp_path, monkeypatch):
    import sqlite3
    from jiuwenswarm.server.runtime.session import session_token_usage as usage, session_history, lifecycle
    monkeypatch.setattr(usage, "get_config", lambda: {"workspace_sqlite": {"journal_mode": "DELETE"}})
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path)
    usage.record_session_token_usage(session_id="session", request_id="call", attribution=None, input_tokens=7, output_tokens=2)
    assert usage.get_session_token_usage("session")["main"]["input_tokens"] == 7
    with sqlite3.connect(tmp_path / "session" / "session_token_usage.sqlite3") as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_ledger_recovers_if_database_replaced_or_tables_dropped_after_init_cache(tmp_path):
    from contextlib import closing
    import sqlite3

    ledger = SessionTokenUsageLedger(tmp_path, "sess_recreate")
    ledger.record("call-1", "main", 10, 2)
    db_path = tmp_path / "session_token_usage.sqlite3"
    assert ledger.snapshot()["revision"] == 1

    # Drop tables in-place (same inode) to verify OperationalError self-healing.
    with closing(sqlite3.connect(db_path)) as conn:
        with conn:
            conn.execute("DROP TABLE usage_events")
            conn.execute("DROP TABLE usage_state")
    ledger.record("call-2", "main", 25, 5)
    snap = ledger.snapshot()
    assert snap["revision"] == 1
    assert snap["main"]["input_tokens"] == 25
    assert snap["main"]["output_tokens"] == 5

    # Delete and recreate file completely.
    db_path.unlink()
    ledger.record("call-3", "others", 40, 8)
    snap2 = ledger.snapshot()
    assert snap2["revision"] == 1
    assert snap2["others"]["input_tokens"] == 40


def test_enqueue_background_writes_preserve_read_after_write_consistency_and_contextvars(
    tmp_path, monkeypatch,
):
    import contextvars
    from jiuwenswarm.server.runtime.session import session_token_usage as usage, session_history, lifecycle

    tenant_var: contextvars.ContextVar[str] = contextvars.ContextVar("test_tenant", default="default")
    observed_tenants: list[str] = []
    orig_resolved = usage._record_session_token_usage_resolved

    def _spy_resolved(**kwargs):
        observed_tenants.append(tenant_var.get())
        return orig_resolved(**kwargs)

    monkeypatch.setattr(usage, "_record_session_token_usage_resolved", _spy_resolved)
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path)

    token = tenant_var.set("tenant_alpha")
    try:
        for i in range(1, 21):
            usage.enqueue_session_token_usage(
                session_id="sess_async",
                request_id=f"req-{i}",
                attribution={"role": "leader"},
                input_tokens=10,
                output_tokens=2,
            )
    finally:
        tenant_var.reset(token)

    # Immediate read must auto-flush and see all 20 writes with tenant ContextVar preserved.
    snap = usage.get_session_token_usage("sess_async")
    assert snap["revision"] == 20
    assert snap["main"]["input_tokens"] == 200
    assert snap["main"]["output_tokens"] == 40
    assert observed_tenants == ["tenant_alpha"] * 20


def test_enqueue_backpressure_falls_back_to_sync_without_losing_records(tmp_path, monkeypatch):
    import threading
    from jiuwenswarm.server.runtime.session import session_token_usage as usage, session_history, lifecycle

    gate = threading.Event()
    entered = threading.Event()
    orig_resolved = usage._record_session_token_usage_resolved

    def _blocking_resolved(**kwargs):
        if kwargs["request_id"] == "req-0":
            entered.set()
            gate.wait(timeout=5.0)
        return orig_resolved(**kwargs)

    tiny_writer = usage._SessionTokenUsageWriteQueue(max_size=1)
    monkeypatch.setattr(usage, "_TOKEN_USAGE_WRITER", tiny_writer)
    monkeypatch.setattr(usage, "_record_session_token_usage_resolved", _blocking_resolved)
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path)

    try:
        usage.enqueue_session_token_usage(
            session_id="sess_bp", request_id="req-0", attribution=None, input_tokens=1, output_tokens=1,
        )
        assert entered.wait(timeout=2.0)
        # Queue capacity=1: req-1 fills queue, req-2 triggers sync backpressure fallback.
        usage.enqueue_session_token_usage(
            session_id="sess_bp", request_id="req-1", attribution=None, input_tokens=2, output_tokens=2,
        )
        usage.enqueue_session_token_usage(
            session_id="sess_bp", request_id="req-2", attribution=None, input_tokens=3, output_tokens=3,
        )
    finally:
        gate.set()

    snap = usage.get_session_token_usage("sess_bp")
    assert snap["revision"] == 3
    assert snap["main"]["input_tokens"] == 6
    assert snap["main"]["output_tokens"] == 6


def test_background_write_failure_does_not_deadlock_flush_or_subsequent_writes(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.session import session_token_usage as usage, session_history, lifecycle

    orig_resolved = usage._record_session_token_usage_resolved

    def _flaky_resolved(**kwargs):
        if kwargs["request_id"] == "bad-call":
            raise RuntimeError("simulated disk error")
        return orig_resolved(**kwargs)

    monkeypatch.setattr(usage, "_record_session_token_usage_resolved", _flaky_resolved)
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path)

    usage.enqueue_session_token_usage(
        session_id="sess_err", request_id="bad-call", attribution=None, input_tokens=99, output_tokens=99,
    )
    usage.enqueue_session_token_usage(
        session_id="sess_err", request_id="good-call", attribution=None, input_tokens=15, output_tokens=5,
    )

    assert usage.flush_session_token_usage("sess_err", timeout=5.0) is True
    snap = usage.get_session_token_usage("sess_err")
    assert snap["revision"] == 1
    assert snap["main"]["input_tokens"] == 15
    assert snap["main"]["output_tokens"] == 5


def test_enqueue_rejects_blank_request_id_synchronously(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.session import session_token_usage as usage, session_history, lifecycle

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path)

    with pytest.raises(ValueError, match="request_id is required"):
        usage.enqueue_session_token_usage(
            session_id="sess_blank",
            request_id="   ",
            attribution=None,
            input_tokens=1,
            output_tokens=1,
        )


@pytest.mark.asyncio
async def test_rails_after_invoke_and_flush_pending_writes_drain_queued_usage(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.rails.session_token_usage_rail import SessionTokenUsageRail
    from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
    from jiuwenswarm.server.runtime.session import session_token_usage as usage, session_history, lifecycle
    from openjiuwen.core.single_agent.rail.base import InvokeInputs

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path)

    # 1. Subagent SessionTokenUsageRail flushes mapped product session on after_invoke.
    sub_rail = SessionTokenUsageRail()
    sub_rail.session_products["sub-exec-1"] = "sess_rail_flush"
    sub_model_ctx = SimpleNamespace(
        extra={},
        session=SimpleNamespace(get_session_id=lambda: "sub-exec-1"),
        inputs=SimpleNamespace(
            context_usage_request_id="sub-req-1",
            context_usage_attribution={
                "execution_session_id": "sub-exec-1",
                "invocation_id": "inv-1",
                "product_session_id": "sess_rail_flush",
            },
            response=SimpleNamespace(usage_metadata={"input_tokens": 12, "output_tokens": 3}),
        ),
    )
    await sub_rail.after_model_call(sub_model_ctx)
    await sub_rail.after_invoke(
        SimpleNamespace(inputs=SimpleNamespace(conversation_id="sub-exec-1"))
    )
    assert usage._TOKEN_USAGE_WRITER.pending_count("sess_rail_flush") == 0

    # 2. Main JiuSwarmStreamEventRail flushes pending writes on after_invoke.
    usage.enqueue_session_token_usage(
        session_id="sess_rail_flush",
        request_id="main-req-1",
        attribution={"role": "leader"},
        input_tokens=30,
        output_tokens=7,
    )
    stream_rail = JiuSwarmStreamEventRail()
    stream_rail._deep_agent = SimpleNamespace(_build_context=SimpleNamespace(session_id="sess_rail_flush"))
    invoke_ctx = SimpleNamespace(
        extra={},
        session=SimpleNamespace(get_session_id=lambda: "sess_rail_flush"),
        inputs=InvokeInputs(conversation_id="sess_rail_flush", query="hi", result=None),
    )
    await stream_rail.after_invoke(invoke_ctx)
    assert usage._TOKEN_USAGE_WRITER.pending_count("sess_rail_flush") == 0

    # 3. Global flush_pending_writes drains all sessions.
    usage.enqueue_session_token_usage(
        session_id="sess_rail_flush",
        request_id="main-req-2",
        attribution={"role": "leader"},
        input_tokens=5,
        output_tokens=1,
    )
    assert usage.flush_pending_writes(timeout=5.0) is True
    assert usage._TOKEN_USAGE_WRITER.pending_count() == 0
    snap = usage.get_session_token_usage("sess_rail_flush")
    assert snap["revision"] == 3
    assert snap["main"]["input_tokens"] == 35
    assert snap["others"]["input_tokens"] == 12
