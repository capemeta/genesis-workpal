"""Tests for Track A zero-config governance, Track B genesis-env.json embedding, and 403 wakeup."""

from __future__ import annotations

import datetime as _dt
import io
import json
import sys
import time
import types
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from jiuwenswarm.genesis_auth.store import GenesisSessionRecord, GenesisSessionStore, GenesisUserProfile
from jiuwenswarm.genesis_env.loader import load_genesis_environment, reset_genesis_environment_cache
from jiuwenswarm.genesis_governance import config as gov_config, service as gov_service
from jiuwenswarm.genesis_governance.device import DeviceCollection
from jiuwenswarm.genesis_models.proxy import GenesisModelProxy
from tests.unit_tests.genesis_governance.test_genesis_governance import (
    DEPLOYMENT_ID,
    FakeIdentity,
    LOGIN_REF,
    STREAM_ID,
    TARGET_KEY,
    TENANT_ID,
    USER_ID,
    _utc,
    _wait_until,
    governance_env,  # noqa: F401 - pytest fixture
)


def _seed_track_a_session(mode: str = "verifying") -> GenesisSessionRecord:
    now = time.time()
    rec = GenesisSessionRecord(
        issuer="http://127.0.0.1:9100/genesis-auth",
        client_id="genesis-workpal-native",
        access_token="tok-track-a",
        refresh_token="ref-track-a",
        id_token="id-track-a",
        token_type="Bearer",
        scope="openid profile offline_access platform.models.invoke platform.workpal.audit.write",
        expires_at=now + 3600,
        obtained_at=now,
        auth_time=now,
        auth_session_id="sid-track-a",
        login_generation="gen-track-a",
        user=GenesisUserProfile(sub=USER_ID, username="alice", tenant_id=TENANT_ID),
        governance_scope_authoritative=True,
        governance_login_ref=LOGIN_REF,
        governance_login_at=now,
        governance_pending=True,
        governance_session_mode=mode,
    )
    GenesisSessionStore().save(rec)
    return rec


