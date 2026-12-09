"""Unit tests for jiuwenswarm.genesis_channels service, router, and metadata slots."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from jiuwenswarm.genesis_channels.catalog import (
    extract_channel_meta,
    is_external_channel_id,
    normalize_external_channel_id,
)
from jiuwenswarm.genesis_channels.router import dispatch_genesis_channels_request
from jiuwenswarm.genesis_channels.service import (
    ChannelSessionError,
    bind_channel_session_project,
    get_channel_session_status,
    list_channel_sessions,
)
from jiuwenswarm.server.runtime.session import project_store
from jiuwenswarm.server.runtime.session import session_metadata as sm
from jiuwenswarm.server.runtime.session.session_info import to_session_info


@pytest.fixture
def isolated_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point sessions and projects directories to an isolated temp workspace."""
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    from jiuwenswarm.server.runtime.session import session_history as sh

    sessions_dir = tmp_path / "profile" / "agent" / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sm, "get_agent_sessions_dir", lambda: sessions_dir)
    monkeypatch.setattr(lc, "get_agent_sessions_dir", lambda: sessions_dir)
    monkeypatch.setattr(sh, "get_agent_sessions_dir", lambda: sessions_dir)
    sm._METADATA_CACHE.clear()
    sm._SESSION_REBIND_GEN.clear()
    sm._METADATA_QUEUE.join()
    project_store.invalidate_cache()
    return tmp_path


class _FakeHttpHandler:
    """Minimal BaseHTTPRequestHandler stand-in for router tests."""

    def __init__(
        self,
        *,
        command: str = "GET",
        path: str = "/api/genesis/channels/sessions",
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ) -> None:
        self.command = command
        self.path = path
        self.headers = headers or {}
        if body and "Content-Length" not in self.headers:
            self.headers["Content-Length"] = str(len(body))
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.status: int = 0
        self.response_headers: dict[str, str] = {}

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, key: str, value: str) -> None:
        self.response_headers[key] = value

    def end_headers(self) -> None:
        return None

    def json_body(self) -> dict[str, Any]:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


def test_external_channel_classification() -> None:
    assert normalize_external_channel_id("feishu") == "feishu"
    assert normalize_external_channel_id("feishu_enterprise:corp_123") == "feishu"
    assert normalize_external_channel_id("dingtalk") == "dingtalk"
    assert normalize_external_channel_id("TELEGRAM") == "telegram"
    assert is_external_channel_id("feishu") is True
    assert is_external_channel_id("web") is False
    assert is_external_channel_id("tui") is False
    assert is_external_channel_id("__cron__") is False
    assert is_external_channel_id("") is False


def test_extract_channel_meta_normalizes_chat_type_and_omits_secrets() -> None:
    meta = extract_channel_meta({
        "channel_id": "feishu",
        "channel_metadata": {
            "chat_type": "p2p",
            "app_id": "cli_test123",
            "bot_name": "小蜜",
            "secret": "should-not-leak",
        },
    })
    assert meta == {
        "platform": "feishu",
        "raw_channel_id": "feishu",
        "chat_type": "direct",
        "app_id": "cli_test123",
        "app_name": "小蜜",
    }

    group_meta = extract_channel_meta({
        "channel_id": "feishu_enterprise:acme",
        "delivery_context": {
            "route_metadata": {
                "im_chat_type": "group",
                "chat_name": "研发协作群",
            },
        },
    })
    assert group_meta["platform"] == "feishu"
    assert group_meta["chat_type"] == "group"
    assert group_meta["chat_name"] == "研发协作群"


def test_to_session_info_keeps_web_unchanged_and_enriches_external() -> None:
    web_info = to_session_info({
        "session_id": "web_1",
        "channel_id": "web",
        "title": "Local Chat",
    })
    assert "channel_meta" not in web_info
    assert "channel_id" not in web_info

    feishu_info = to_session_info({
        "session_id": "feishu_1",
        "channel_id": "feishu",
        "title": "Feishu Chat",
        "channel_metadata": {"im_chat_type": "direct"},
    })
    assert feishu_info["channel_id"] == "feishu"
    assert feishu_info["channel_meta"]["platform"] == "feishu"
    assert feishu_info["channel_meta"]["chat_type"] == "direct"


