"""Unit tests for Workbench diagnostic logging, early-error ID propagation, and inspect_session.py."""

from __future__ import annotations

import importlib.util
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.runtime_bridge import (
    WorkbenchRuntimeBridge,
    _sanitize_diag_text,
)
from jiuwenswarm.genesis_workbench.runtime_execution import ExecutionSession


def _load_inspect_module():
    script_path = (
        Path(__file__).resolve().parents[3]
        / ".agents"
        / "skills"
        / "jw-session-debug"
        / "scripts"
        / "inspect_session.py"
    )
    spec = importlib.util.spec_from_file_location("inspect_session", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_sse_frames(frames: list[str]) -> list[tuple[str, dict[str, Any]]]:
    parsed: list[tuple[str, dict[str, Any]]] = []
    for raw in frames:
        event = ""
        data: dict[str, Any] = {}
        for line in raw.splitlines():
            if line.startswith("event: "):
                event = line[7:].strip()
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if event:
            parsed.append((event, data))
    return parsed


def test_sanitize_diag_text_redacts_secrets_paths_and_truncates() -> None:
    raw = (
        "Auth failed: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig "
        "cookie=sid_123456789 api_key='sk-secret-999' "
        r"at C:\Users\alice\secret\file.py and /home/alice/.env"
        "\nsecond line"
    )
    cleaned = _sanitize_diag_text(raw, max_len=240)
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "sid_123456789" not in cleaned
    assert "sk-secret-999" not in cleaned
    assert r"C:\Users\alice" not in cleaned
    assert "/home/alice" not in cleaned
    assert "REDACTED" in cleaned
    assert "[REDACTED]" not in cleaned
    assert "[PATH]" in cleaned
    assert "\n" not in cleaned

    truncated = _sanitize_diag_text("x" * 300, max_len=40)
    assert len(truncated) == 40
    assert truncated.endswith("...")


@pytest.mark.asyncio
async def test_early_preflight_error_includes_diag_ids_and_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    bridge = WorkbenchRuntimeBridge()

    with caplog.at_level(logging.INFO, logger=runtime_bridge.logger.name):
        frames = [
            frame
            async for frame in bridge.stream_turn({
                "wb_session_id": "wb_early_test_01",
                "turn_request_id": "u-1700000000-abcd",
                "app_id": "demo-app",
                "user_prompt": "",
            })
        ]

    events = _parse_sse_frames(frames)
    assert len(events) == 1
    ev_type, ev_data = events[0]
    assert ev_type == "turn.error"
    assert ev_data["code"] == "EMPTY_PROMPT"
    assert ev_data["wb_session_id"] == "wb_early_test_01"
    assert ev_data["turn_id"].startswith("wbt_")
    assert ev_data["turn_request_id"] == "u-1700000000-abcd"

    diag_lines = [r.getMessage() for r in caplog.records if "[workbench.diag]" in r.getMessage()]
    assert any(
        "session=wb_early_test_01" in line
        and f"turn={ev_data['turn_id']}" in line
        and "req=u-1700000000-abcd" in line
        and "stage=preflight" in line
        and "reason=EMPTY_PROMPT" in line
        for line in diag_lines
    )


@pytest.mark.asyncio
async def test_planning_failure_logs_structured_diag_without_leaking_sse_or_mutating_journal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from jiuwenswarm.genesis_workbench import history_store

    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "owner-test")
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "owner-test")
    monkeypatch.setattr(
        runtime_bridge,
        "_resolve_read_targets",
        lambda app_id, *_args, **_kwargs: {app_id: ["https://demo.example.com"]},
    )

    bridge = WorkbenchRuntimeBridge()
    session_dir = tmp_path / "workbench_sessions" / "wb_plan_fail_01"
    session_dir.mkdir(parents=True, exist_ok=True)
    binding = {
        "owner": "owner-test",
        "app_id": "demo-app",
        "agent_id": "default-general",
        "mode": "guided_auto",
        "session_instance_id": "wbi_test_01",
    }
    (session_dir / "binding.json").write_text(json.dumps(binding), encoding="utf-8")
    runtime_session = ExecutionSession(
        session_id="wb_plan_fail_01",
        directory=session_dir,
        binding=binding,
        origins=["https://demo.example.com"],
    )
    monkeypatch.setattr(bridge.execution, "match_context", lambda _payload: runtime_session)
    monkeypatch.setattr(bridge.execution, "authorize", lambda *_args, **_kwargs: runtime_session)
    monkeypatch.setattr(bridge, "_bind_session_workspace", lambda *_args, **_kwargs: session_dir)

    async def fake_build_deep_agent(*, entry, **_kwargs):
        entry.planner_model = object()
        entry.mcp_servers = ()
        entry.loaded_capabilities = {}
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build_deep_agent)
    monkeypatch.setattr(bridge, "_build_browser_mcp_config", lambda **_kwargs: None)

    async def failing_interpret(_model, _prompt, _context):
        raise ValueError("Unknown data goal: internal-secret-token=abc123456")

    monkeypatch.setattr(runtime_bridge, "interpret", failing_interpret)

    with caplog.at_level(logging.INFO, logger=runtime_bridge.logger.name):
        frames = [
            frame
            async for frame in bridge.stream_turn({
                "wb_session_id": "wb_plan_fail_01",
                "session_instance_id": "wbi_test_01",
                "turn_request_id": "u-1700000001-plan",
                "app_id": "demo-app",
                "mode": "guided_auto",
                "user_prompt": "打开菜单并统计",
                "page_snapshot": {"url": "https://demo.example.com/home"},
            })
        ]

    events = _parse_sse_frames(frames)
    incomplete = [data for ev, data in events if ev == "turn.incomplete"]
    assert len(incomplete) == 1
    payload = incomplete[0]
    assert payload["detail_key"] == "workbenchPlan.invalid"
    assert payload["wb_session_id"] == "wb_plan_fail_01"
    assert payload["turn_id"].startswith("wbt_")
    assert payload["turn_request_id"] == "u-1700000001-plan"
    # Must never leak internal exception text over SSE.
    raw_sse = "\n".join(frames)
    assert "Unknown data goal" not in raw_sse
    assert "abc123456" not in raw_sse

    # Structured server log captures stage, reason, IDs, and sanitized exception.
    diag_lines = [r.getMessage() for r in caplog.records if "[workbench.diag]" in r.getMessage()]
    assert any(
        "session=wb_plan_fail_01" in line
        and f"turn={payload['turn_id']}" in line
        and "req=u-1700000001-plan" in line
        and "stage=planning" in line
        and "reason=workbenchPlan.invalid" in line
        and "ValueError: Unknown data goal" in line
        and "abc123456" not in line
        for line in diag_lines
    )

    # Verification journal turns.jsonl must stay clean (no debug exception payloads).
    journal_text = (session_dir / "turns.jsonl").read_text(encoding="utf-8")
    assert "Unknown data goal" not in journal_text
    assert "abc123456" not in journal_text