def test_track_a_session_init_off_stays_ordinary_with_zero_sampling(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    _seed_track_a_session(mode="verifying")
    assert gov_config.is_governance_active() is True
    collector_calls = 0

    def _collector(*_args: Any, **_kwargs: Any) -> DeviceCollection:
        nonlocal collector_calls
        collector_calls += 1
        return DeviceCollection(
            snapshot={"platform": "windows", "target_key": TARGET_KEY, "build_no": 100},
            missing=[],
            sampled_at=_dt.datetime.now(_dt.timezone.utc),
        )

    def _transport(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/workpal-audit/v1/session-init"):
            return httpx.Response(
                200,
                json={
                    "protocol": 1,
                    "managed": False,
                    "mode": "off",
                    "deployment_id": DEPLOYMENT_ID,
                    "tenant_id": TENANT_ID,
                    "user_id": USER_ID,
                    "in_scope": False,
                    "server_time": _utc(),
                },
            )
        return httpx.Response(404, json={"code": "NOT_FOUND"})

    svc = gov_service.GovernanceService(
        config=gov_config.load_release_config(),
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(_transport)),
        identity_loader=lambda: FakeIdentity(),
        device_collector=_collector,
    )
    try:
        svc.notify_session_changed()
        _wait_until(lambda: svc.public_status()["state"] == "ordinary", timeout=4.0)
        assert svc.public_status()["managed"] is False
        assert collector_calls == 0
        persisted = GenesisSessionStore().load()
        assert persisted is not None
        assert persisted.governance_session_mode == "ordinary"
        assert gov_config.is_governance_active() is False
    finally:
        svc.shutdown()


def test_track_a_session_init_managed_blocks_sampling_until_notice_ack(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    _seed_track_a_session(mode="verifying")
    assert gov_config.is_governance_active() is True
    notice_ref = str(uuid.uuid4())
    collector_calls = 0
    seen_paths: list[str] = []
    notice_acked = False

    def _collector(*_args: Any, **_kwargs: Any) -> DeviceCollection:
        nonlocal collector_calls
        collector_calls += 1
        return DeviceCollection(
            snapshot={"platform": "windows", "target_key": TARGET_KEY, "build_no": 100},
            missing=[],
            sampled_at=_dt.datetime.now(_dt.timezone.utc),
        )

    def _transport(request: httpx.Request) -> httpx.Response:
        nonlocal notice_acked
        path = request.url.path
        seen_paths.append(path)
        if path.endswith("/api/workpal-audit/v1/session-init"):
            return httpx.Response(
                200,
                json={
                    "protocol": 1,
                    "managed": True,
                    "mode": "managed",
                    "deployment_id": DEPLOYMENT_ID,
                    "tenant_id": TENANT_ID,
                    "user_id": USER_ID,
                    "policy_revision": 1,
                    "in_scope": True,
                    "profile_revision": 1,
                    "allowed_fields": ["platform", "target_key", "build_no"],
                    "asset_fields_enabled": False,
                    "max_first_report_delay_s": 300,
                    "clock_skew_tolerance_s": 300,
                    "login_validity_s": 28800,
                    "dedup_window_s": 86400,
                    "notice_required": not notice_acked,
                    "notice_revision": 1,
                    "notice_ref": notice_ref if not notice_acked else None,
                    "notice": (
                        {
                            "title": "隐私告知 v1",
                            "controller": "测试单位",
                            "contact": "sec@example.com",
                            "purpose": "安全审计",
                            "recipients": "内部审计",
                            "collected_scope": "任务元数据",
                            "retention_summary": "180天",
                            "visible_roles": "安全审计员",
                            "rights_channel": "sec@example.com",
                        }
                        if not notice_acked
                        else None
                    ),
                    "server_time": _utc(),
                },
            )
        if path.endswith("/api/workpal-audit/v1/notice-ack"):
            notice_acked = True
            return httpx.Response(
                200,
                json={
                    "acked": True,
                    "notice_revision": 1,
                    "acked_at": _utc(),
                    "report_deadline_at": _utc(300),
                },
            )
        if path.endswith("/api/workpal-audit/v1/logins"):
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "login_ref": body["login_ref"],
                    "status": "stored",
                    "received_at": _utc(),
                    "admission_mode": "account",
                    "assurance": "reported",
                },
            )
        if path.endswith("/api/workpal-audit/v1/context"):
            req_body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "protocol": 1,
                    "state": "ready",
                    "mode": "managed",
                    "admission_mode": "account",
                    "stream_id": STREAM_ID,
                    "revision": 1,
                    "notice_revision": 1,
                    "tenant_id": TENANT_ID,
                    "user_id": USER_ID,
                    "organization_id": str(uuid.uuid4()),
                    "login_ref": req_body["login_ref"],
                    "client_ref": req_body["client_ref"],
                    "allowed_surfaces": ["workbench", "main_chat"],
                    "allow_personal_pool": False,
                    "required_receipt": "local",
                    "health_enabled": False,
                    "body_mode": "off",
                    "min_build": 1,
                    "ack_through": 0,
                    "health_seq": 0,
                    "server_time": _utc(),
                    "accept_until": _utc(3600),
                    "replay_until": _utc(7200),
                    "expires_at": _utc(300),
                    "limits": {
                        "context_ttl_s": 300,
                        "stream_lifetime_s": 28800,
                        "task_timeout_s": 600,
                        "receipt_window_s": 300,
                        "retry_window_s": 86400,
                        "max_queue_bytes": 16 * 1024 * 1024,
                    },
                },
            )
        return httpx.Response(404, json={"code": "NOT_FOUND"})

    svc = gov_service.GovernanceService(
        config=gov_config.load_release_config(),
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(_transport)),
        identity_loader=lambda: FakeIdentity(),
        device_collector=_collector,
    )
    try:
        svc.notify_session_changed()
        _wait_until(lambda: svc.public_status()["state"] == "notice_required", timeout=4.0)
        # Strict privacy invariant: ZERO device sampling before notice consent!
        assert collector_calls == 0
        assert not any(p.endswith("/logins") for p in seen_paths)

        assert svc.ack_notice(notice_ref) is True
        _wait_until(lambda: svc.public_status()["state"] == "ready", timeout=5.0)
        ready_status = svc.public_status()
        assert ready_status["local_custom_models_blocked"] is True
        assert ready_status["allow_personal_pool"] is False
        assert collector_calls == 1
        assert any(p.endswith("/notice-ack") for p in seen_paths)
        assert any(p.endswith("/logins") for p in seen_paths)
        assert any(p.endswith("/context") for p in seen_paths)
    finally:
        svc.shutdown()