def test_list_and_bind_channel_sessions_with_project(isolated_profile: Path) -> None:
    proj_dir = isolated_profile / "my_repo"
    proj_dir.mkdir(parents=True, exist_ok=True)
    project = project_store.create_project("My Repo", str(proj_dir), work_mode="work")

    sm.init_session_metadata(session_id="web_local_1", channel_id="web")
    sm.init_session_metadata(
        session_id="feishu_s1",
        channel_id="feishu",
        title="飞书你好",
        channel_metadata={"im_chat_type": "direct", "app_id": "cli_a"},
    )
    sm.init_session_metadata(
        session_id="dingtalk_s2",
        channel_id="dingtalk",
        title="钉钉汇报",
        channel_metadata={"im_chat_type": "group", "group_name": "周报群"},
    )
    sm.init_session_metadata(
        session_id="cron_1770000000000_job1",
        channel_id="feishu",
        cron_id="job1",
    )
    sm._METADATA_QUEUE.join()

    # Initial listing excludes web and cron sessions
    listed = list_channel_sessions()
    sids = {item["session_id"] for item in listed["sessions"]}
    assert sids == {"feishu_s1", "dingtalk_s2"}
    assert {c["channel"] for c in listed["channels"]} == {"feishu", "dingtalk"}
    assert listed["project_channel_counts"] == {}

    # Filter by single channel
    feishu_only = list_channel_sessions(channel="feishu")
    assert [item["session_id"] for item in feishu_only["sessions"]] == ["feishu_s1"]

    # Bind feishu_s1 to real project
    bound = bind_channel_session_project(session_id="feishu_s1", project_id=project.project_id)
    assert bound["session"]["project_id"] == project.project_id
    assert bound["session"]["project_dir"] == str(proj_dir.resolve())
    assert bound["session"]["project_name"] == "My Repo"

    # Verify disk persistence + project_channel_counts
    reloaded_meta = sm.get_session_metadata("feishu_s1", cache_bust=True, enable_writeback=False)
    assert reloaded_meta["project_id"] == project.project_id
    assert reloaded_meta["project_dir"] == str(proj_dir.resolve())

    after_bind = list_channel_sessions()
    assert after_bind["project_channel_counts"] == {project.project_id: 1}
    by_proj = list_channel_sessions(project_id=project.project_id)
    assert [item["session_id"] for item in by_proj["sessions"]] == ["feishu_s1"]

    # Unbind back to default workspace
    unbound = bind_channel_session_project(session_id="feishu_s1", project_id="default")
    assert unbound["session"]["project_id"] == "default"
    assert unbound["session"]["project_dir"] == ""
    assert unbound["session"]["project_name"] == ""
    reloaded_after_unbind = sm.get_session_metadata("feishu_s1", cache_bust=True, enable_writeback=False)
    assert reloaded_after_unbind["project_dir"] == ""
    assert "project_dir" not in (reloaded_after_unbind.get("channel_metadata") or {})


def test_bind_channel_session_project_guards(isolated_profile: Path) -> None:
    sm.init_session_metadata(session_id="web_only", channel_id="web")
    sm.init_session_metadata(session_id="feishu_busy", channel_id="feishu")
    sm._METADATA_QUEUE.join()
    busy_meta_path = isolated_profile / "profile" / "agent" / "sessions" / "feishu_busy" / "metadata.json"
    busy_meta = json.loads(busy_meta_path.read_text(encoding="utf-8"))
    busy_meta["status"] = "processing"
    busy_meta_path.write_text(json.dumps(busy_meta), encoding="utf-8")
    sm._METADATA_CACHE.clear()

    with pytest.raises(ChannelSessionError) as web_err:
        bind_channel_session_project(session_id="web_only", project_id="default")
    assert web_err.value.code == "UNSUPPORTED_CHANNEL"

    with pytest.raises(ChannelSessionError) as busy_err:
        bind_channel_session_project(session_id="feishu_busy", project_id="default")
    assert busy_err.value.code == "SESSION_BUSY"
    assert busy_err.value.status == 409

    with pytest.raises(ChannelSessionError) as missing_proj:
        sm.init_session_metadata(session_id="feishu_idle", channel_id="feishu")
        sm._METADATA_QUEUE.join()
        bind_channel_session_project(session_id="feishu_idle", project_id="proj_nonexistent")
    assert missing_proj.value.code == "PROJECT_NOT_FOUND"


