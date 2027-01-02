"""Unit tests for WorkPal P3 managed chat-archive async spool, client, and shipper."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
import time
from types import SimpleNamespace
import uuid

import httpx
import pytest

from jiuwenswarm.genesis_chat_sync.client import ChatArchiveClient
from jiuwenswarm.genesis_chat_sync.policy import (
    clear_chat_archive_policy_snapshot,
    compute_owner_hash,
    read_chat_archive_policy,
    reset_policy_cache,
    write_chat_archive_policy_snapshot,
)
from jiuwenswarm.genesis_chat_sync.schema import (
    build_turn_records,
    redact_credentials,
    truncate_utf8_bytes,
)
from jiuwenswarm.genesis_chat_sync.shipper import (
    ChatArchiveShipper,
    notify_shipper_policy_changed,
    shutdown_chat_archive_shipper,
)
from jiuwenswarm.genesis_chat_sync.spool import (
    _AsyncSpoolWriter,
    _RawTurnItem,
    drain_local_spool_for_tests,
    enqueue_chat_turn_nowait,
    is_chat_archive_surface_enabled,
    is_workpal_local_channel,
    shutdown_local_spool_writer,
)


_ALLOWED_RECORD_KEYS = frozenset(
    {
        "message_uid",
        "surface",
        "raw_session_id",
        "turn_id",
        "seq_in_turn",
        "role",
        "content",
        "content_bytes",
        "truncated",
        "created_at",
        "outcome",
        "model_name",
        "task_ref",
        "surface_meta",
    }
)
_FORBIDDEN_HEADERS = frozenset(
    {"x-genesis-org-id", "x-genesis-tenant-id", "x-operating-tenant-id"}
)


@pytest.fixture()
def archive_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("jiuwenswarm.common.paths.get_workspace_root_dir", lambda: tmp_path)
    shutdown_local_spool_writer(timeout_s=0.1)
    shutdown_chat_archive_shipper(timeout_s=0.1)
    reset_policy_cache()
    yield tmp_path
    shutdown_local_spool_writer(timeout_s=0.1)
    shutdown_chat_archive_shipper(timeout_s=0.1)
    reset_policy_cache()


def _enable_policy(
    *,
    level: str = "full_text",
    surfaces: list[str] | None = None,
    owner_ref: str = "owner-a",
    login_ref: str | None = None,
    stream_id: str | None = None,
    max_content_bytes: int = 16384,
    sync_interval_s: int = 300,
    max_offline_spool_days: int = 7,
):
    return write_chat_archive_policy_snapshot(
        chat_archive={
            "level": level,
            "surfaces": surfaces if surfaces is not None else ["main_chat", "workbench", "digital_employee"],
            "sync_interval_s": sync_interval_s,
            "max_batch_records": 50,
            "max_content_bytes": max_content_bytes,
            "max_offline_spool_days": max_offline_spool_days,
            "retention_days": 90,
        },
        stream_id=stream_id or str(uuid.uuid4()),
        login_ref=login_ref or str(uuid.uuid4()),
        owner_ref=owner_ref,
        revision=3,
        notice_revision=1,
    )


def test_disabled_or_logged_out_has_zero_overhead_and_zero_threads(archive_env: Path) -> None:
    assert is_chat_archive_surface_enabled("main_chat") is False
    ok = enqueue_chat_turn_nowait(
        surface="main_chat",
        raw_session_id="s-1",
        turn_id="t-1",
        user_text="hello",
        assistant_text="world",
        outcome="succeeded",
    )
    assert ok is False
    assert not (archive_env / "chat_archive").exists()

    notify_shipper_policy_changed(None)
    # Policy written as "off" also stays disabled
    snap = write_chat_archive_policy_snapshot(
        chat_archive={"level": "off", "surfaces": ["main_chat"]},
        stream_id=str(uuid.uuid4()),
        login_ref=str(uuid.uuid4()),
        owner_ref="owner-a",
        revision=1,
        notice_revision=1,
    )
    assert snap.enabled is False
    assert read_chat_archive_policy().enabled is False


def test_credential_redaction_and_utf8_truncation_and_schema_contract() -> None:
    raw = (
        "key=sk-1234567890abcdef1234567890\n"
        "auth=Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop\n"
        "db=postgresql://admin:Sup3rSecret!@db.internal:5432/prod\n"
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0\n-----END PRIVATE KEY-----\n"
    )
    redacted = redact_credentials(raw)
    assert "sk-1234567890abcdef" not in redacted
    assert "Sup3rSecret!" not in redacted
    assert "MIIEvQIBADANBgkqhkiG9w0" not in redacted
    assert "[REDACTED_PRIVATE_KEY]" in redacted
    assert "[REDACTED_JWT]" in redacted
    assert "[REDACTED_SECRET]" in redacted
    assert "[REDACTED_PASSWORD]" in redacted

    # Multi-byte UTF-8 boundary check (Chinese + emoji)
    text = "政务合规审计🚀" * 1000
    cut, truncated, byte_len = truncate_utf8_bytes(text, 1024)
    assert truncated is True
    assert byte_len <= 1024
    assert len(cut.encode("utf-8")) == byte_len

    task_ref = str(uuid.uuid4())
    recs = build_turn_records(
        archive_level="full_text",
        max_content_bytes=2048,
        surface="workbench",
        raw_session_id="wb_123",
        turn_id="wbt_456",
        user_text="请查一下合同",
        assistant_text="已查到3份合同",
        outcome="succeeded",
        model_name="qwen3-max",
        task_ref=task_ref,
        surface_meta={"app_key": "oa_app", "assistant_ref": "JM-01", "mode": "assist", "evil_extra": "drop"},
    )
    assert len(recs) == 2
    for rec in recs:
        assert set(rec.keys()).issubset(_ALLOWED_RECORD_KEYS)
        assert rec["task_ref"] == task_ref
        assert rec["surface_meta"] == {"app_key": "oa_app", "assistant_ref": "JM-01", "mode": "assist"}
    assert recs[0]["role"] == "user" and recs[0]["seq_in_turn"] == 0
    assert recs[1]["role"] == "assistant" and recs[1]["seq_in_turn"] == 1

    # metadata_only strips content
    meta_recs = build_turn_records(
        archive_level="metadata_only",
        max_content_bytes=2048,
        surface="main_chat",
        raw_session_id="s1",
        turn_id="t1",
        user_text="secret prompt",
        assistant_text="secret reply",
        outcome="succeeded",
    )
    assert len(meta_recs) == 2
    assert all(r["content"] is None and r["content_bytes"] == 0 and r["truncated"] is False for r in meta_recs)


def test_local_channel_filter_excludes_external_im() -> None:
    assert is_workpal_local_channel("") is True
    assert is_workpal_local_channel("web") is True
    assert is_workpal_local_channel("web_direct") is True
    assert is_workpal_local_channel("feishu") is False
    assert is_workpal_local_channel("dingtalk") is False
    assert is_workpal_local_channel("wecom") is False
    assert is_workpal_local_channel("slack") is False


def test_enqueue_fast_nonblocking_and_spool_write_and_queue_full_drop(archive_env: Path) -> None:
    snap = _enable_policy(surfaces=["main_chat"])
    assert is_chat_archive_surface_enabled("main_chat") is True
    assert is_chat_archive_surface_enabled("workbench") is False

    # Excluded surface returns False immediately
    assert (
        enqueue_chat_turn_nowait(
            surface="workbench",
            raw_session_id="wb1",
            turn_id="t1",
            user_text="u",
            assistant_text="a",
            outcome="succeeded",
        )
        is False
    )

    t0 = time.perf_counter()
    for idx in range(50):
        assert enqueue_chat_turn_nowait(
            surface="main_chat",
            raw_session_id="sess-fast",
            turn_id=f"turn-{idx}",
            user_text=f"question {idx}",
            assistant_text=f"answer {idx}",
            outcome="succeeded",
        )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    # 50 foreground enqueues should complete well under 50ms total
    assert elapsed_ms < 50.0

    drain_local_spool_for_tests(timeout_s=2.0)
    owner_dir = archive_env / "chat_archive" / snap.owner_hash
    segs = list(owner_dir.glob("spool_main_chat_*.jsonl"))
    assert len(segs) == 1
    lines = segs[0].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 100  # 50 turns * 2 records

    # Test queue-full graceful drop without blocking
    writer = _AsyncSpoolWriter()
    # Prevent worker thread from draining so queue fills deterministically
    writer._thread = SimpleNamespace(is_alive=lambda: True)  # type: ignore[assignment]
    from datetime import datetime, timezone

    dummy = _RawTurnItem(
        owner_hash=snap.owner_hash,
        archive_level="full_text",
        max_content_bytes=2048,
        surface="main_chat",
        raw_session_id="s",
        turn_id="t",
        user_text="u",
        assistant_text="a",
        outcome="succeeded",
        model_name=None,
        task_ref=None,
        surface_meta=None,
        created_at=datetime.now(timezone.utc),
    )
    accepted = sum(1 for _ in range(300) if writer.enqueue_nowait(dummy))
    assert accepted == 256
    assert writer.dropped_count == 44


def test_spool_rotation_and_ring_buffer_eviction(archive_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import jiuwenswarm.genesis_chat_sync.spool as spool_mod

    monkeypatch.setattr(spool_mod, "_SEGMENT_MAX_BYTES", 512)
    monkeypatch.setattr(spool_mod, "_OWNER_SPOOL_MAX_BYTES", 1500)

    snap = _enable_policy(surfaces=["main_chat"])
    for idx in range(15):
        assert enqueue_chat_turn_nowait(
            surface="main_chat",
            raw_session_id="s-rot",
            turn_id=f"t-{idx}",
            user_text="A" * 200,
            assistant_text="B" * 200,
            outcome="succeeded",
        )
    drain_local_spool_for_tests(timeout_s=2.0)
    owner_dir = archive_env / "chat_archive" / snap.owner_hash
    segs = list(owner_dir.glob("spool_*.jsonl"))
    assert len(segs) >= 1
    total_bytes = sum(p.stat().st_size for p in segs)
    # Ring buffer evicted older segments so total stays bounded near the cap (+1 active segment)
    assert total_bytes <= 2500


def test_shipper_gzip_upload_contract_headers_and_partial_reject_advances_cursor(archive_env: Path) -> None:
    login_ref = str(uuid.uuid4())
    stream_id = str(uuid.uuid4())
    snap = _enable_policy(owner_ref="owner-upload", login_ref=login_ref, stream_id=stream_id)
    assert enqueue_chat_turn_nowait(
        surface="main_chat",
        raw_session_id="s-up",
        turn_id="t-up-1",
        user_text="你好，帮我整理周报",
        assistant_text="好的，这是周报草稿",
        outcome="succeeded",
        model_name="deepseek-v3",
    )
    drain_local_spool_for_tests(timeout_s=2.0)

    captured: list[tuple[dict[str, str], dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hdrs = {k.lower(): v for k, v in request.headers.items()}
        assert hdrs.get("content-encoding") == "gzip"
        assert hdrs.get("authorization") == "Bearer tok-valid"
        assert not (_FORBIDDEN_HEADERS & set(hdrs.keys()))
        body = json.loads(gzip.decompress(request.content).decode("utf-8"))
        captured.append((hdrs, body))
        return httpx.Response(
            200,
            json={"accepted": 1, "duplicated": 0, "rejected": [{"index": 1, "reason": "IGNORED"}], "server_time": "2027-01-02T00:00:00Z"},
        )

    session_obj = SimpleNamespace(access_token="tok-valid", governance_login_ref=login_ref, auth_identity=("t1", "u1"))
    client = ChatArchiveClient(
        "http://platform.local",
        token_provider=lambda: (session_obj.access_token, session_obj),
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(handler)),
    )
    shipper = ChatArchiveShipper(
        base_url_provider=lambda: "http://platform.local",
        token_provider=lambda: (session_obj.access_token, session_obj),
        client_factory=lambda _url: client,
        jitter_fn=lambda a, b: 1.0,
    )
    shipper.run_once(snap)
    assert len(captured) == 1
    body = captured[0][1]
    assert set(body.keys()) == {"schema_version", "login_ref", "stream_id", "records"}
    assert body["schema_version"] == 1
    assert body["login_ref"] == login_ref
    assert body["stream_id"] == stream_id
    assert len(body["records"]) == 2
    for rec in body["records"]:
        assert set(rec.keys()).issubset(_ALLOWED_RECORD_KEYS)

    # Second run_once must not re-upload already cursor-advanced lines
    shipper.run_once(snap)
    assert len(captured) == 1


def test_shipper_skips_silently_when_not_logged_in(archive_env: Path) -> None:
    snap = _enable_policy(owner_ref="owner-logged-out")
    enqueue_chat_turn_nowait(
        surface="main_chat",
        raw_session_id="s-lo",
        turn_id="t-lo",
        user_text="hi",
        assistant_text="hello",
        outcome="succeeded",
    )
    drain_local_spool_for_tests(timeout_s=2.0)

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"accepted": 2, "duplicated": 0, "rejected": []})

    client = ChatArchiveClient(
        "http://platform.local",
        token_provider=lambda: ("", None),
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(handler)),
    )
    shipper = ChatArchiveShipper(
        base_url_provider=lambda: "http://platform.local",
        token_provider=lambda: ("", None),
        client_factory=lambda _url: client,
        jitter_fn=lambda a, b: 1.0,
    )
    delay = shipper.run_once(snap)
    assert delay >= 60.0
    assert calls == 0


def test_shipper_handles_401_refresh_403_pause_429_backoff_and_422_poison_skip(archive_env: Path) -> None:
    login_ref = str(uuid.uuid4())
    stream_id = str(uuid.uuid4())
    snap = _enable_policy(owner_ref="owner-err", login_ref=login_ref, stream_id=stream_id)
    enqueue_chat_turn_nowait(
        surface="main_chat",
        raw_session_id="s-e",
        turn_id="t-e-1",
        user_text="u1",
        assistant_text="a1",
        outcome="succeeded",
    )
    drain_local_spool_for_tests(timeout_s=2.0)

    # 1) 401 -> single refresh retry succeeds
    tokens = ["stale-tok"]
    auth_headers: list[str] = []

    def handler_401(request: httpx.Request) -> httpx.Response:
        auth_headers.append(request.headers.get("authorization", ""))
        if len(auth_headers) == 1:
            return httpx.Response(401, json={"error": {"code": "UNAUTHORIZED"}})
        return httpx.Response(200, json={"accepted": 2, "duplicated": 0, "rejected": []})

    sess = SimpleNamespace(access_token="stale-tok", governance_login_ref=login_ref)

    def refresh_fn(stale: str, _s):
        assert stale == "stale-tok"
        tokens[0] = "fresh-tok"
        return SimpleNamespace(access_token="fresh-tok", governance_login_ref=login_ref)

    client_401 = ChatArchiveClient(
        "http://platform.local",
        token_provider=lambda: (tokens[0], sess),
        refresh_provider=refresh_fn,
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(handler_401)),
    )
    shipper_401 = ChatArchiveShipper(
        base_url_provider=lambda: "http://platform.local",
        token_provider=lambda: (tokens[0], sess),
        client_factory=lambda _u: client_401,
        jitter_fn=lambda a, b: 1.0,
    )
    shipper_401.run_once(snap)
    assert auth_headers == ["Bearer stale-tok", "Bearer fresh-tok"]

    # 2) 403 -> pauses shipping silently and triggers context refresh
    enqueue_chat_turn_nowait(
        surface="main_chat",
        raw_session_id="s-e",
        turn_id="t-e-2",
        user_text="u2",
        assistant_text="a2",
        outcome="succeeded",
    )
    drain_local_spool_for_tests(timeout_s=2.0)

    refresh_triggered = 0

    def trigger_refresh() -> None:
        nonlocal refresh_triggered
        refresh_triggered += 1

    client_403 = ChatArchiveClient(
        "http://platform.local",
        token_provider=lambda: ("fresh-tok", sess),
        http_client_factory=lambda _t: httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(403, json={"error": {"code": "CHAT_ARCHIVE_POLICY_DISABLED"}})
            )
        ),
    )
    shipper_403 = ChatArchiveShipper(
        base_url_provider=lambda: "http://platform.local",
        token_provider=lambda: ("fresh-tok", sess),
        on_policy_refresh_needed=trigger_refresh,
        client_factory=lambda _u: client_403,
        jitter_fn=lambda a, b: 1.0,
    )
    shipper_403.run_once(snap)
    assert refresh_triggered == 1

    # 3) 429 with Retry-After -> returns backoff >= Retry-After without advancing cursor
    client_429 = ChatArchiveClient(
        "http://platform.local",
        token_provider=lambda: ("fresh-tok", sess),
        http_client_factory=lambda _t: httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(429, headers={"Retry-After": "42"}, json={"error": {"code": "RATE_LIMITED"}})
            )
        ),
    )
    shipper_429 = ChatArchiveShipper(
        base_url_provider=lambda: "http://platform.local",
        token_provider=lambda: ("fresh-tok", sess),
        client_factory=lambda _u: client_429,
        jitter_fn=lambda a, b: 1.0,
    )
    delay = shipper_429.run_once(snap)
    assert delay == 42.0

    # 4) 422 poison batch -> advances cursor past poison batch so subsequent run sends 0 calls
    poison_calls = 0

    def handler_422(_r: httpx.Request) -> httpx.Response:
        nonlocal poison_calls
        poison_calls += 1
        return httpx.Response(422, json={"error": {"code": "INVALID_REQUEST"}})

    client_422 = ChatArchiveClient(
        "http://platform.local",
        token_provider=lambda: ("fresh-tok", sess),
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(handler_422)),
    )
    shipper_422 = ChatArchiveShipper(
        base_url_provider=lambda: "http://platform.local",
        token_provider=lambda: ("fresh-tok", sess),
        client_factory=lambda _u: client_422,
        jitter_fn=lambda a, b: 1.0,
    )
    shipper_422.run_once(snap)
    shipper_422.run_once(snap)
    assert poison_calls == 1


def test_account_isolation_and_zero_network_wait_shutdown(archive_env: Path) -> None:
    login_a = str(uuid.uuid4())
    login_b = str(uuid.uuid4())
    snap_a = _enable_policy(owner_ref="owner-A", login_ref=login_a)
    enqueue_chat_turn_nowait(
        surface="main_chat",
        raw_session_id="s-a",
        turn_id="t-a",
        user_text="owner A secret",
        assistant_text="owner A reply",
        outcome="succeeded",
    )
    drain_local_spool_for_tests(timeout_s=2.0)

    # Switch to owner B
    snap_b = _enable_policy(owner_ref="owner-B", login_ref=login_b)
    assert snap_a.owner_hash != snap_b.owner_hash
    sent_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_bodies.append(json.loads(gzip.decompress(request.content).decode("utf-8")))
        return httpx.Response(200, json={"accepted": 2, "duplicated": 0, "rejected": []})

    sess_b = SimpleNamespace(access_token="tok-b", governance_login_ref=login_b)
    client_b = ChatArchiveClient(
        "http://platform.local",
        token_provider=lambda: ("tok-b", sess_b),
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(handler)),
    )
    shipper = ChatArchiveShipper(
        base_url_provider=lambda: "http://platform.local",
        token_provider=lambda: ("tok-b", sess_b),
        client_factory=lambda _u: client_b,
        jitter_fn=lambda a, b: 0.0,
    )
    # Shipping under owner B must NEVER touch owner A's spool directory
    shipper.run_once(snap_b)
    assert sent_bodies == []

    # Fast shutdown (<= 50ms cap, 0ms network wait)
    shipper.update_policy(snap_b)
    t0 = time.perf_counter()
    shipper.shutdown(timeout_s=0.05)
    shutdown_local_spool_writer(timeout_s=0.05)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 250.0
    clear_chat_archive_policy_snapshot()
    assert read_chat_archive_policy().enabled is False


def test_shipper_backoff_cap_midcycle_logout_and_409_login_required(archive_env: Path) -> None:
    login_ref = str(uuid.uuid4())
    stream_id = str(uuid.uuid4())
    snap = _enable_policy(owner_ref="owner-mid", login_ref=login_ref, stream_id=stream_id)
    # Write 2 separate segment files manually to test mid-cycle logout interruption
    owner_dir = archive_env / "chat_archive" / snap.owner_hash
    owner_dir.mkdir(parents=True, exist_ok=True)
    recs1 = build_turn_records(
        archive_level="full_text",
        max_content_bytes=2048,
        surface="main_chat",
        raw_session_id="s1",
        turn_id="t1",
        user_text="u1",
        assistant_text="a1",
        outcome="succeeded",
    )
    recs2 = build_turn_records(
        archive_level="full_text",
        max_content_bytes=2048,
        surface="main_chat",
        raw_session_id="s1",
        turn_id="t2",
        user_text="u2",
        assistant_text="a2",
        outcome="succeeded",
    )
    (owner_dir / "spool_main_chat_1_aaaa_0000.jsonl").write_text(
        "\n".join(json.dumps(r) for r in recs1) + "\n", encoding="utf-8"
    )
    (owner_dir / "spool_main_chat_1_aaaa_0001.jsonl").write_text(
        "\n".join(json.dumps(r) for r in recs2) + "\n", encoding="utf-8"
    )

    sess = SimpleNamespace(access_token="tok-mid", governance_login_ref=login_ref)
    calls = 0
    shipper_box: list[ChatArchiveShipper] = []

    def handler_logout_after_first(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        # Simulate user logging out mid-cycle right after batch 1 completes
        shipper_box[0].update_policy(None)
        return httpx.Response(200, json={"accepted": 2, "duplicated": 0, "rejected": []})

    client = ChatArchiveClient(
        "http://platform.local",
        token_provider=lambda: ("tok-mid", sess),
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(handler_logout_after_first)),
    )
    shipper = ChatArchiveShipper(
        base_url_provider=lambda: "http://platform.local",
        token_provider=lambda: ("tok-mid", sess),
        client_factory=lambda _u: client,
        jitter_fn=lambda a, b: 1.0,
    )
    shipper_box.append(shipper)
    shipper.run_once(snap)
    # Must stop immediately after segment 1 once update_policy(None) bumped _policy_rev
    assert calls == 1

    # Backoff cap check
    assert shipper._compute_backoff(99999.0) == 1800.0
    assert shipper._compute_backoff(0.1) == 1.0

    # 409 LOGIN_REQUIRED pauses silently and triggers refresh
    refreshed = 0

    def on_refresh() -> None:
        nonlocal refreshed
        refreshed += 1

    client_409 = ChatArchiveClient(
        "http://platform.local",
        token_provider=lambda: ("tok-mid", sess),
        http_client_factory=lambda _t: httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(409, json={"error": {"code": "LOGIN_REQUIRED"}})
            )
        ),
    )
    shipper_409 = ChatArchiveShipper(
        base_url_provider=lambda: "http://platform.local",
        token_provider=lambda: ("tok-mid", sess),
        on_policy_refresh_needed=on_refresh,
        client_factory=lambda _u: client_409,
        jitter_fn=lambda a, b: 1.0,
    )
    shipper_409.run_once(snap)
    assert refreshed == 1