def test_inspect_session_script_parses_diag_allowlists_and_handles_partial_jsonl(tmp_path: Path) -> None:
    mod = _load_inspect_module()

    # Build isolated workbench session fixture
    wb_dir = tmp_path / "profile" / "workbench_sessions" / "wb_demo_01"
    wb_dir.mkdir(parents=True)
    (wb_dir / "session_meta.json").write_text(
        json.dumps({"wb_session_id": "wb_demo_01", "app_id": "app1", "app_name": "政务平台", "message_count": 2}),
        encoding="utf-8",
    )
    (wb_dir / "binding.json").write_text(
        json.dumps({"app_id": "app1", "owner": "secret-owner-hash", "binding_source": "personal"}),
        encoding="utf-8",
    )
    (wb_dir / "turns.jsonl").write_text(
        json.dumps({"turn_id": "wbt_abc123", "event": "turn.started", "mode": "guided_auto", "timestamp": 1700000000})
        + "\n"
        + json.dumps({"turn_id": "wbt_abc123", "event": "turn.incomplete", "mode": "guided_auto", "timestamp": 1700000002})
        + "\n{broken-partial-tail",
        encoding="utf-8",
    )
    (wb_dir / "messages.json").write_text(
        json.dumps([
            {"id": "u-1", "role": "user", "content": "敏感业务指令-不要默认泄露", "createdAt": 1700000000000},
            {
                "id": "a-1",
                "role": "assistant",
                "runtimeTurnId": "wbt_abc123",
                "runtimeRequestId": "u-1",
                "turnOutcome": "incomplete",
                "errorCode": "WORKBENCH_PLAN_UNRESOLVED",
                "errorDetailKey": "workbenchPlan.invalid",
                "content": "内部回复内容",
                "createdAt": 1700000002000,
            },
        ]),
        encoding="utf-8",
    )

    log_dir = tmp_path / "logs" / "agent"
    log_dir.mkdir(parents=True)
    log_lines_data = [
        r"2026-12-21 [workbench.diag] session=wb_demo_01 turn=wbt_abc123 req=u-1 stage=planning reason=workbenchPlan.invalid exc=ValueError: Unknown data goal Bearer secretTokenValue999 C:\Users\alice\secret.txt ms=120",
    ]
    # Add many unrelated session chatter lines after the target turn to verify turn_id is never evicted.
    for i in range(50):
        log_lines_data.append(f"2026-12-21 [workbench.diag] session=wb_demo_01 turn=wbt_other_{i:02d} req=u-other-{i} stage=verify reason=ok exc=- ms=10")
    (log_dir / "ws-dev.log").write_text("\n".join(log_lines_data) + "\n", encoding="utf-8")
    # Also place a root-level logs/gateway.log to verify both directories are scanned with distinct labels.
    (tmp_path / "logs" / "gateway.log").write_text(
        "2026-12-21 [workbench.diag] session=wb_demo_01 turn=wbt_abc123 req=u-1 stage=binding reason=ok exc=- ms=42\n",
        encoding="utf-8",
    )

    # Also build an agent session fixture with a real SQLite team.db to verify cross-platform RO URI
    import sqlite3

    ag_dir = tmp_path / "profile" / "agent" / "sessions" / "web_agent_01"
    ag_dir.mkdir(parents=True)
    (ag_dir / "metadata.json").write_text(
        json.dumps({"mode": "team", "work_mode": "auto", "team_name": "jiuwen_team_web_agent_01"}),
        encoding="utf-8",
    )
    (ag_dir / "history.jsonl").write_text(
        json.dumps({"type": "chat.final", "content": "done"}) + "\n",
        encoding="utf-8",
    )
    team_db_dir = tmp_path / "profile" / ".agent_teams"
    team_db_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(team_db_dir / "team.db"))
    try:
        conn.execute("CREATE TABLE members (id TEXT PRIMARY KEY)")
        conn.commit()
    finally:
        conn.close()

    diag_str = "workpal-diag v1 | scope=workbench | session=wb_demo_01 | turn=wbt_abc123 | req=u-1 | code=WORKBENCH_PLAN_UNRESOLVED"
    parsed = mod.parse_target_query(diag_str)
    assert parsed["scope"] == "workbench"
    assert parsed["session"] == "wb_demo_01"
    assert parsed["turn"] == "wbt_abc123"
    assert parsed["req"] == "u-1"

    result = mod._inspect_workbench(tmp_path, parsed, include_prompt=False, log_lines=5)
    assert result["found_on_disk"] is True
    assert len(result["turns"]) == 2
    serialized = json.dumps(result, ensure_ascii=False)
    assert "secret-owner-hash" not in serialized
    assert "敏感业务指令" not in serialized
    assert "secretTokenValue999" not in serialized
    assert r"C:\Users\alice" not in serialized
    assert "[PATH]" in serialized
    assert "Unknown data goal" in serialized
    assert len(result["logs"]["matched_lines"]) == 2
    matched_files = {item["file"] for item in result["logs"]["matched_lines"]}
    assert matched_files == {"agent/ws-dev.log", "gateway.log"}
    assert set(result["logs"]["scanned_files"]) == {"agent/ws-dev.log", "gateway.log"}
    assert all("wbt_abc123" in item["line"] for item in result["logs"]["matched_lines"])

    # Recent listing includes both workbench and agent sessions
    recent = mod.list_recent_sessions(tmp_path, limit=5)
    assert recent["recent_workbench_sessions"][0]["wb_session_id"] == "wb_demo_01"
    assert recent["recent_agent_sessions"][0]["session_id"] == "web_agent_01"

    # Agent session inspection verifies cross-platform SQLite RO URI and missing log hint
    agent_res = mod._inspect_agent_session(tmp_path, {"session": "web_agent_01"}, include_prompt=False, log_lines=10)
    assert agent_res["found_on_disk"] is True
    assert agent_res["team_db"]["db_found"] is True
    assert "members" in agent_res["team_db"]["tables"]
    assert "read_error" not in agent_res["team_db"]
    assert "no_matching_log_lines" in agent_res["logs"]["log_hint"]