def test_external_channel_session_can_be_pinned_while_tui_still_rejected(
    isolated_profile: Path,
) -> None:
    sm.init_session_metadata(session_id="feishu_pin_me", channel_id="feishu")
    sm.init_session_metadata(session_id="plain_tui_sid", channel_id="tui")
    sm._METADATA_QUEUE.join()

    assert sm.set_session_pinned("feishu_pin_me", True) == (True, 1)
    # Pinned external sessions are excluded from non-pinned external list by default
    listed = list_channel_sessions()
    assert listed["sessions"] == []
    listed_with_pinned = list_channel_sessions(include_pinned=True)
    assert [s["session_id"] for s in listed_with_pinned["sessions"]] == ["feishu_pin_me"]

    with pytest.raises(sm.SessionPinRejection) as exc_info:
        sm.set_session_pinned("plain_tui_sid", True)
    assert exc_info.value.code == "FORBIDDEN"


def test_http_router_list_and_bind(isolated_profile: Path) -> None:
    proj_dir = isolated_profile / "router_repo"
    proj_dir.mkdir(parents=True, exist_ok=True)
    project = project_store.create_project("Router Repo", str(proj_dir), work_mode="work")

    sm.init_session_metadata(session_id="feishu_http_1", channel_id="feishu", title="HTTP 测试")
    sm._METADATA_QUEUE.join()

    # GET sessions
    get_handler = _FakeHttpHandler(command="GET", path="/api/genesis/channels/sessions")
    handled = dispatch_genesis_channels_request(get_handler, urlparse(get_handler.path))
    assert handled is True
    assert get_handler.status == 200
    assert get_handler.json_body()["total"] == 1

    # Cross-site POST rejected
    cross_handler = _FakeHttpHandler(
        command="POST",
        path="/api/genesis/channels/sessions/feishu_http_1/project",
        headers={"Sec-Fetch-Site": "cross-site"},
        body=json.dumps({"project_id": project.project_id}).encode("utf-8"),
    )
    assert dispatch_genesis_channels_request(cross_handler, urlparse(cross_handler.path)) is True
    assert cross_handler.status == 403

    # Same-origin POST binds project
    post_handler = _FakeHttpHandler(
        command="POST",
        path="/api/genesis/channels/sessions/feishu_http_1/project",
        headers={"Sec-Fetch-Site": "same-origin"},
        body=json.dumps({"project_id": project.project_id}).encode("utf-8"),
    )
    assert dispatch_genesis_channels_request(post_handler, urlparse(post_handler.path)) is True
    assert post_handler.status == 200
    assert post_handler.json_body()["session"]["project_id"] == project.project_id

    # GET single channel session status includes live history_size and is_processing
    status_handler = _FakeHttpHandler(command="GET", path="/api/genesis/channels/sessions/feishu_http_1")
    assert dispatch_genesis_channels_request(status_handler, urlparse(status_handler.path)) is True
    assert status_handler.status == 200
    status_body = status_handler.json_body()
    assert status_body["session"]["session_id"] == "feishu_http_1"
    assert status_body["session"]["is_processing"] is False
    assert status_body["history_size"] == 0


def test_get_channel_session_status_tracks_history_growth_and_processing(
    isolated_profile: Path,
) -> None:
    sm.init_session_metadata(session_id="feishu_live_1", channel_id="feishu", title="你好")
    sm.init_session_metadata(session_id="web_local_status", channel_id="web")
    sm._METADATA_QUEUE.join()

    session_dir = isolated_profile / "profile" / "agent" / "sessions" / "feishu_live_1"
    history_file = session_dir / "history.jsonl"
    history_file.write_text('{"role":"user","content":"你好"}\n', encoding="utf-8", newline="\n")

    first = get_channel_session_status(session_id="feishu_live_1")
    assert first["session"]["is_processing"] is False
    assert first["history_size"] == history_file.stat().st_size

    # Second Feishu message arrives and marks session processing
    with history_file.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write('{"role":"user","content":"第二条消息"}\n')
    meta_path = session_dir / "metadata.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["status"] = "processing"
    meta["message_count"] = 2
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    sm._METADATA_CACHE.clear()

    second = get_channel_session_status(session_id="feishu_live_1")
    assert second["history_size"] > first["history_size"]
    assert second["session"]["message_count"] == 2
    assert second["session"]["is_processing"] is True

    with pytest.raises(ChannelSessionError) as web_err:
        get_channel_session_status(session_id="web_local_status")
    assert web_err.value.code == "UNSUPPORTED_CHANNEL"

    with pytest.raises(ChannelSessionError) as missing_err:
        get_channel_session_status(session_id="feishu_does_not_exist")
    assert missing_err.value.status == 404
