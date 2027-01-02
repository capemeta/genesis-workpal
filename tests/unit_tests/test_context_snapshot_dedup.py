"""Unit tests for context snapshot hint fsync deduplication and rail save skipping."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen.core.context_engine import ContextEngine
from openjiuwen.core.foundation.llm import AssistantMessage, ToolMessage, UserMessage

from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.server.runtime.session import context_snapshot as snapshots
from jiuwenswarm.server.runtime.session import history_artifacts as artifacts
from jiuwenswarm.server.runtime.session import lifecycle as lc
from jiuwenswarm.server.runtime.session import session_history as history


class _Session:
    def __init__(self, sid: str) -> None:
        self.sid = sid
        self.values: dict = {}
        self.disk: dict = {}
        self.stream_events: list = []

    def get_session_id(self) -> str:
        return self.sid

    def get_agent_id(self) -> str:
        return "test-agent"

    def get_state(self, key: str):
        return self.values.get(key)

    def update_state(self, value: dict) -> None:
        self.values.update(value)

    async def commit(self) -> None:
        self.disk = copy.deepcopy(self.values)

    async def write_stream(self, item) -> None:
        self.stream_events.append(item)


@pytest.fixture
def stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sessions = tmp_path / "sessions"
    for module in (lc, history, artifacts, snapshots):
        monkeypatch.setattr(module, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(lc, "get_agent_root_dir", lambda: tmp_path)
    sid = "dedup-snapshot-test"
    lc.claim_runtime(sid)
    path = history.get_write_history_path(sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"role": "user", "request_id": "r1", "channel_id": "web", "content": "hi"}) + "\n",
        encoding="utf-8",
    )
    return SimpleNamespace(sid=sid, path=path, session=_Session(sid))


@pytest.mark.asyncio
async def test_snapshot_skips_redundant_hint_fsync_once_hint_exists(
    stored,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fsync_calls = 0
    real_fsync = snapshots.os.fsync

    def counting_fsync(fd: int) -> None:
        nonlocal fsync_calls
        fsync_calls += 1
        real_fsync(fd)

    monkeypatch.setattr(snapshots.os, "fsync", counting_fsync)
    monkeypatch.setattr(lc.os, "fsync", counting_fsync)

    engine = ContextEngine()
    await engine.create_context(session=stored.session, history_messages=[UserMessage(content="turn 1")])

    # First save: snapshot file + checkpoint-hint.json = 2 fsyncs.
    assert await snapshots.save_context_snapshot(
        context_engine=engine, session=stored.session, consumed_request_ids={"r1"}
    )
    assert snapshots.has_snapshot_hint(stored.sid)
    assert fsync_calls == 2

    # Second save with new message: hint already exists -> only 1 fsync for snapshot file.
    fsync_calls = 0
    engine.get_context(session_id=stored.sid).set_messages(
        [UserMessage(content="turn 1"), AssistantMessage(content="reply 1")]
    )
    assert await snapshots.save_context_snapshot(
        context_engine=engine, session=stored.session, consumed_request_ids={"r1"}
    )
    assert snapshots.has_snapshot_hint(stored.sid)
    assert fsync_calls == 1

    # After invalidating the hint, next save restores checkpoint-hint.json (2 fsyncs).
    snapshots.invalidate_snapshot_hint(stored.sid)
    assert not snapshots.has_snapshot_hint(stored.sid)
    fsync_calls = 0
    engine.get_context(session_id=stored.sid).set_messages(
        [UserMessage(content="turn 1"), AssistantMessage(content="reply 2")]
    )
    assert await snapshots.save_context_snapshot(
        context_engine=engine, session=stored.session, consumed_request_ids={"r1"}
    )
    assert snapshots.has_snapshot_hint(stored.sid)
    assert fsync_calls == 2


@pytest.mark.asyncio
async def test_stream_event_rail_skips_redundant_before_model_call_save_only_when_unchanged(
    stored,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = ContextEngine()
    await engine.create_context(session=stored.session, history_messages=[UserMessage(content="turn 1")])

    rail = JiuSwarmStreamEventRail()
    deep_agent = SimpleNamespace(
        react_agent=SimpleNamespace(context_engine=engine),
        system_prompt_builder=SimpleNamespace(language="en"),
    )
    rail.init(deep_agent)
    rail._main_sessions[stored.sid] = stored.session

    save_calls = 0
    real_save = snapshots.save_context_snapshot

    async def counting_save(**kwargs):
        nonlocal save_calls
        save_calls += 1
        return await real_save(**kwargs)

    monkeypatch.setattr(snapshots, "save_context_snapshot", counting_save)

    ctx = SimpleNamespace(
        session=stored.session,
        context=engine.get_context(session_id=stored.sid),
        inputs=SimpleNamespace(tools=[]),
        extra={rail._SID_KEY: stored.sid},
    )

    # First before_model_call in an invoke must save.
    await rail.before_model_call(ctx)
    assert save_calls == 1

    # Simulated tool completion -> after_react_iteration saves.
    ctx.context.set_messages([
        UserMessage(content="turn 1"),
        AssistantMessage(
            content="",
            tool_calls=[{"id": "tc1", "type": "function", "name": "bash", "arguments": "{}"}],
        ),
        ToolMessage(content="ok", tool_call_id="tc1"),
    ])
    await rail.after_react_iteration(ctx)
    assert save_calls == 2

    # Immediate next before_model_call with identical context skips redundant save.
    await rail.before_model_call(ctx)
    assert save_calls == 2

    # If context mutates (e.g., new queued user message or compaction), before_model_call MUST save.
    ctx.context.set_messages([
        *ctx.context.get_messages(),
        UserMessage(content="queued follow-up"),
    ])
    await rail.before_model_call(ctx)
    assert save_calls == 3

    # After reset_for_new_task, next before_model_call must save even with unchanged context.
    rail.reset_for_new_task(stored.sid)
    rail._main_sessions[stored.sid] = stored.session
    await rail.before_model_call(ctx)
    assert save_calls == 4

    # In-place equal-length content mutation must invalidate the stamp and force a save.
    msgs = ctx.context.get_messages()
    msgs[0].content = "TURN 1"
    await rail.before_model_call(ctx)
    assert save_calls == 5

    # External hint invalidation must also prevent skipping.
    snapshots.invalidate_snapshot_hint(stored.sid)
    await rail.before_model_call(ctx)
    assert save_calls == 6

    # Concurrent unrelated session in the same ContextEngine pool must NOT disable skip.
    other_session = _Session("other-concurrent-session")
    await engine.create_context(session=other_session, history_messages=[UserMessage(content="other")])
    await rail.before_model_call(ctx)
    assert save_calls == 6

    # A second context belonging to the SAME session must fail safe and save.
    await engine.create_context(
        session=stored.session,
        context_id="sub_context_id",
    )
    await rail.before_model_call(ctx)
    assert save_calls == 7