def test_inspect_session_collects_upstream_window_anomalies_browser_mcp_and_env_facts(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    mod = _load_inspect_module()

    def _local_ts(epoch: int) -> str:
        return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S.000")

    wb_dir = tmp_path / "profile" / "workbench_sessions" / "wb_chain_01"
    wb_dir.mkdir(parents=True)
    (wb_dir / "session_meta.json").write_text(
        json.dumps({"wb_session_id": "wb_chain_01", "app_id": "cloudcertify", "app_name": "政务平台", "message_count": 2}),
        encoding="utf-8",
    )
    (wb_dir / "binding.json").write_text(
        json.dumps({
            "app_id": "cloudcertify",
            "context_tab_id": "tab_8888",
            "mode": "guided_auto",
            "agent_id": "default-general",
            "owner": "owner-secret-hash",
        }),
        encoding="utf-8",
    )
    (wb_dir / "turns.jsonl").write_text(
        json.dumps({"turn_id": "wbt_chain01", "event": "turn.started", "mode": "guided_auto", "timestamp": 1700000000})
        + "\n"
        + json.dumps({"turn_id": "wbt_chain01", "event": "turn.blocked", "mode": "guided_auto", "timestamp": 1700000025})
        + "\n",
        encoding="utf-8",
    )
    (wb_dir / "messages.json").write_text(
        json.dumps([
            {"id": "u-chain", "role": "user", "content": "打开菜单统计", "createdAt": 1699999990000},
            {
                "id": "a-chain",
                "role": "assistant",
                "runtimeTurnId": "wbt_chain01",
                "runtimeRequestId": "u-chain",
                "turnOutcome": "blocked",
                "errorCode": "WORKBENCH_PLAN_UNRESOLVED",
                "errorDetailKey": "workbenchPlan.navigationBlocked",
                "createdAt": 1700000025000,
            },
        ]),
        encoding="utf-8",
    )

    personal_dir = tmp_path / "profile" / "workbench"
    personal_dir.mkdir(parents=True)
    (personal_dir / "personal_apps.json").write_text(
        json.dumps([{"app_id": "personal_only", "url": "https://p.example.com"}]),
        encoding="utf-8",
    )

    log_dir = tmp_path / "logs" / "agent"
    log_dir.mkdir(parents=True)
    # Upstream warnings in gateway.log WITHOUT turn_id/session_id, inside the 35s window
    (tmp_path / "logs" / "gateway.log").write_text(
        f"{_local_ts(1699999975)} WARNING platform_client: Failed to fetch Genesis workbench org apps: timed out\n"
        f"{_local_ts(1699999982)} WARNING platform_client: Failed to fetch Genesis workbench org apps: timed out\n"
        f"{_local_ts(1700000025)} WARNING runtime_bridge: [workbench.diag] session=wb_chain_01 turn=wbt_chain01 req=u-chain stage=navigating reason=workbenchPlan.navigationBlocked exc=ValueError: nav_failed=BROWSER_UNAVAILABLE ms=35000\n",
        encoding="utf-8",
    )
    (log_dir / "target_mcp_wrapper.log").write_text(
        json.dumps({"timestamp": "2023-11-14T20:00:00.000Z", "pid": 42, "event": "mcp-ready"}) + "\n",
        encoding="utf-8",
    )

    parsed = mod.parse_target_query(
        "workpal-diag v1 | scope=workbench | session=wb_chain_01 | turn=wbt_chain01 | req=u-chain | code=WORKBENCH_PLAN_UNRESOLVED",
    )
    result = mod._inspect_workbench(tmp_path, parsed, include_prompt=False, log_lines=20, window_sec=35)

    assert result["session_meta"]["context_tab_id"] == "tab_8888"
    assert result["session_meta"]["mode"] == "guided_auto"
    assert len(result["logs"]["matched_lines"]) == 1
    anomalies = result["logs"]["window_anomalies"]
    assert len(anomalies) == 1
    assert anomalies[0]["count"] == 2
    assert "Failed to fetch Genesis workbench org apps: timed out" in anomalies[0]["line"]
    assert result["browser_mcp_window"]["log_present"] is True
    assert result["browser_mcp_window"]["started_in_window"] is False
    assert result["environment_facts"]["app_in_personal_catalog"] is False


def test_inspect_session_surfaces_permission_denied_with_exit_code_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_inspect_module()
    wb_dir = tmp_path / "profile" / "workbench_sessions" / "wb_denied_01"
    wb_dir.mkdir(parents=True)
    (wb_dir / "session_meta.json").write_text("{}", encoding="utf-8")

    def _deny_read(*_args, **_kwargs):
        raise PermissionError("Access is denied")

    monkeypatch.setattr(Path, "read_text", _deny_read)
    rc = mod.main(["wb_denied_01", "--data-dir", str(tmp_path)])
    captured = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert captured["access_warnings"]["permission_denied_count"] >= 1
    assert "BypassSandbox=true" in captured["access_warnings"]["action_hint"]