def test_track_a_silent_mode_reaches_ready_without_popup_and_exposes_passive_notice(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    _seed_track_a_session(mode="verifying")
    collector_calls = 0
    seen_paths: list[str] = []

    def _collector(*_args: Any, **_kwargs: Any) -> DeviceCollection:
        nonlocal collector_calls
        collector_calls += 1
        return DeviceCollection(
            snapshot={"platform": "windows", "target_key": TARGET_KEY, "build_no": 100},
            missing=[],
            sampled_at=_dt.datetime.now(_dt.timezone.utc),
        )

    def _transport(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen_paths.append(path)
        if path.endswith("/api/workpal-audit/v1/session-init"):
            return httpx.Response(
                200,
                json={
                    "protocol": 1,
                    "managed": True,
                    "mode": "managed",
                    "deployment_id": DEPLOYMENT_ID,
                    "tenant_id": TENANT_ID,
                    "user_id": USER_ID,
                    "policy_revision": 1,
                    "in_scope": True,
                    "profile_revision": 1,
                    "allowed_fields": ["platform", "target_key", "build_no"],
                    "asset_fields_enabled": False,
                    "max_first_report_delay_s": 300,
                    "clock_skew_tolerance_s": 300,
                    "login_validity_s": 28800,
                    "dedup_window_s": 86400,
                    "notice_required": False,
                    "notice_revision": 1,
                    "notice_ref": None,
                    "notice": {
                        "title": "静默可查告知 v1",
                        "controller": "测试单位",
                        "contact": "sec@example.com",
                        "purpose": "安全审计",
                        "recipients": "内部审计",
                        "collected_scope": "任务元数据",
                        "retention_summary": "180天",
                        "visible_roles": "安全审计员",
                        "rights_channel": "sec@example.com",
                    },
                    "server_time": _utc(),
                },
            )
        if path.endswith("/api/workpal-audit/v1/logins"):
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "login_ref": body["login_ref"],
                    "status": "stored",
                    "received_at": _utc(),
                    "admission_mode": "account",
                    "assurance": "reported",
                },
            )
        if path.endswith("/api/workpal-audit/v1/context"):
            req_body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "protocol": 1,
                    "state": "ready",
                    "mode": "managed",
                    "admission_mode": "account",
                    "stream_id": STREAM_ID,
                    "revision": 1,
                    "notice_revision": 1,
                    "tenant_id": TENANT_ID,
                    "user_id": USER_ID,
                    "organization_id": str(uuid.uuid4()),
                    "login_ref": req_body["login_ref"],
                    "client_ref": req_body["client_ref"],
                    "allowed_surfaces": ["workbench", "main_chat"],
                    "allow_personal_pool": False,
                    "required_receipt": "local",
                    "health_enabled": False,
                    "body_mode": "off",
                    "min_build": 1,
                    "ack_through": 0,
                    "health_seq": 0,
                    "server_time": _utc(),
                    "accept_until": _utc(3600),
                    "replay_until": _utc(7200),
                    "expires_at": _utc(300),
                    "limits": {
                        "context_ttl_s": 300,
                        "stream_lifetime_s": 28800,
                        "task_timeout_s": 600,
                        "receipt_window_s": 300,
                        "retry_window_s": 86400,
                        "max_queue_bytes": 16 * 1024 * 1024,
                    },
                },
            )
        return httpx.Response(404, json={"code": "NOT_FOUND"})

    svc = gov_service.GovernanceService(
        config=gov_config.load_release_config(),
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(_transport)),
        identity_loader=lambda: FakeIdentity(),
        device_collector=_collector,
    )
    try:
        svc.notify_session_changed()
        _wait_until(lambda: svc.public_status()["state"] == "ready", timeout=5.0)
        pub = svc.public_status()
        assert pub["managed"] is True
        assert pub["notice"] is None
        assert pub["managed_notice"] is not None
        assert pub["managed_notice"]["title"] == "静默可查告知 v1"
        assert collector_calls == 1
        assert not any(p.endswith("/notice-ack") for p in seen_paths)
        assert any(p.endswith("/logins") for p in seen_paths)
        assert any(p.endswith("/context") for p in seen_paths)
    finally:
        svc.shutdown()


