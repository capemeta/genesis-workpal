"""Unit tests for the read-only jw-session-debug inspect_session script."""

from __future__ import annotations

from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sqlite3
import zlib


def _load_inspector():
    script = (
        Path(__file__).resolve().parents[3]
        / ".agents"
        / "skills"
        / "jw-session-debug"
        / "scripts"
        / "inspect_session.py"
    )
    spec = importlib.util.spec_from_file_location("inspect_session_under_test", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pager_diagnostics_only_show_known_reasons_and_bounded_pages(tmp_path: Path):
    inspector = _load_inspector()
    path = tmp_path / "logs" / "agent" / "target_mcp_wrapper.log"
    path.parent.mkdir(parents=True)
    items = [
        {"event": "pager_target_unverified", "category": "NEXT_TARGET_OCCLUDED", "page": 2},
        {"event": "pager_target_recovered", "subReason": "NEXT_TARGET_NOT_FOUND", "page": 1},
        {"event": "pager_end", "subReason": "PAGINATION_END_CONFIRMED", "page": 5},
        {"event": "pager_target_unverified", "subReason": "private-label", "page": 500},
    ]
    path.write_text("".join(json.dumps({"timestamp": "2026-01-01T00:00:00Z", **r}) + "\n" for r in items))
    result = inspector._inspect_browser_mcp_window(tmp_path, (0, 2_000_000_000))
    events = result["events_in_window"]
    assert [e.get("pager_reason") for e in events] == [
        "NEXT_TARGET_OCCLUDED", "NEXT_TARGET_NOT_FOUND", "PAGINATION_END_CONFIRMED", None,
    ]
    assert [e.get("page") for e in events] == [2, 1, 5, None]
    assert "private-label" not in str(result)


def test_agent_inspection_surfaces_perf_signals_otlp_waterfall_and_env_facts(tmp_path: Path):
    inspector = _load_inspector()
    session_id = "web_test_perf_001"

    # Session directory + metadata + history
    sdir = tmp_path / "profile" / "agent" / "sessions" / session_id
    sdir.mkdir(parents=True)
    (sdir / "metadata.json").write_text(
        json.dumps({"mode": "agent.work.normal", "work_mode": "work"}),
        encoding="utf-8",
    )
    (sdir / "history.jsonl").write_text(
        json.dumps({"event_type": "chat.user", "timestamp": "2026-12-30T15:20:57+08:00"}) + "\n"
        + json.dumps({"event_type": "chat.final", "timestamp": "2026-12-30T15:21:18+08:00"}) + "\n",
        encoding="utf-8",
    )

    # Skills dir: 2 ordinary skills, 0 skillpacks
    skills_dir = tmp_path / "profile" / "agent" / "workspace" / "skills"
    for name in ("alpha-skill", "beta-skill"):
        (skills_dir / name).mkdir(parents=True)
        (skills_dir / name / "SKILL.md").write_text(f"---\nname: {name}\n---\nbody\n", encoding="utf-8")

    # Config with acceptance block before enabled: true and a secret that must NOT appear
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.yaml").write_text(
        "api_key: super-secret-should-never-leak\n"
        "symphony:\n"
        "  orchestration:\n"
        "    enabled: false\n"
        "    experience:\n"
        "      acceptance:\n"
        "        min_successes: 3\n"
        "      enabled: true\n",
        encoding="utf-8",
    )

    # Runner log with slow callback (INFO level — missed by error-only anomaly regex)
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True)
    (logs_dir / "runner.log").write_text(
        "2026-12-30 15:21:15 | runner | default_trace_id | INFO | "
        "[RailChain] slow callback: event=abc_AgentCallbackEvent.BEFORE_MODEL_CALL "
        "callback=SymphonyOrchestrationRail.before_model_call elapsed_ms=15783.2\n",
        encoding="utf-8",
    )

    # OTLP SQLite trace database
    digest = sha256(session_id.encode("utf-8")).hexdigest()
    db_path = tmp_path / ".trace" / "sessions" / digest[:2] / f"{digest}.sqlite3"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE otlp_span_records ("
            "span_id TEXT, parent_span_id TEXT, start_time_unix_nano INTEGER, "
            "end_time_unix_nano INTEGER, raw_json BLOB)"
        )
        root_start = 1_798_615_258_000_000_000
        llm_start = root_start + 17_500_000_000
        llm_end = llm_start + 2_500_000_000
        root_payload = zlib.compress(json.dumps({
            "resourceSpans": [{"scopeSpans": [{"spans": [{"name": f"agent.{session_id}", "attributes": []}]}]}],
        }).encode("utf-8"))
        llm_payload = zlib.compress(json.dumps({
            "resourceSpans": [{
                "scopeSpans": [{
                    "spans": [{
                        "name": "chat DeepSeek-Flash",
                        "attributes": [
                            {"key": "gen_ai.request.model", "value": {"stringValue": "DeepSeek-Flash"}},
                            {"key": "gen_ai.usage.input_tokens", "value": {"intValue": "1000"}},
                            {"key": "gen_ai.prompt", "value": {"stringValue": "PRIVATE_PROMPT_SECRET"}},
                        ],
                    }],
                }],
            }],
        }).encode("utf-8"))
        conn.execute(
            "INSERT INTO otlp_span_records VALUES (?, ?, ?, ?, ?)",
            ("rootspan1", None, root_start, llm_end, root_payload),
        )
        conn.execute(
            "INSERT INTO otlp_span_records VALUES (?, ?, ?, ?, ?)",
            ("llmspan1", "rootspan1", llm_start, llm_end, llm_payload),
        )
        conn.commit()
    finally:
        conn.close()

    report = inspector._inspect_agent_session(
        tmp_path,
        {"scope": "agent", "session": session_id},
        include_prompt=False,
        log_lines=40,
        window_sec=35,
    )
    rendered = json.dumps(report, ensure_ascii=False)
    assert "super-secret-should-never-leak" not in rendered
    assert "PRIVATE_PROMPT_SECRET" not in rendered
    assert report["history_event_counts"] == {"chat.user": 1, "chat.final": 1}
    assert report["trace_summary"]["pre_llm_wait_ms"] == 17500.0
    assert report["trace_summary"]["first_llm_span"]["name"] == "chat DeepSeek-Flash"
    assert report["trace_summary"]["first_llm_span"]["duration_ms"] == 2500.0
    assert any("SymphonyOrchestrationRail" in item["line"] for item in report["logs"]["performance_signals"])
    assert report["environment_facts"] == {
        "installed_skills_count": 2,
        "installed_skillpacks_count": 0,
        "symphony_experience_enabled": True,
        "symphony_orchestration_enabled": False,
    }