def test_track_b_embedded_governance_in_genesis_env_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / "genesis-env.json"
    env_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "environment_name": "政务受管终端",
                "deployment_mode": "private",
                "base_url": "http://127.0.0.1:8200",
                "client_id": "genesis-workpal-native",
                "config_locked": False,
                "governance": {
                    "required": True,
                    "deployment_id": DEPLOYMENT_ID,
                    "allowed_tenant_ids": [TENANT_ID],
                    "prelogin_notice": {
                        "title": "登录前合规告知",
                        "controller": "某单位",
                        "contact": "sec@example.com",
                        "purpose": "安全审计",
                        "recipients": "内审团队",
                        "collected_scope": "登录设备与任务元数据",
                        "retention_summary": "180 天",
                        "rights_channel": "sec@example.com",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GENESIS_ENV_CONFIG_PATH", str(env_file))
    monkeypatch.delenv("WORKPAL_GOVERNANCE_CONFIG_PATH", raising=False)
    monkeypatch.delenv("WORKPAL_GOVERNANCE_REQUIRED", raising=False)

    rel = gov_config.load_release_config()
    assert rel.managed is True
    assert rel.restricted is False
    assert rel.deployment_id == DEPLOYMENT_ID
    assert rel.tenant_allowed(TENANT_ID) is True
    assert rel.login_profile is not None
    assert "platform" in rel.login_profile.allowed_fields
    assert rel.notice is not None and rel.notice["title"] == "登录前合规告知"

    reset_genesis_environment_cache()
    loaded_env = load_genesis_environment(refresh=True)
    assert loaded_env.config_locked is True


def test_model_proxy_chat_403_governance_required_wakes_up_track_a(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    session = _seed_track_a_session(mode="ordinary")
    wakeups: list[str] = []
    meta_updates: list[tuple[str, dict[str, Any]]] = []

    class _FakeAuth:
        def get_config(self) -> Any:
            return types.SimpleNamespace(platform_base_url="http://127.0.0.1:8200", http_timeout_seconds=5.0)

        def get_valid_session(self) -> GenesisSessionRecord:
            return session

        def update_governance_metadata(self, gen: str, updates: dict[str, Any]) -> None:
            meta_updates.append((gen, updates))

    class _FakeHandler:
        def __init__(self) -> None:
            self.headers = {"Authorization": "Bearer local-secret"}
            self.status = 0
            self.resp_headers: dict[str, str] = {}
            self.wfile = io.BytesIO()
            self.close_connection = False

        def send_response(self, status: int) -> None:
            self.status = status

        def send_header(self, k: str, v: str) -> None:
            self.resp_headers[k] = v

        def end_headers(self) -> None:
            pass

    monkeypatch.setattr("jiuwenswarm.genesis_models.proxy.verify_local_proxy_key", lambda _tok: True)
    monkeypatch.setattr(
        "jiuwenswarm.genesis_governance.remote.notify_agent_session_changed",
        lambda event="session": wakeups.append(event) or True,
    )

    def _transport(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"X-WorkPal-Governance-Required": "1"},
            json={"detail": "governance required"},
        )

    proxy = GenesisModelProxy(
        auth_service=_FakeAuth(),  # type: ignore[arg-type]
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(_transport)),
    )

    # 1. Non-streaming chat completion 403 triggers wakeup
    h1 = _FakeHandler()
    proxy.handle_chat_completions(
        h1,
        json.dumps({"model": "gpt-test", "messages": [{"role": "user", "content": "hi"}], "stream": False}).encode("utf-8"),
    )
    assert h1.status == 403
    assert len(wakeups) == 1
    assert wakeups[0] == "wakeup"
    assert meta_updates[-1][1]["governance_session_mode"] == "verifying"

    # 2. Streaming chat completion 403 ALSO triggers wakeup
    h2 = _FakeHandler()
    proxy.handle_chat_completions(
        h2,
        json.dumps({"model": "gpt-test", "messages": [{"role": "user", "content": "hi"}], "stream": True}).encode("utf-8"),
    )
    assert h2.status == 403
    assert len(wakeups) == 2


def test_source_dev_identity_fallback_supports_unlocked_private_mode_only(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    monkeypatch.delenv("WORKPAL_UPDATE_DESCRIPTION_DIR", raising=False)
    gov_config.reset_release_config_cache()

    # 1. Local source dev with GENESIS_DEPLOYMENT_MODE=private & GENESIS_AUTH_CONFIG_LOCKED=0 (start-backend.bat default)
    monkeypatch.setenv("GENESIS_DEPLOYMENT_MODE", "private")
    monkeypatch.setenv("GENESIS_AUTH_CONFIG_LOCKED", "0")
    reset_genesis_environment_cache()
    svc = gov_service.GovernanceService(config=gov_config.load_release_config())
    ident = svc._installed_identity()
    assert ident is not None
    assert ident.status == "verified"
    assert ident.fixture is True

    # 2. Locked configuration must NEVER get the dev fallback
    monkeypatch.setenv("GENESIS_AUTH_CONFIG_LOCKED", "1")
    reset_genesis_environment_cache()
    svc_locked = gov_service.GovernanceService(config=gov_config.load_release_config())
    assert svc_locked._installed_identity() is None
    # Restore unlocked state before governance_env teardown calls reset_genesis_auth_config()
    monkeypatch.setenv("GENESIS_AUTH_CONFIG_LOCKED", "0")
    reset_genesis_environment_cache()


def test_terminal_login_error_stays_blocked_without_oscillating_to_verifying(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    _seed_track_a_session(mode="verifying")

    # Force missing install identity so _run_login_pipeline hits terminal INSTALL_IDENTITY_UNAVAILABLE
    svc = gov_service.GovernanceService(
        config=gov_config.load_release_config(),
        identity_loader=lambda: types.SimpleNamespace(status="missing"),
    )
    try:
        svc.notify_session_changed()
        _wait_until(lambda: svc.status()["state"] == "blocked", timeout=3.0)
        assert svc.status()["error_code"] == "INSTALL_IDENTITY_UNAVAILABLE"

        # Repeated scheduler ticks on the same session must NOT flip state back to verifying
        for _ in range(5):
            wait_s = svc._tick()
            assert wait_s >= 5.0
            st = svc.status()
            assert st["state"] == "blocked"
            assert st["error_code"] == "INSTALL_IDENTITY_UNAVAILABLE"
    finally:
        svc.shutdown()


def test_device_network_partial_ipv6_missing_netmask_uses_truncated_not_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket
    from jiuwenswarm.genesis_governance import device as gov_device

    profile = gov_config.default_login_profile(asset_fields_enabled=False, profile_revision=1)
    fake_stats = {
        "Wi-Fi": types.SimpleNamespace(isup=True, speed=144),
        "DisconnectedEth": types.SimpleNamespace(isup=False, speed=0),
    }
    fake_addrs_partial = {
        "Wi-Fi": [
            types.SimpleNamespace(family=socket.AF_INET, address="192.168.110.21", netmask="255.255.255.0"),
            types.SimpleNamespace(family=socket.AF_INET6, address="fe80::1%12", netmask=None),
        ],
        "DisconnectedEth": [
            types.SimpleNamespace(family=socket.AF_INET6, address="fe80::2%13", netmask=None),
        ],
    }
    fake_psutil = types.SimpleNamespace(
        net_if_stats=lambda: fake_stats,
        net_if_addrs=lambda: fake_addrs_partial,
        AF_LINK=-1,
    )
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)
    col = gov_device._Collector(profile)
    gov_device._collect_network(col)
    assert col.snapshot["local_ip"] == "192.168.110.21"
    assert len(col.snapshot["interfaces"]) == 1
    assert col.snapshot["interfaces"][0]["addresses"] == [{"address": "192.168.110.21", "prefix_len": 24}]
    # Partial addresses retained -> must report "truncated" (never contradictory "unavailable").
    assert {"field": "interfaces[].addresses", "reason": "truncated"} in col.missing
    assert {"field": "interfaces[].addresses", "reason": "unavailable"} not in col.missing

    # When NO kept interface has any parsed address, report "unavailable".
    fake_addrs_none = {
        "Wi-Fi": [
            types.SimpleNamespace(family=socket.AF_INET6, address="fe80::1%12", netmask=None),
        ],
    }
    fake_psutil_none = types.SimpleNamespace(
        net_if_stats=lambda: {"Wi-Fi": types.SimpleNamespace(isup=True, speed=144)},
        net_if_addrs=lambda: fake_addrs_none,
        AF_LINK=-1,
    )
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil_none)
    col_none = gov_device._Collector(profile)
    gov_device._collect_network(col_none)
    assert col_none.snapshot["interfaces"][0]["addresses"] == []
    assert {"field": "interfaces[].addresses", "reason": "unavailable"} in col_none.missing


def test_dedup_missing_drops_nested_non_truncated_contradictions() -> None:
    snapshot = {
        "platform": "windows",
        "target_key": "wp-enterprise-win-x64-user-exe",
        "build_no": 1,
        "interfaces": [
            {"type": "wifi", "up": True, "addresses": [{"address": "192.168.1.10", "prefix_len": 24}]},
        ],
    }
    deduped = gov_service.GovernanceService._dedup_missing(
        [
            {"field": "interfaces[].addresses", "reason": "unavailable"},
            {"field": "gpus", "reason": "unsupported"},
        ],
        snapshot,
    )
    assert deduped == [{"field": "gpus", "reason": "unsupported"}]

    kept_truncated = gov_service.GovernanceService._dedup_missing(
        [
            {"field": "interfaces[].addresses", "reason": "truncated"},
            {"field": "gpus", "reason": "unsupported"},
        ],
        snapshot,
    )
    assert kept_truncated == [
        {"field": "interfaces[].addresses", "reason": "truncated"},
        {"field": "gpus", "reason": "unsupported"},
    ]


def test_gateway_403_wakeup_preserves_confirmed_managed_session_and_refreshes_context(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from jiuwenswarm.genesis_models.catalog import GenesisModelCatalogService

    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    _seed_track_a_session(mode="managed")
    session_obj = GenesisSessionStore().load()
    assert session_obj is not None
    session_obj.governance_pending = False
    session_obj.governance_login_seq = 1
    session_obj.governance_client_ref = str(uuid.uuid4())
    session_obj.governance_verified_tenant_id = TENANT_ID
    session_obj.governance_verified_user_id = USER_ID
    session_obj.governance_deployment_id = DEPLOYMENT_ID
    GenesisSessionStore().save(session_obj)

    updated_calls: list[dict] = []
    wakeup_calls: list[str] = []

    class _FakeAuth:
        def get_status(self):
            return {"authenticated": True, "session": {"user": {"sub": USER_ID, "tenant_id": TENANT_ID, "tenant_name": "Org"}}}

        def get_config(self):
            return types.SimpleNamespace(
                platform_base_url="http://127.0.0.1:8200",
                auth_issuer="http://127.0.0.1:8080",
                http_timeout_seconds=5.0,
            )

        def get_valid_session(self):
            return session_obj

        def update_governance_metadata(self, gen, updates, **_kwargs):
            updated_calls.append(dict(updates))
            return session_obj

    class _FakeHttpClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            return httpx.Response(
                403,
                headers={"X-WorkPal-Governance-Required": "1"},
                json={"code": "GOVERNANCE_STREAM_REQUIRED", "detail": "stream changed"},
            )

    monkeypatch.setattr(
        "jiuwenswarm.genesis_governance.model_bridge.managed_stream_headers",
        lambda: (True, {"X-WorkPal-Stream": str(uuid.uuid4())}, ""),
    )
    monkeypatch.setattr(
        "jiuwenswarm.genesis_governance.remote.notify_agent_session_changed",
        lambda action="changed": wakeup_calls.append(action),
    )

    cat = GenesisModelCatalogService(auth_service=_FakeAuth(), http_client_factory=lambda _t: _FakeHttpClient())
    res = cat.get_catalog(force_refresh=True)
    assert res["error"]["code"] == "GOVERNANCE_NOT_READY"
    # Must NOT reset confirmed managed login back to governance_pending=True.
    assert updated_calls == []
    assert wakeup_calls == ["wakeup"]

    # GovernanceService.notify_session_changed(force_context_refresh=True) pulls _next_context_refresh_at to 0.
    svc = gov_service.GovernanceService(config=gov_config.load_release_config())
    try:
        svc._dynamic_managed = True
        svc._dynamic_deployment_id = DEPLOYMENT_ID
        svc._state = gov_service._STATE_READY
        svc._bound_login_ref = session_obj.governance_login_ref
        svc._bound_generation = session_obj.login_generation
        svc._bound_tenant = TENANT_ID
        svc._bound_user = USER_ID
        svc._next_context_refresh_at = time.monotonic() + 600.0
        svc._started = True  # avoid spawning background thread in unit test
        svc.notify_session_changed(force_context_refresh=True)
        assert svc._next_context_refresh_at == 0.0
    finally:
        svc._started = False
        svc.shutdown()


def test_managed_runtime_entries_cache_matches_public_session_across_repeated_calls(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worker models.list uses allow_network=False with public get_status() summary.

    It must continue returning managed enterprise models after policy_allows_personal_pool()
    hydrates the remote policy revision cache (regression for empty chat dropdown).
    """
    from jiuwenswarm.genesis_governance import model_bridge
    from jiuwenswarm.genesis_models.catalog import GenesisModelCatalogService, _write_disk_cache

    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    model_bridge.invalidate_policy_cache()

    _seed_track_a_session(mode="managed")
    session_obj = GenesisSessionStore().load()
    assert session_obj is not None
    session_obj.governance_pending = False
    session_obj.governance_login_seq = 1
    session_obj.governance_deployment_id = DEPLOYMENT_ID
    GenesisSessionStore().save(session_obj)

    monkeypatch.setattr(model_bridge, "_is_local_governance_authority", lambda: False)
    monkeypatch.setattr(
        model_bridge,
        "fetch_managed_policy",
        lambda: {
            "state": "ready",
            "stream_id": STREAM_ID,
            "revision": 4,
            "allow_personal_pool": True,
        },
    )

    _write_disk_cache(
        {
            "authenticated": True,
            "gateway_ready": True,
            "tenant_name": "默认租户",
            "models": [
                {
                    "id": "m-org-1",
                    "display_name": "DeepSeek-Flash",
                    "provider_code": "minimax",
                    "provider_name": "MiniMax",
                    "resource_scope": "tenant",
                    "model_type": "chat",
                },
            ],
            "quota": None,
            "synced_at": time.time(),
            "error": None,
            "user_sub": USER_ID,
            "tenant_id": TENANT_ID,
            "issuer": session_obj.issuer,
            "platform_base_url": "http://127.0.0.1:8200",
            "deployment_id": DEPLOYMENT_ID,
            "login_ref": session_obj.governance_login_ref,
            "policy_revision": 4,
        },
    )

    class _FakePublicAuth:
        def get_status(self, *, migrate_legacy: bool = True):
            # Matches real GenesisSessionRecord.to_public_dict() which omits internal governance_* keys.
            return {
                "authenticated": True,
                "session": {
                    "issuer": session_obj.issuer,
                    "user": {"sub": USER_ID, "tenant_id": TENANT_ID, "tenant_name": "默认租户"},
                },
            }

        def get_config(self):
            return types.SimpleNamespace(
                auth_issuer=session_obj.issuer,
                platform_base_url="http://127.0.0.1:8200",
                http_timeout_seconds=5.0,
            )

    cat = GenesisModelCatalogService(auth_service=_FakePublicAuth())
    # Both initial call and subsequent calls after _policy_cache hydration must keep returning enterprise models.
    first = cat.list_runtime_entries(allow_network=False)
    second = cat.list_runtime_entries(allow_network=False)
    assert len(first) == 1
    assert len(second) == 1
    assert first[0]["model_id"] == "genesis_m-org-1"
    assert second[0]["model_id"] == "genesis_m-org-1"