def test_agent_otlp_waterfall_scopes_to_latest_turn_in_multi_turn_session(tmp_path: Path):
    inspector = _load_inspector()
    session_id = "web_test_multiturn_002"
    digest = sha256(session_id.encode("utf-8")).hexdigest()
    db_path = tmp_path / ".trace" / "sessions" / digest[:2] / f"{digest}.sqlite3"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE otlp_span_records ("
            "span_id TEXT, parent_span_id TEXT, start_time_unix_nano INTEGER, "
            "end_time_unix_nano INTEGER, raw_json BLOB)"
        )
        # Turn 1: 1 hour earlier
        t1_root = 1_798_611_000_000_000_000
        t1_llm = t1_root + 500_000_000
        t1_end = t1_llm + 1_000_000_000
        # Turn 2: 1 hour later, 2s pre-LLM wait, 1.2s LLM call
        t2_root = t1_root + 3_600_000_000_000
        t2_llm = t2_root + 2_000_000_000
        t2_end = t2_llm + 1_200_000_000

        def _blob(trace_id: str, name: str, model: str | None = None) -> bytes:
            attrs = [{"key": "gen_ai.request.model", "value": {"stringValue": model}}] if model else []
            return zlib.compress(json.dumps({
                "resourceSpans": [{"scopeSpans": [{"spans": [{"traceId": trace_id, "name": name, "attributes": attrs}]}]}],
            }).encode("utf-8"))

        conn.executemany(
            "INSERT INTO otlp_span_records VALUES (?, ?, ?, ?, ?)",
            [
                ("t1_r", None, t1_root, t1_end, _blob("trace-1", "agent.turn1")),
                ("t1_l", "t1_r", t1_llm, t1_end, _blob("trace-1", "chat ModelA", "ModelA")),
                ("t2_r", None, t2_root, t2_end, _blob("trace-2", "agent.turn2")),
                ("t2_l", "t2_r", t2_llm, t2_end, _blob("trace-2", "chat ModelB", "ModelB")),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    trace = inspector._inspect_trace_sqlite_ro(tmp_path, session_id)
    assert trace is not None
    assert trace["span_count"] == 4
    assert trace["latest_turn_span_count"] == 2
    assert trace["total_ms"] == 3200.0
    assert trace["pre_llm_wait_ms"] == 2000.0
    assert trace["first_llm_span"]["name"] == "chat ModelB"


def test_workbench_inspection_still_works_without_agent_only_fields(tmp_path: Path):
    inspector = _load_inspector()
    wb_dir = tmp_path / "profile" / "workbench_sessions" / "wb_test_001"
    wb_dir.mkdir(parents=True)
    (wb_dir / "session_meta.json").write_text(json.dumps({"app_id": "app-1", "app_name": "Demo"}), encoding="utf-8")
    (wb_dir / "turns.jsonl").write_text(
        json.dumps({"turn_id": "wbt_001", "event": "turn_failed", "timestamp": "2026-12-30T15:20:00+08:00"}) + "\n",
        encoding="utf-8",
    )
    report = inspector._inspect_workbench(
        tmp_path,
        {"scope": "workbench", "session": "wb_test_001", "turn": "wbt_001"},
        include_prompt=False,
        log_lines=20,
        window_sec=35,
    )
    assert report["found_on_disk"] is True
    assert report["wb_session_id"] == "wb_test_001"
    assert "performance_signals" in report["logs"]

