"""Unit tests for genesis_governance (account audit & managed policy)."""

from __future__ import annotations

import asyncio
import base64
import datetime as _dt
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest

from jiuwenswarm.genesis_auth.config import reset_genesis_auth_config
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.store import (
    GenesisSessionRecord,
    GenesisSessionStore,
    GenesisUserProfile,
)
from jiuwenswarm.genesis_governance import seal
from jiuwenswarm.genesis_governance.config import (
    GovernanceReleaseConfig,
    LoginProfileConfig,
    load_release_config,
    reset_release_config_cache,
)
from jiuwenswarm.genesis_governance.context import (
    TaskGovernanceContext,
    current_task_context,
    set_task_context,
    reset_task_context,
)
from jiuwenswarm.genesis_governance.device import (
    DeviceCollectionError,
    collect_device_snapshot,
)
from jiuwenswarm.genesis_governance.health import HealthAggregator, latency_bucket, pending_bucket
from jiuwenswarm.genesis_governance.identity import (
    login_pending_path,
    outbox_path,
    reserve_login_identity,
)
from jiuwenswarm.genesis_governance.outbox import OutboxConflict, OutboxStore
from jiuwenswarm.genesis_governance.routes import dispatch_genesis_governance_request
from jiuwenswarm.genesis_governance.service import (
    GovernanceDenied,
    GovernanceService,
    reset_governance_service,
)

TENANT_ID = "11111111-1111-4111-8111-111111111111"
OTHER_TENANT_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "33333333-3333-4333-8333-333333333333"
DEPLOYMENT_ID = "44444444-4444-4444-8444-444444444444"
ISSUER = "http://127.0.0.1:9100/genesis-auth"
PLATFORM_URL = "http://127.0.0.1:8200"
CLIENT_ID = "genesis-workpal-native"
TARGET_KEY = "wp-enterprise-win-x64-user-exe"
STREAM_ID = "55555555-5555-4555-8555-555555555555"
LOGIN_REF = "66666666-6666-4666-8666-666666666666"
AUDIT_SCOPE = "openid profile platform.models.invoke platform.workpal.audit.write"


@dataclass
class FakeIdentity:
    status: str = "verified"
    target_key: str = TARGET_KEY
    build_no: int = 10
    display_version: str = "1.2.3"
    native_version: str = "1.2.3"
    edition: str = "enterprise"
    package_type: str = "exe"
    install_scope: str = "user"


def _b64(values: dict[str, Any]) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


def _utc(delta_s: float = 0.0) -> str:
    dt = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(seconds=delta_s)
    return dt.isoformat().replace("+00:00", "Z")


def _release_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "managed": True,
        "deployment_id": DEPLOYMENT_ID,
        "tenant_ids": [TENANT_ID],
        "platform_base_url": PLATFORM_URL,
        "auth_issuer": ISSUER,
        "client_id": CLIENT_ID,
        "login_profile": {
            "profile_revision": 1,
            "allowed_fields": ["platform", "target_key", "build_no", "os_name"],
            "asset_fields_enabled": False,
            "max_first_report_delay_s": 300,
            "clock_skew_tolerance_s": 300,
            "login_validity_s": 28800,
            "dedup_window_s": 86400,
        },
        "notice": {
            "title": "测试告知",
            "controller": "测试单位",
            "contact": "服务台",
            "purpose": "安全审计",
            "recipients": "管理员",
            "collected_scope": "登录设备快照",
            "retention_summary": "185 天",
            "rights_channel": "服务台",
        },
        "task_wait_timeout_s": 1.5,
        "health_interval_s": 60.0,
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def governance_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    import jiuwenswarm.common.paths as paths_mod

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(data_dir))
    monkeypatch.setenv("GENESIS_AUTH_ISSUER", ISSUER)
    monkeypatch.setenv("GENESIS_PLATFORM_BASE_URL", PLATFORM_URL)
    monkeypatch.setenv("GENESIS_AUTH_CLIENT_ID", CLIENT_ID)
    monkeypatch.delenv("GENESIS_AUTH_SCOPES", raising=False)
    monkeypatch.delenv("GENESIS_ENV_CONFIG_PATH", raising=False)
    monkeypatch.setenv("WORKPAL_GOVERNANCE_SEAL_KEY", base64.urlsafe_b64encode(b"k" * 32).decode())
    monkeypatch.setenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", str(tmp_path / "workpal-governance.json"))
    paths_mod._workspace_base_dir = None
    paths_mod.reset_path_caches()
    reset_genesis_auth_config()
    reset_release_config_cache()
    reset_governance_service()
    yield tmp_path
    reset_governance_service()
    reset_release_config_cache()
    reset_genesis_auth_config()
    paths_mod.reset_path_caches()
    paths_mod._workspace_base_dir = None


def _write_release(tmp_path: Path, payload: dict[str, Any] | None = None) -> GovernanceReleaseConfig:
    path = tmp_path / "workpal-governance.json"
    path.write_text(json.dumps(payload if payload is not None else _release_payload()), encoding="utf-8")
    reset_release_config_cache()
    return load_release_config(refresh=True)


def _seed_session(
    *,
    login_ref: str | None = None,
    generation: str = "gen-1",
    login_at: float | None = None,
    pending: bool = True,
    login_seq: int = 0,
    client_ref: str = "",
    verified_tenant: str = "",
    verified_user: str = "",
    scope: str = AUDIT_SCOPE,
    authoritative: bool = True,
) -> GenesisSessionRecord:
    now = time.time()
    record = GenesisSessionRecord(
        issuer=ISSUER,
        client_id=CLIENT_ID,
        access_token="fake-access-token",
        refresh_token="fake-refresh-token",
        scope=scope,
        expires_at=now + 3600,
        obtained_at=now,
        login_generation=generation,
        user=GenesisUserProfile(sub="sub-1", tenant_id=TENANT_ID),
        governance_login_ref=login_ref if login_ref is not None else LOGIN_REF,
        governance_login_at=login_at if login_at is not None else now,
        governance_pending=pending,
        governance_login_seq=login_seq,
        governance_client_ref=client_ref,
        governance_verified_tenant_id=verified_tenant,
        governance_verified_user_id=verified_user,
        governance_scope_authoritative=authoritative,
    )
    GenesisSessionStore().save(record)
    return record


class FakePlatform:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any]] = []
        self.user_id = USER_ID
        self.tenant_id = TENANT_ID
        self.me_fail = False
        self.context_mode = "ready"
        self.notice_ref = "77777777-7777-4777-8777-777777777777"
        self.notice_revision = 2
        self.allowed_surfaces = ["workbench", "main_chat"]
        self.required_receipt = "central"
        self.health_enabled = False
        self.min_build = 1
        self.allow_personal_pool = False
        self.hold_kinds: set[str] = set()
        self.fail_events_status: int | None = None
        self.stream_id = STREAM_ID
        self.revision = 3
        self.login_response_status = "stored"
        self.login_conflict_code: str | None = None
        self.denied_apps: set[str] = set()
        self.task_window_override: dict[str, Any] | None = None
        self.fail_task_review_status: int | None = None
        self.stream_events: dict[str, dict[int, dict[str, Any]]] = {}
        self.stream_tasks: dict[tuple[str, str], dict[str, Any]] = {}
        self.stream_health_seq: dict[str, int] = {}
        self.force_health_conflict = False

    def _stream_ack_through(self, sid: str) -> int:
        events = self.stream_events.get(sid) or {}
        ack = 0
        while (ack + 1) in events:
            ack += 1
        return ack

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        self.requests.append((request.method, path, body))
        if path == "/api/model-gateway/v1/me":
            if self.me_fail:
                return httpx.Response(503, json={"error": {"code": "GOVERNANCE_UNAVAILABLE"}})
            return httpx.Response(
                200,
                json={
                    "id": self.user_id,
                    "username": "user",
                    "tenant_id": self.tenant_id,
                    "tenant_name": "Test Tenant",
                },
            )
        if path == "/api/workpal-audit/v1/logins":
            if self.login_conflict_code:
                return httpx.Response(409, json={"error": {"code": self.login_conflict_code}})
            return httpx.Response(
                200,
                json={
                    "login_ref": body["login_ref"],
                    "status": self.login_response_status,
                    "received_at": _utc(),
                    "admission_mode": "account",
                    "assurance": "reported",
                },
            )
        if path == "/api/workpal-audit/v1/context":
            return self._context_response(body)
        if path == "/api/workpal-audit/v1/events":
            return self._events_response(body)
        if path == "/api/workpal-audit/v1/health":
            sid = str(body["stream_id"])
            seq = int(body["health_seq"])
            if self.force_health_conflict:
                return httpx.Response(409, json={"error": {"code": "VERSION_CONFLICT"}})
            prev = self.stream_health_seq.get(sid, 0)
            if seq > prev:
                self.stream_health_seq[sid] = seq
            return httpx.Response(200, json={"accepted_at": _utc(), "health_seq": self.stream_health_seq.get(sid, seq)})
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    def _context_response(self, body: dict[str, Any]) -> httpx.Response:
        if self.context_mode == "paused":
            return httpx.Response(200, json={"state": "paused", "mode": "paused", "reason_code": "POLICY_DENIED", "server_time": _utc()})

        resume_task_ref = body.get("resume_task_ref")
        resume_stream_id = body.get("resume_stream_id")
        if resume_task_ref is not None:
            if not resume_stream_id or any(body.get(k) is not None for k in ("notice_ref", "notice_revision", "applied_revision")):
                return httpx.Response(422, json={"error": {"code": "INVALID_REQUEST"}})
            if self.fail_task_review_status is not None:
                return httpx.Response(self.fail_task_review_status, json={"error": {"code": "INVALID_REQUEST"}})
            task_state = self.stream_tasks.get((str(resume_stream_id), str(resume_task_ref)))
            if task_state is None:
                return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})
            surface = task_state.get("surface")
            app_key = task_state.get("app_key")
            if surface not in self.allowed_surfaces or (app_key and app_key in self.denied_apps) or task_state.get("receipt"):
                return httpx.Response(
                    200,
                    json={
                        "state": "replay_only",
                        "mode": "managed",
                        "admission_mode": "account",
                        "stream_id": str(resume_stream_id),
                        "revision": self.revision,
                        "protocol": 1,
                        "ack_through": self._stream_ack_through(str(resume_stream_id)),
                        "replay_until": _utc(3600),
                        "server_time": _utc(),
                        "allowed_kinds": ["task.finished", "ui.receipt", "policy.decision"],
                    },
                )
            if task_state.get("finished") == "generated":
                tw_phase = "deliver"
            elif task_state.get("finished") is None:
                tw_phase = "execute"
            else:
                return httpx.Response(
                    200,
                    json={
                        "state": "replay_only",
                        "mode": "managed",
                        "admission_mode": "account",
                        "stream_id": str(resume_stream_id),
                        "revision": self.revision,
                        "protocol": 1,
                        "ack_through": self._stream_ack_through(str(resume_stream_id)),
                        "replay_until": _utc(3600),
                        "server_time": _utc(),
                        "allowed_kinds": ["task.finished", "ui.receipt", "policy.decision"],
                    },
                )
            task_window = (
                dict(self.task_window_override)
                if self.task_window_override is not None
                else {"task_ref": str(resume_task_ref), "phase": tw_phase, "until": _utc(600)}
            )
            payload = self._build_ready_payload(body, stream_id=str(resume_stream_id))
            if task_window:
                payload["task_window"] = task_window
            return httpx.Response(200, json=payload)

        if self.context_mode == "replay":
            return httpx.Response(
                200,
                json={
                    "state": "replay_only",
                    "mode": "managed",
                    "admission_mode": "account",
                    "stream_id": self.stream_id,
                    "revision": self.revision,
                    "protocol": 1,
                    "ack_through": self._stream_ack_through(self.stream_id),
                    "replay_until": _utc(3600),
                    "server_time": _utc(),
                    "allowed_kinds": ["task.finished", "ui.receipt", "policy.decision"],
                },
            )
        if self.context_mode == "notice" and not body.get("notice_ref"):
            return httpx.Response(
                200,
                json={
                    "state": "notice_required",
                    "admission_mode": "account",
                    "notice_revision": self.notice_revision,
                    "notice_ref": self.notice_ref,
                    "notice": {
                        "title": "平台告知",
                        "controller": "单位",
                        "contact": "服务台",
                        "purpose": "审计",
                        "recipients": "管理员",
                        "collected_scope": "登录与任务",
                        "retention_summary": "按规则",
                        "visible_roles": "管理员",
                        "rights_channel": "服务台",
                    },
                },
            )
        return httpx.Response(200, json=self._build_ready_payload(body, stream_id=self.stream_id))

    def _build_ready_payload(self, body: dict[str, Any], *, stream_id: str) -> dict[str, Any]:
        return {
            "state": "ready",
            "mode": "managed",
            "admission_mode": "account",
            "protocol": 1,
            "stream_id": stream_id,
            "login_ref": body["login_ref"],
            "client_ref": body["client_ref"],
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "organization_id": str(uuid.uuid4()),
            "revision": self.revision,
            "notice_revision": self.notice_revision,
            "allowed_surfaces": self.allowed_surfaces,
            "min_build": self.min_build,
            "allow_personal_pool": self.allow_personal_pool,
            "body_mode": "off",
            "required_receipt": self.required_receipt,
            "health_enabled": self.health_enabled,
            "expires_at": _utc(300),
            "accept_until": _utc(28800),
            "replay_until": _utc(86400),
            "server_time": _utc(),
            "health_seq": self.stream_health_seq.get(stream_id, 0),
            "ack_through": self._stream_ack_through(stream_id),
            "limits": {
                "context_ttl_s": 300,
                "stream_lifetime_s": 28800,
                "task_timeout_s": 600,
                "receipt_window_s": 300,
                "retry_window_s": 86400,
                "max_queue_bytes": 16 * 1024 * 1024,
            },
        }

    def _events_response(self, body: dict[str, Any]) -> httpx.Response:
        if self.fail_events_status:
            return httpx.Response(self.fail_events_status, json={"error": {"code": "GOVERNANCE_UNAVAILABLE"}})
        sid = str(body["stream_id"])
        stored_map = self.stream_events.setdefault(sid, {})
        items = []
        for event in body.get("events", []):
            seq = int(event["seq"])
            if event.get("kind") in self.hold_kinds:
                items.append({"event_id": event["event_id"], "seq": seq, "status": "retry", "code": None})
                continue
            existing = stored_map.get(seq)
            if existing is not None:
                status = "duplicate" if existing.get("event_id") == event["event_id"] else "rejected"
                items.append({"event_id": event["event_id"], "seq": seq, "status": status, "code": None if status == "duplicate" else "CONFLICT"})
                continue
            stored_map[seq] = dict(event)
            kind = event.get("kind")
            task_ref = event.get("task_ref")
            if kind == "task.accepted" and task_ref:
                self.stream_tasks[(sid, str(task_ref))] = {
                    "surface": event.get("surface"),
                    "app_key": event.get("app_key"),
                    "finished": None,
                    "receipt": None,
                }
            elif kind == "task.finished" and task_ref:
                rec = self.stream_tasks.setdefault((sid, str(task_ref)), {"surface": "main_chat", "app_key": None, "finished": None, "receipt": None})
                rec["finished"] = event.get("result")
            elif kind == "ui.receipt" and task_ref:
                rec = self.stream_tasks.setdefault((sid, str(task_ref)), {"surface": "main_chat", "app_key": None, "finished": None, "receipt": None})
                rec["receipt"] = event.get("result")
            items.append({"event_id": event["event_id"], "seq": seq, "status": "stored", "code": None})
        ack = self._stream_ack_through(sid)
        return httpx.Response(200, json={"stream_id": sid, "ack_through": ack, "items": items})

    def client_factory(self, timeout: float) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler), timeout=timeout)

    def calls(self, path_suffix: str) -> list[Any]:
        return [body for _, path, body in self.requests if path.endswith(path_suffix)]


class FakeCollector:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, profile: LoginProfileConfig, **_: Any) -> Any:
        from jiuwenswarm.genesis_governance.device import DeviceCollection

        self.calls += 1
        return DeviceCollection(
            snapshot={"platform": "windows", "target_key": TARGET_KEY, "build_no": 10, "os_name": "Windows"},
            missing=[{"field": "hostname", "reason": "denied"}] if profile.allows("hostname") else [],
            sampled_at=_dt.datetime.now(_dt.timezone.utc),
            duration_ms=5,
        )


def _make_service(
    platform: FakePlatform,
    collector: FakeCollector | None = None,
    *,
    config: GovernanceReleaseConfig | None = None,
) -> GovernanceService:
    return GovernanceService(
        config=config or load_release_config(),
        http_client_factory=platform.client_factory,
        identity_loader=lambda: FakeIdentity(),
        device_collector=collector or FakeCollector(),
    )


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


def _ready_service(platform: FakePlatform | None = None, tmp_path: Path | None = None, **kwargs: Any):
    _write_release(tmp_path)  # type: ignore[arg-type]
    platform = platform or FakePlatform()
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector, **kwargs)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("state") == "ready")
    return service, platform, collector


# ---------------------------------------------------------------------- C01/C02/C15


def test_ordinary_build_never_collects_or_contacts_platform(governance_env: Path) -> None:
    path = governance_env / "workpal-governance.json"
    path.write_text(json.dumps({"schema_version": 1, "managed": False}), encoding="utf-8")
    reset_release_config_cache()

    calls: list[str] = []

    def forbidden(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(500)

    collector = FakeCollector()
    service = GovernanceService(
        config=load_release_config(refresh=True),
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(forbidden), timeout=timeout),
        identity_loader=lambda: FakeIdentity(),
        device_collector=collector,
    )
    service.resume_if_needed()
    service.notify_session_changed()
    assert service.status() == {"managed": False, "mode": "ordinary", "state": "ordinary"}
    admission = service.admit_task(surface="main_chat", local_key="k", fingerprint="f")
    assert admission.managed is False and admission.allowed is True
    assert service.finish_task("x", result="generated", duration_ms=1) is False
    assert service.prepare_app_open("app_x") is None
    assert service.current_managed_stream() == ""
    assert collector.calls == 0
    assert calls == []
    service.shutdown()


def test_invalid_managed_release_config_fails_closed(governance_env: Path) -> None:
    _write_release(governance_env, {"schema_version": 1, "managed": True, "deployment_id": "bad"})
    platform = FakePlatform()
    service = _make_service(platform)
    service.notify_session_changed()
    status = service.status()
    assert status["state"] == "restricted"
    assert status["error_code"]
    assert platform.requests == []
    with pytest.raises(GovernanceDenied):
        service.admit_task(surface="workbench", local_key="k", fingerprint="f", app_key="app_x")
    service.shutdown()


def test_protection_unavailable_blocks_managed_boot(governance_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_release(governance_env)
    monkeypatch.setattr(seal, "protection_status", lambda refresh=False: {"available": False, "scheme": "x", "reason": "OS_PROTECTION_UNAVAILABLE"})
    platform = FakePlatform()
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    assert service.status()["state"] == "restricted"
    assert service.status()["error_code"] == "OS_PROTECTION_UNAVAILABLE"
    assert collector.calls == 0
    assert platform.requests == []
    service.shutdown()


def test_managed_store_rejects_legacy_plaintext_session(governance_env: Path) -> None:
    _write_release(governance_env)
    path = GenesisSessionStore().path
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy = {
        "version": 1,
        "issuer": ISSUER,
        "client_id": CLIENT_ID,
        "access_token": "plain",
        "scope": AUDIT_SCOPE,
        "user": {"sub": "sub-1"},
    }
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert GenesisSessionStore().load() is None


# ---------------------------------------------------------------------- seal & device


def test_seal_roundtrip_and_purpose_binding(governance_env: Path) -> None:
    status = seal.protection_status(refresh=True)
    assert status["available"] is True
    blob = seal.seal_json({"a": "test-marker"}, purpose="unit")
    assert b"test-marker" not in blob
    assert seal.unseal_json(blob, purpose="unit") == {"a": "test-marker"}
    assert seal.unseal_json(blob, purpose="other") is None
    tampered = blob[:-4] + b"AAAA"
    assert seal.unseal_json(tampered, purpose="unit") is None


def test_device_collector_whitelist_projection_and_missing_reasons() -> None:
    profile = LoginProfileConfig(
        profile_revision=1,
        allowed_fields=("platform", "target_key", "build_no", "os_name", "gpus", "displays"),
        asset_fields_enabled=False,
    )
    collection = collect_device_snapshot(profile, identity=FakeIdentity(), electron_info=None, budget_s=1.0)
    assert collection.snapshot["platform"] == "windows"
    assert collection.snapshot["target_key"] == TARGET_KEY
    assert collection.snapshot["build_no"] == 10
    assert set(collection.snapshot) <= set(profile.allowed_fields)
    assert "hostname" not in collection.snapshot and "local_ip" not in collection.snapshot
    assert "asset_tag" not in collection.snapshot and "serial_number" not in collection.snapshot
    reasons = {item["field"]: item["reason"] for item in collection.missing}
    assert reasons.get("gpus") == "unsupported"
    assert reasons.get("displays") == "unsupported"
    for item in collection.missing:
        assert item["reason"] in {"unsupported", "denied", "timeout", "unavailable", "truncated"}


def test_device_collector_requires_verified_install_identity() -> None:
    profile = LoginProfileConfig(profile_revision=1, allowed_fields=("platform", "target_key", "build_no"))
    with pytest.raises(DeviceCollectionError):
        collect_device_snapshot(profile, identity=FakeIdentity(status="missing"), budget_s=0.5)


def test_device_collector_electron_gpu_display_projection() -> None:
    profile = LoginProfileConfig(
        profile_revision=1,
        allowed_fields=("platform", "target_key", "build_no", "gpus", "displays"),
    )
    electron_info = {
        "gpus": [{"vendor": "NVIDIA", "model": "T1000", "driver_version": "550.0", "vram_bytes": 4294967296}],
        "displays": [{"width_px": 1920, "height_px": 1080, "scale_percent": 100, "primary": True}],
    }
    collection = collect_device_snapshot(profile, identity=FakeIdentity(), electron_info=electron_info, budget_s=1.0)
    assert collection.snapshot["gpus"][0]["vendor"] == "NVIDIA"
    assert collection.snapshot["displays"][0]["width_px"] == 1920
    assert not any(item["field"] in {"gpus", "displays"} for item in collection.missing)


# ---------------------------------------------------------------------- C03/C04 login pipeline


def test_login_pipeline_samples_once_and_confirms(governance_env: Path) -> None:
    service, platform, collector = _ready_service(tmp_path=governance_env)
    try:
        assert collector.calls == 1
        logins = platform.calls("/logins")
        assert len(logins) == 1
        body = logins[0]
        assert body["login_ref"] == LOGIN_REF
        assert body["profile_revision"] == 1
        assert set(body["snapshot"]) <= {"platform", "target_key", "build_no", "os_name"}
        assert body["missing"] == []
        session = GenesisSessionStore().load()
        assert session is not None
        assert session.governance_pending is False
        assert session.governance_login_seq == 1
        assert session.governance_verified_tenant_id == TENANT_ID
        assert session.governance_verified_user_id == USER_ID
        assert session.governance_client_ref
        # Re-notifying (refresh/restart) keeps the same login: no second sample/report.
        service.notify_session_changed()
        time.sleep(0.2)
        assert collector.calls == 1
        assert len(platform.calls("/logins")) == 1
    finally:
        service.shutdown()


def test_restart_with_confirmed_login_does_not_resample(governance_env: Path) -> None:
    service, platform, collector = _ready_service(tmp_path=governance_env)
    service.shutdown()
    reset_release_config_cache()
    platform2 = FakePlatform()
    collector2 = FakeCollector()
    service2 = _make_service(platform2, collector2)
    service2.notify_session_changed()
    _wait_until(lambda: service2.status().get("state") == "ready")
    try:
        assert collector2.calls == 0
        assert platform2.calls("/logins") == []
        assert len(platform2.calls("/context")) >= 1
    finally:
        service2.shutdown()


def test_new_login_gets_new_seq_and_sample(governance_env: Path) -> None:
    service, platform, collector = _ready_service(tmp_path=governance_env)
    service.shutdown()
    # Simulate a new native login by the same user (new login_ref/generation, pending session).
    new_ref = "88888888-8888-4888-8888-888888888888"
    _seed_session(login_ref=new_ref, generation="gen-2", pending=True, login_seq=0, client_ref="")
    reset_release_config_cache()
    platform2 = FakePlatform()
    collector2 = FakeCollector()
    service2 = _make_service(platform2, collector2)
    service2.notify_session_changed()
    _wait_until(lambda: service2.status().get("state") == "ready")
    try:
        assert collector2.calls == 1
        session = GenesisSessionStore().load()
        assert session is not None
        assert session.governance_login_seq == 2
        assert len(platform2.calls("/logins")) == 1
    finally:
        service2.shutdown()


def test_login_notice_required_blocks_business_until_ack(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    platform.context_mode = "notice"
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("state") == "notice_required")
    try:
        status = service.status()
        assert status["notice"]["notice_ref"] == platform.notice_ref
        assert status["notice"]["title"] == "平台告知"
        with pytest.raises(GovernanceDenied):
            service.admit_task(surface="workbench", local_key="k", fingerprint="f", app_key="app_x")
        assert service.ack_notice("99999999-9999-4999-8999-999999999999") is False
        assert service.ack_notice(platform.notice_ref) is True
        _wait_until(lambda: service.status().get("state") == "ready")
        contexts = platform.calls("/context")
        assert contexts[-1]["notice_ref"] == platform.notice_ref
        assert contexts[-1]["notice_revision"] == platform.notice_revision
    finally:
        service.shutdown()


def test_audit_scope_missing_blocks_login_sampling(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    collector = FakeCollector()
    _seed_session(scope="openid platform.models.invoke")
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("state") == "blocked")
    try:
        assert service.status()["error_code"] == "AUDIT_SCOPE_MISSING"
        assert collector.calls == 0
        assert platform.calls("/logins") == []
    finally:
        service.shutdown()


def test_unapproved_tenant_blocks_before_hardware(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    platform.tenant_id = OTHER_TENANT_ID
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("state") == "blocked")
    try:
        assert service.status()["error_code"] == "TENANT_NOT_APPROVED"
        assert collector.calls == 0
    finally:
        service.shutdown()


def test_login_timeout_retries_same_sealed_packet(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    platform.fail_events_status = None
    # First /logins attempt fails transiently, then succeeds.
    attempts: list[bytes] = []
    original = platform.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/logins"):
            attempts.append(request.content)
            if len(attempts) == 1:
                return httpx.Response(503, json={"error": {"code": "GOVERNANCE_UNAVAILABLE"}})
        return original(request)

    platform.handler = handler  # type: ignore[method-assign]
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: len(attempts) >= 1)
    assert service.status()["state"] == "login_pending"
    assert login_pending_path().is_file()
    _wait_until(lambda: service.status().get("state") == "ready", timeout=8.0)
    try:
        assert collector.calls == 1
        assert len(attempts) >= 2
        assert attempts[0] == attempts[1]
        assert not login_pending_path().exists()
    finally:
        service.shutdown()


def test_logout_freezes_collection_and_drops_pending(governance_env: Path) -> None:
    service, platform, collector = _ready_service(tmp_path=governance_env)
    try:
        handle_task = service.admit_task(surface="workbench", local_key="wb:1", fingerprint="fp", app_key="app_x")
        handle = service.issue_model_call_handle(handle_task.task_ref)
        assert service.claim_model_handle(handle) is not None
        # Write a stale pending login package to ensure logout drops it.
        service._write_pending_file({"login_ref": LOGIN_REF, "login_generation": "gen-1", "body": {}})
        GenesisSessionStore().clear()
        service.notify_session_changed()
        assert service.status()["state"] == "unauthenticated"
        assert not login_pending_path().exists()
        assert service.claim_model_handle(handle) is None
        with pytest.raises(GovernanceDenied):
            service.admit_task(surface="workbench", local_key="wb:2", fingerprint="fp", app_key="app_x")
    finally:
        service.shutdown()


# ---------------------------------------------------------------------- C05/C06 policy


def test_surface_and_receipt_policy_gates(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    platform.allowed_surfaces = ["workbench"]
    platform.required_receipt = "local"
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("state") == "ready")
    try:
        assert service.surface_allowed("workbench") is True
        assert service.surface_allowed("main_chat") is False
        with pytest.raises(GovernanceDenied) as exc:
            service.admit_task(surface="main_chat", local_key="chat:1", fingerprint="fp")
        assert exc.value.code == "POLICY_DENIED"
        _wait_until(
            lambda: any(
                event.get("kind") == "policy.decision"
                for body in platform.calls("/events")
                for event in body.get("events", [])
            ),
        )
        admission = service.admit_task(surface="workbench", local_key="wb:ok", fingerprint="fp", app_key="app_x")
        assert admission.task_ref
        service.finish_task(admission.task_ref, result="generated", duration_ms=10)
        grant = service.authorize_delivery(admission.task_ref)
        assert grant.allowed and grant.requires_receipt and grant.handle
        assert service.record_receipt(grant.handle, "rendered")["ok"] is True
    finally:
        service.shutdown()


def test_min_build_blocks_ready_work(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    platform.min_build = 99
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("state") == "blocked")
    try:
        assert service.status()["error_code"] == "UPGRADE_REQUIRED"
        with pytest.raises(GovernanceDenied):
            service.admit_task(surface="workbench", local_key="wb:1", fingerprint="fp", app_key="app_x")
    finally:
        service.shutdown()


def test_paused_and_replay_only_states(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    platform.context_mode = "paused"
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("state") == "paused")
    try:
        with pytest.raises(GovernanceDenied) as exc:
            service.admit_task(surface="workbench", local_key="wb:1", fingerprint="fp", app_key="app_x")
        assert exc.value.code == "POLICY_DENIED"
    finally:
        service.shutdown()


def test_policy_decision_and_allow_personal_pool(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    platform.allow_personal_pool = False
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("state") == "ready")
    try:
        assert service.allow_personal_pool() is False
        assert service.record_policy_decision(stage="dispatch", result="blocked", reason_code="POLICY_DENIED") is True
        _wait_until(
            lambda: any(
                event.get("kind") == "policy.decision" and event.get("stage") == "dispatch"
                for body in platform.calls("/events")
                for event in body.get("events", [])
            ),
        )
    finally:
        service.shutdown()


# ---------------------------------------------------------------------- C07/C11 task lifecycle


def test_task_accept_duplicate_conflict_and_central_delivery(governance_env: Path) -> None:
    service, platform, collector = _ready_service(tmp_path=governance_env)
    try:
        first = service.admit_task(surface="workbench", local_key="wb:s:req", fingerprint="fp1", app_key="app_x")
        assert first.allowed and first.task_ref
        duplicate = service.admit_task(surface="workbench", local_key="wb:s:req", fingerprint="fp1", app_key="app_x")
        assert duplicate.duplicate is True and duplicate.task_ref == first.task_ref
        with pytest.raises(GovernanceDenied) as exc:
            service.admit_task(surface="workbench", local_key="wb:s:req", fingerprint="fp2", app_key="app_x")
        assert exc.value.code == "REQUEST_CONFLICT"
        _wait_until(
            lambda: sum(
                1
                for body in platform.calls("/events")
                for event in body.get("events", [])
                if event.get("kind") == "task.accepted"
            )
            == 1,
        )
        # Invalid app key is rejected before any admission.
        with pytest.raises(GovernanceDenied):
            service.admit_task(surface="workbench", local_key="wb:s:req2", fingerprint="fp", app_key="Bad Key!")
        # Central receipt: generated terminal must be confirmed before delivery.
        platform.hold_kinds = {"task.finished"}
        service.finish_task(first.task_ref, result="generated", duration_ms=50)
        denied = service.authorize_delivery(first.task_ref, wait_timeout=0.2)
        assert denied.allowed is False and denied.code == "DELIVERY_PENDING"
        platform.hold_kinds = set()
        # Trigger immediate batch retry by a scheduler wake via a fresh policy decision.
        service.record_policy_decision(stage="delivery", result="blocked", reason_code="OTHER")
        _wait_until(lambda: _task_finished_settled(service, first.task_ref), timeout=6.0)
        grant = service.authorize_delivery(first.task_ref, wait_timeout=2.0)
        assert grant.allowed and grant.handle
        receipt = service.record_receipt(grant.handle, "rendered")
        assert receipt["ok"] is True and receipt["duplicate"] is False
        again = service.record_receipt(grant.handle, "failed")
        assert again["ok"] is True and again["duplicate"] is True and again["result"] == "rendered"
        assert service.record_receipt("unknown-handle-123", "rendered")["ok"] is False
        assert service.authorize_delivery(first.task_ref).allowed is False
    finally:
        service.shutdown()


def _task_finished_settled(service: GovernanceService, task_ref: str) -> bool:
    outbox = service.outbox
    if outbox is None:
        return False
    task = outbox.get_task_by_ref(STREAM_ID, task_ref)
    return task is not None and outbox.event_status(STREAM_ID, task.finished_event_id or "") == "settled"


def test_central_authorize_requires_confirmation_and_receipt_once(governance_env: Path) -> None:
    service, platform, _ = _ready_service(tmp_path=governance_env)
    try:
        admission = service.admit_task(surface="main_chat", local_key="chat:s:1", fingerprint="fp", app_key=None)
        _wait_until(lambda: _accepted_settled(service, admission.task_ref))
        service.finish_task(admission.task_ref, result="generated", duration_ms=5)
        grant = service.authorize_delivery(admission.task_ref, wait_timeout=2.0)
        assert grant.allowed and grant.handle
        # Login switch invalidates the handle for the new identity.
        assert service.record_receipt(grant.handle, "rendered")["ok"] is True
        _wait_until(
            lambda: any(
                event.get("kind") == "ui.receipt"
                for body in platform.calls("/events")
                for event in body.get("events", [])
            ),
        )
    finally:
        service.shutdown()


def _accepted_settled(service: GovernanceService, task_ref: str) -> bool:
    outbox = service.outbox
    if outbox is None:
        return False
    task = outbox.get_task_by_ref(STREAM_ID, task_ref)
    if task is None or not task.accepted_event_id:
        return False
    return outbox.event_status(STREAM_ID, task.accepted_event_id) in {"settled", None}


def test_model_handle_binding_and_revocation(governance_env: Path) -> None:
    service, platform, _ = _ready_service(tmp_path=governance_env)
    try:
        admission = service.admit_task(surface="main_chat", local_key="chat:m:1", fingerprint="fp")
        handle = service.issue_model_call_handle(admission.task_ref)
        claim = service.claim_model_handle(handle)
        assert claim is not None
        assert claim["stream_id"] == STREAM_ID and claim["task_ref"] == admission.task_ref
        assert service.claim_model_handle("bogus") is None
        service.finish_task(admission.task_ref, result="generated", duration_ms=1)
        assert service.claim_model_handle(handle) is None
    finally:
        service.shutdown()


def test_app_open_one_time_ref(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    platform.allowed_surfaces = ["main_chat"]
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("state") == "ready")
    try:
        assert service.prepare_app_open("app_x") is None
        platform.allowed_surfaces = ["workbench"]
        service._context["allowed_surfaces"] = ["workbench"]
        ref = service.prepare_app_open("app_x")
        assert ref
        assert service.record_app_open(ref, "host_opened") is True
        assert service.record_app_open(ref, "host_opened") is False
        assert service.record_app_open(str(uuid.uuid4()), "host_opened") is False
        _wait_until(
            lambda: any(
                event.get("kind") == "app.open" and event.get("app_key") == "app_x"
                for body in platform.calls("/events")
                for event in body.get("events", [])
            ),
        )
    finally:
        service.shutdown()


def test_health_off_sends_nothing_and_on_sends_snapshot(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    platform.health_enabled = False
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("state") == "ready")
    try:
        time.sleep(0.3)
        assert platform.calls("/health") == []
        platform.health_enabled = True
        service._context["health_enabled"] = True
        service._next_health_at = 0.0
        service.record_health_error("agent", "GATEWAY_UNAVAILABLE")
        _wait_until(lambda: len(platform.calls("/health")) >= 1)
        payload = platform.calls("/health")[-1]
        assert payload["health_seq"] >= 1
        assert payload["errors"][0]["code"] == "GATEWAY_UNAVAILABLE"
        assert "message" not in json.dumps(payload)
    finally:
        service.shutdown()


# ---------------------------------------------------------------------- outbox unit tests


def test_outbox_ack_watermark_gap_and_sealed_storage(tmp_path: Path) -> None:
    db = OutboxStore(outbox_path("owner-test"), owner_ref="owner-test")
    try:
        db.upsert_stream(
            {
                "stream_id": STREAM_ID,
                "login_ref": LOGIN_REF,
                "workspace_ref": "ws-1",
                "revision": 3,
                "state": "active",
            }
        )
        task, accepted, created = db.accept_task(
            local_key="wb:1",
            fingerprint="fp",
            stream_id=STREAM_ID,
            surface="main_chat",
            app_key=None,
        )
        assert created and accepted is not None
        second = db.enqueue_event(STREAM_ID, "task.finished", {"task_ref": task.task_ref, "result": "generated", "duration_ms": 1})
        third = db.enqueue_event(STREAM_ID, "ui.receipt", {"task_ref": task.task_ref, "result": "rendered"})
        db_file = outbox_path("owner-test")
        raw_db = db_file.read_bytes() + (db_file.with_name(db_file.name + "-wal").read_bytes() if db_file.with_name(db_file.name + "-wal").exists() else b"")
        assert b"task.finished" in raw_db  # scheduling metadata only
        assert b"generated" not in raw_db  # payload is sealed
        assert b"rendered" not in raw_db
        # Ack seq 2 (task.finished) while seq 1 (accepted) unacked: watermark must not advance.
        db.mark_sending(STREAM_ID, [second.seq])
        summary = db.apply_batch_ack(
            STREAM_ID,
            [{"event_id": second.event_id, "seq": second.seq, "status": "stored", "code": None}],
        )
        assert summary["stored"] == 1
        stream = db.get_stream(STREAM_ID)
        assert stream is not None and stream["ack_through"] == 0
        # Now ack seq 1: watermark advances through 2, stopping before seq 3.
        db.mark_sending(STREAM_ID, [accepted.seq])
        summary2 = db.apply_batch_ack(
            STREAM_ID,
            [{"event_id": accepted.event_id, "seq": accepted.seq, "status": "duplicate", "code": None}],
        )
        assert summary2["duplicate"] == 1
        stream = db.get_stream(STREAM_ID)
        assert stream is not None and stream["ack_through"] == 2
        # Reject seq 3: quarantined gap.
        db.mark_sending(STREAM_ID, [third.seq])
        summary3 = db.apply_batch_ack(
            STREAM_ID,
            [{"event_id": third.event_id, "seq": third.seq, "status": "rejected", "code": "CONFLICT"}],
        )
        assert summary3["rejected"] == 1
        assert db.event_status(STREAM_ID, third.event_id) == "quarantined"
        diag = db.quarantine_diagnostics(STREAM_ID)
        assert diag and diag[0]["code"] == "CONFLICT"
    finally:
        db.close()


def test_outbox_capacity_and_retry_persistence(tmp_path: Path) -> None:
    db = OutboxStore(outbox_path("owner-cap"), owner_ref="owner-cap")
    try:
        db.upsert_stream(
            {"stream_id": STREAM_ID, "login_ref": LOGIN_REF, "workspace_ref": "ws", "revision": 1, "state": "active"}
        )
        event = db.enqueue_event(STREAM_ID, "app.open", {"open_ref": str(uuid.uuid4()), "app_key": "app_x", "result": "host_opened"})
        report = db.capacity_report(1024)
        assert report["used_bytes"] > 0
        db.mark_sending(STREAM_ID, [event.seq])
        db.retry_sending(STREAM_ID, [event.seq], delay_s=0.0, code="NETWORK_ERROR")
        batch = db.pending_batches(limit_streams=2, now=time.time() + 1)
        assert batch and batch[0][2][0].event_id == event.event_id
        # Sending state left by a crashed process returns to pending on reopen.
        db.mark_sending(STREAM_ID, [event.seq])
    finally:
        db.close()
    reopened = OutboxStore(outbox_path("owner-cap"), owner_ref="owner-cap")
    try:
        batches = reopened.pending_batches(limit_streams=2, now=time.time() + 1)
        assert batches and batches[0][2][0].seq == event.seq
    finally:
        reopened.close()


def test_outbox_conflicting_fingerprint_rejected(tmp_path: Path) -> None:
    db = OutboxStore(outbox_path("owner-conflict"), owner_ref="owner-conflict")
    try:
        db.upsert_stream(
            {"stream_id": STREAM_ID, "login_ref": LOGIN_REF, "workspace_ref": "ws", "revision": 1, "state": "active"}
        )
        db.accept_task(local_key="k", fingerprint="fp1", stream_id=STREAM_ID, surface="main_chat", app_key=None)
        with pytest.raises(OutboxConflict):
            db.accept_task(local_key="k", fingerprint="fp2", stream_id=STREAM_ID, surface="main_chat", app_key=None)
    finally:
        db.close()


def test_identity_refs_are_monotonic_and_random(governance_env: Path) -> None:
    client_ref, seq1 = reserve_login_identity(DEPLOYMENT_ID, TENANT_ID, USER_ID)
    client_ref2, seq2 = reserve_login_identity(DEPLOYMENT_ID, TENANT_ID, USER_ID)
    assert client_ref == client_ref2
    assert (seq1, seq2) == (1, 2)
    from jiuwenswarm.genesis_governance.identity import get_governance_auth_dir

    sealed = (get_governance_auth_dir() / "client_state.sealed").read_bytes()
    assert client_ref.encode() not in sealed


# ---------------------------------------------------------------------- gating & gates


def test_workbench_gate_admission_and_delivery(governance_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.genesis_governance import gating, service as service_mod
    from jiuwenswarm.genesis_governance.gating import (
        admit_workbench_turn,
        finalize_workbench_terminal,
    )

    _write_release(governance_env)
    platform = FakePlatform()
    platform.required_receipt = "local"
    collector = FakeCollector()
    _seed_session()
    svc = _make_service(platform, collector)
    monkeypatch.setattr(service_mod, "_DEFAULT_SERVICE", svc)
    svc.notify_session_changed()
    _wait_until(lambda: svc.status().get("state") == "ready")
    try:
        admission = admit_workbench_turn("wb_1", "req_12345678", "app_x", "fingerprint-1")
        assert admission.managed and admission.task_ref and admission.model_handle
        ctx = admission.context("workbench")
        token = set_task_context(ctx)
        try:
            assert current_task_context().model_handle == admission.model_handle
        finally:
            reset_task_context(token)
        duplicate = admit_workbench_turn("wb_1", "req_12345678", "app_x", "fingerprint-1")
        assert duplicate.duplicate is True and duplicate.task_ref == admission.task_ref
        ev_type, ev_data, suppress = finalize_workbench_terminal(
            admission.task_ref,
            "turn.done",
            {"wb_session_id": "wb_1", "turn_id": "wbt_1", "verification": {"status": "reply"}},
            120,
        )
        assert ev_type == "turn.done" and suppress is False
        assert ev_data.get("governance_receipt_handle")
        # Policy denial error maps to blocked without a receipt.
        blocked_type, blocked_data, blocked_suppress = finalize_workbench_terminal(
            admission.task_ref,
            "turn.error",
            {"code": "GOVERNANCE_POLICY_DENIED", "wb_session_id": "wb_1", "turn_id": "wbt_2"},
            10,
        )
        assert blocked_type == "turn.error" and blocked_suppress is False
        with pytest.raises(Exception) as exc:
            admit_workbench_turn("wb_2", "req_abcdefgh", "Bad Key!", "fp")
        assert getattr(exc.value, "code", "") == "GOVERNANCE_APPLICATION_REQUIRED"
    finally:
        svc.shutdown()


def test_main_chat_gate_admission_and_continuation(governance_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.genesis_governance import main_chat_gate, service as service_mod

    _write_release(governance_env)
    platform = FakePlatform()
    platform.required_receipt = "local"
    collector = FakeCollector()
    _seed_session()
    svc = _make_service(platform, collector)
    monkeypatch.setattr(service_mod, "_DEFAULT_SERVICE", svc)
    svc.notify_session_changed()
    _wait_until(lambda: svc.status().get("state") == "ready")

    @dataclass
    class FakeRequest:
        req_method: Any
        params: dict[str, Any]
        session_id: str
        request_id: str = "req-1"

    async def _run() -> None:
        request = FakeRequest(
            req_method=ReqMethod.CHAT_SEND,
            params={"content": "hello", "mode": "agent", "submission_id": "sub-1"},
            session_id="sess-1",
        )
        turn = await main_chat_gate.prepare_chat_turn(request)
        assert turn is not None and turn.finalize is True
        assert current_task_context() is not None
        # waiting_user keeps task open; answer continuation completes it.
        allowed, _ = await main_chat_gate.finish_chat_turn(turn, "waiting_user")
        assert allowed is True
        main_chat_gate.release_chat_turn(turn)
        steer = FakeRequest(
            req_method=ReqMethod.CHAT_SEND,
            params={"content": "more", "mode": "agent", "input_mode": "steer"},
            session_id="sess-1",
        )
        cont = await main_chat_gate.prepare_chat_turn(steer)
        assert cont is not None and cont.finalize is False
        main_chat_gate.release_chat_turn(cont)
        answer = FakeRequest(
            req_method=ReqMethod.CHAT_ANSWER,
            params={"content": "answer"},
            session_id="sess-1",
        )
        answer_turn = await main_chat_gate.prepare_chat_turn(answer)
        assert answer_turn is not None and answer_turn.finalize is True
        allowed, _ = await main_chat_gate.finish_chat_turn(answer_turn, "succeeded")
        assert allowed is True
        main_chat_gate.release_chat_turn(answer_turn)

    try:
        asyncio.run(_run())
        _wait_until(
            lambda: any(
                event.get("kind") == "task.accepted" and event.get("surface") == "main_chat"
                for body in platform.calls("/events")
                for event in body.get("events", [])
            ),
        )
    finally:
        svc.shutdown()


def test_model_bridge_filters_personal_models(governance_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.genesis_governance import model_bridge

    _write_release(governance_env)
    models = [
        {"id": "org-model", "resource_scope": "tenant"},
        {"id": "my-model", "resource_scope": "user"},
        {"id": "legacy-user", "owned_by": "user"},
    ]
    monkeypatch.setattr(model_bridge, "policy_allows_personal_pool", lambda: False)
    assert [item["id"] for item in model_bridge.filter_managed_models(models)] == ["org-model"]
    monkeypatch.setattr(model_bridge, "policy_allows_personal_pool", lambda: True)
    assert len(model_bridge.filter_managed_models(models)) == 3


# ---------------------------------------------------------------------- health helpers & routes


def test_health_aggregator_buckets_and_limits() -> None:
    agg = HealthAggregator()
    for _ in range(5):
        agg.record_error("agent", "GATEWAY_UNAVAILABLE")
    agg.record_error("web", "OTHER")
    agg.record_error("desktop", "AUDIT_UNAVAILABLE")
    agg.record_error("model_proxy", "QUEUE_PRESSURE")
    snapshot = agg.build_snapshot(phase="ready", pending_count=60, latency_ms=2500)
    assert snapshot["pending_bucket"] == "51_500"
    assert snapshot["latency_bucket"] == "1_5s"
    assert len(snapshot["errors"]) == 3
    assert snapshot["other_count"] >= 1
    assert snapshot["result"] in {"degraded", "failed"}
    assert latency_bucket(200) == "lt_1s" and latency_bucket(9000) == "gt_5s"
    assert pending_bucket(0) == "empty" and pending_bucket(5) == "1_50"


class FakeHandler:
    def __init__(self, method: str, path: str, body: dict[str, Any] | None = None, *, headers: dict[str, str] | None = None):
        self.command = method
        self.path = path
        self.headers = {"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000", "Content-Length": "0"}
        if headers:
            self.headers.update(headers)
        self._body = json.dumps(body or {}).encode() if body is not None else b""
        if body is not None:
            self.headers["Content-Length"] = str(len(self._body))
        import io

        self.rfile = io.BytesIO(self._body)
        self.wfile = io.BytesIO()
        self.status = 0
        self.response_headers: dict[str, str] = {}
        self._json: dict[str, Any] | None = None

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, key: str, value: str) -> None:
        self.response_headers[key] = value

    def end_headers(self) -> None:
        pass


def test_web_governance_route_ordinary_status_and_validation(governance_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.genesis_governance import routes as gov_routes

    # Ordinary build answers locally without touching the agent server.
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    reset_release_config_cache()
    handler = FakeHandler("GET", "/api/genesis/governance/status")
    assert dispatch_genesis_governance_request(handler, urlparse(handler.path)) is True
    assert handler.status == 200
    data = json.loads(handler.wfile.getvalue().decode())
    assert data == {"managed": False, "mode": "ordinary", "state": "ordinary"}

    monkeypatch.setenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", str(governance_env / "workpal-governance.json"))
    _write_release(governance_env)
    forwarded: list[tuple[str, str, Any]] = []
    monkeypatch.setattr(gov_routes, "forward_public", lambda method, sub, payload, timeout=5.0: (forwarded.append((method, sub, payload)) or 200, {"state": "ready"}))
    # Cross-origin POST is rejected.
    bad = FakeHandler(
        "POST",
        "/api/genesis/governance/notice/ack",
        {"notice_ref": "77777777-7777-4777-8777-777777777777"},
        headers={"Origin": "http://evil.example", "Host": "127.0.0.1:8000"},
    )
    assert dispatch_genesis_governance_request(bad, urlparse(bad.path)) is True
    assert bad.status == 403
    # Invalid DTO rejected locally.
    invalid = FakeHandler("POST", "/api/genesis/governance/receipt", {"receipt_handle": "short", "result": "rendered"})
    assert dispatch_genesis_governance_request(invalid, urlparse(invalid.path)) is True
    assert invalid.status == 400
    # Valid ack forwards.
    ok = FakeHandler("POST", "/api/genesis/governance/notice/ack", {"notice_ref": "77777777-7777-4777-8777-777777777777"})
    assert dispatch_genesis_governance_request(ok, urlparse(ok.path)) is True
    assert ok.status == 200 and forwarded and forwarded[0][1] == "/notice/ack"


def test_main_chat_errormap_response() -> None:
    from jiuwenswarm.genesis_governance import main_chat_gate

    code, message = main_chat_gate.governance_error_payload("POLICY_UNAVAILABLE")
    assert code == "GOVERNANCE_POLICY_UNAVAILABLE"
    assert "策略" in message


def test_transient_policy_unavailable_recovers_on_retry(governance_env: Path) -> None:
    _write_release(governance_env)
    platform = FakePlatform()
    original = platform.handler
    state = {"failed_once": False}

    attempts = {"context": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/context"):
            attempts["context"] += 1
            if not state["failed_once"]:
                state["failed_once"] = True
                return httpx.Response(503, json={"error": {"code": "GOVERNANCE_UNAVAILABLE"}})
        return original(request)

    platform.handler = handler  # type: ignore[method-assign]
    collector = FakeCollector()
    _seed_session()
    service = _make_service(platform, collector)
    service.notify_session_changed()
    _wait_until(lambda: service.status().get("error_code") == "POLICY_UNAVAILABLE")
    _wait_until(lambda: service.status().get("state") == "ready", timeout=8.0)
    try:
        assert attempts["context"] >= 2
    finally:
        service.shutdown()


def test_main_chat_duplicate_submission_does_not_execute(governance_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.genesis_governance import main_chat_gate, service as service_mod

    _write_release(governance_env)
    platform = FakePlatform()
    platform.required_receipt = "local"
    collector = FakeCollector()
    _seed_session()
    svc = _make_service(platform, collector)
    monkeypatch.setattr(service_mod, "_DEFAULT_SERVICE", svc)
    svc.notify_session_changed()
    _wait_until(lambda: svc.status().get("state") == "ready")

    @dataclass
    class FakeRequest:
        req_method: Any
        params: dict[str, Any]
        session_id: str
        request_id: str = "req-dup"

    async def _run() -> None:
        request = FakeRequest(
            req_method=ReqMethod.CHAT_SEND,
            params={"content": "hello", "mode": "agent", "submission_id": "dup-sub"},
            session_id="sess-dup",
        )
        first = await main_chat_gate.prepare_chat_turn(request)
        assert first is not None
        main_chat_gate.release_chat_turn(first)
        # Same submission retried before completion must not start a second business execution.
        with pytest.raises(RuntimeError) as exc:
            await main_chat_gate.prepare_chat_turn(request)
        assert getattr(exc.value, "governance_code", "") == "GOVERNANCE_REQUEST_CLOSED"

    try:
        asyncio.run(_run())
    finally:
        svc.shutdown()


def test_main_chat_local_mode_admits_and_finishes_async_without_blocking(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Standard local mode admits main_chat asynchronously without waiting for /events ACK or buffering."""
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.genesis_governance import gating, main_chat_gate, service as service_mod

    _write_release(governance_env)
    platform = FakePlatform()
    platform.required_receipt = "local"
    platform.health_enabled = True
    collector = FakeCollector()
    _seed_session()
    svc = _make_service(platform, collector)
    monkeypatch.setattr(service_mod, "_DEFAULT_SERVICE", svc)
    svc.notify_session_changed()
    _wait_until(lambda: svc.status().get("state") == "ready")

    @dataclass
    class FakeRequest:
        req_method: Any
        params: dict[str, Any]
        session_id: str
        request_id: str = "req-async-local"

    async def _run() -> None:
        # Hold task.accepted on platform; local mode must still admit and finish immediately!
        platform.hold_kinds = {"task.accepted"}
        request = FakeRequest(
            req_method=ReqMethod.CHAT_SEND,
            params={"content": "async hello", "mode": "agent", "submission_id": "async-sub-1"},
            session_id="sess-async-local",
        )
        t0 = time.monotonic()
        turn = await main_chat_gate.prepare_chat_turn(request)
        assert turn is not None
        assert turn.required_receipt == "local"
        assert turn.requires_buffered_delivery is False
        assert (time.monotonic() - t0) < 1.5

        grant = await main_chat_gate.finish_chat_turn(turn, "succeeded", request_id="req-async-local")
        assert grant.allowed is True
        assert grant.handle
        main_chat_gate.release_chat_turn(turn)

        # Record a bounded diagnostic health error and verify it flows into health snapshot
        # and pulls the next health report forward from the long 30-min steady-state cadence.
        svc._next_health_at = time.monotonic() + 1800.0
        gating.record_governance_health_error("workbench", "DEPENDENCY_DOWN")
        assert svc._next_health_at <= time.monotonic() + 31.0
        snap = svc._health.build_snapshot(phase="ready", pending_count=0)
        assert any(e["component"] == "workbench" and e["code"] == "DEPENDENCY_DOWN" for e in snap["errors"])

        # Release hold: background flusher eventually delivers both task.accepted and task.finished.
        platform.hold_kinds = set()
        svc._wake.set()

    try:
        asyncio.run(_run())
        _wait_until(
            lambda: any(
                ev.get("kind") == "task.accepted" and ev.get("surface") == "main_chat"
                for body in platform.calls("/events")
                for ev in body.get("events", [])
            )
            and any(
                ev.get("kind") == "task.finished" and ev.get("result") == "generated"
                for body in platform.calls("/events")
                for ev in body.get("events", [])
            ),
        )
    finally:
        svc.shutdown()


def test_workbench_async_local_targeted_expert_isolation_and_digital_employee_surface(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify:
    1. Workbench in local mode admits/dispatches/delivers asynchronously without /events ACK or /context RTTs.
    2. Targeted expert and owner main_chat on the same session_id stay isolated and clean up reg locks.
    3. Independent digital_employee surface admits asynchronously, mints surface-tagged handles, and enforces model policy.
    """
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.genesis_governance import (
        context as gov_context,
        gating,
        main_chat_gate,
        model_bridge,
        service as service_mod,
    )
    from jiuwenswarm.server.runtime.model_transport import _prepare_governed_call_kwargs
    from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig

    _write_release(governance_env)
    platform = FakePlatform()
    platform.required_receipt = "local"
    platform.allowed_surfaces = ["workbench", "main_chat", "digital_employee"]
    collector = FakeCollector()
    _seed_session()
    svc = _make_service(platform, collector)
    monkeypatch.setattr(service_mod, "_DEFAULT_SERVICE", svc)
    svc.notify_session_changed()
    _wait_until(lambda: svc.status().get("state") == "ready")

    @dataclass
    class FakeRequest:
        req_method: Any
        params: dict[str, Any]
        session_id: str
        request_id: str

    async def _run() -> None:
        # Hold task.accepted so any synchronous /events wait would hang.
        platform.hold_kinds = {"task.accepted"}
        ctx_calls_before = len(platform.calls("/context"))

        # 1. Workbench local mode: reserve -> commit -> claim -> model handle -> finalize without RTTs
        reserved = gating.reserve_workbench_turn("wb_async_1", "req_wb_1", "crm_app", "fp-wb")
        assert reserved.allowed and reserved.owner_token
        committed = gating.commit_workbench_turn_accepted("wb_async_1", "req_wb_1", reserved.owner_token, app_id="crm_app")
        assert committed.allowed and committed.required_receipt == "local"
        gating.claim_workbench_turn_dispatch(committed.stream_id, committed.task_ref, reserved.owner_token)

        wb_handle = svc.issue_model_call_handle(
            committed.task_ref,
            stream_id=committed.stream_id,
            target_model="qwen-max",
            purpose="chat",
            owner_token=reserved.owner_token,
        )
        managed, wb_headers, wb_err = model_bridge.claim_task_headers(wb_handle, target_model="qwen-max", purpose="chat")
        assert managed is True and wb_err == ""
        assert wb_headers[model_bridge.HEADER_SURFACE] == "workbench"
        assert wb_headers[model_bridge.HEADER_APP] == "crm_app"

        ev_type, ev_data, suppress = gating.finalize_workbench_terminal(
            committed.task_ref,
            "turn.done",
            {"wb_session_id": "wb_async_1", "turn_id": "t1"},
            25,
            stream_id=committed.stream_id,
        )
        assert ev_type == "turn.done" and suppress is False and ev_data.get("governance_receipt_handle")
        assert len(platform.calls("/context")) == ctx_calls_before

        # 2. Targeted expert isolation on the same session_id + reg lock cleanup
        owner_req = FakeRequest(
            req_method=ReqMethod.CHAT_SEND,
            params={"content": "owner question", "mode": "agent", "submission_id": "sub-owner-1"},
            session_id="shared-sess-1",
            request_id="req-owner-1",
        )
        expert_req = FakeRequest(
            req_method=ReqMethod.CHAT_SEND,
            params={
                "content": "expert question",
                "mode": "agent",
                "target_team_id": "team-alpha",
                "submission_id": "sub-expert-1",
            },
            session_id="shared-sess-1",
            request_id="req-expert-1",
        )
        owner_turn = await main_chat_gate.prepare_chat_turn(owner_req)
        expert_turn = await main_chat_gate.prepare_chat_turn(expert_req)
        assert owner_turn is not None and expert_turn is not None
        assert owner_turn.scope_key == "shared-sess-1"
        assert expert_turn.scope_key == "shared-sess-1::organization::team-alpha"
        assert owner_turn.task_ref != expert_turn.task_ref
        assert len(main_chat_gate._SESSION_REG_LOCKS) == 0

        await main_chat_gate.finish_chat_turn(owner_turn, "succeeded", request_id="req-owner-1")
        main_chat_gate.release_chat_turn(owner_turn)
        await main_chat_gate.finish_chat_turn(expert_turn, "succeeded", request_id="req-expert-1")
        main_chat_gate.release_chat_turn(expert_turn)

        # 3. Independent digital_employee surface: async admit + pooled model header injection + finish
        de_adm = gating.admit_digital_employee_turn("agent-01", "de-sess-1", "exec-01", "fp-de-1")
        assert de_adm.managed and de_adm.allowed and de_adm.surface == "digital_employee"
        assert de_adm.required_receipt == "local"

        proxy_base = "http://127.0.0.1:18999/api/genesis/model-proxy/v1"
        monkeypatch.setattr(
            "jiuwenswarm.genesis_models.proxy_state.get_local_proxy_config",
            lambda: (proxy_base, "local-key"),
        )
        token = gov_context.set_task_context(de_adm.context("digital_employee"))
        try:
            call_kwargs = _prepare_governed_call_kwargs(
                ModelClientConfig(client_provider="OpenAI", api_key="local-key", api_base=proxy_base),
                ModelRequestConfig(model_name="deepseek-chat"),
                {},
            )
            local_handle = call_kwargs["custom_headers"][model_bridge.HEADER_LOCAL_CALL]
            de_managed, de_headers, de_err = model_bridge.claim_task_headers(
                local_handle,
                target_model="deepseek-chat",
                purpose="chat",
            )
            assert de_managed is True and de_err == ""
            assert de_headers[model_bridge.HEADER_SURFACE] == "digital_employee"
            assert model_bridge.HEADER_APP not in de_headers
            # Third-party direct model remains blocked when allow_personal_pool=False
            with pytest.raises(RuntimeError, match="GOVERNANCE_LOCAL_MODEL_BLOCKED"):
                _prepare_governed_call_kwargs(
                    ModelClientConfig(client_provider="OpenAI", api_key="k", api_base="https://api.openai.com/v1"),
                    ModelRequestConfig(model_name="gpt-4o"),
                    {},
                )
        finally:
            gov_context.reset_task_context(token)

        assert gating.finalize_digital_employee_terminal(de_adm.task_ref, "completed", 40, stream_id=de_adm.stream_id)
        assert len(platform.calls("/context")) == ctx_calls_before

        # Release hold and verify all three surfaces flush to platform outbox
        platform.hold_kinds = set()
        svc._wake.set()

    try:
        asyncio.run(_run())
        _wait_until(
            lambda: {
                ev.get("surface")
                for body in platform.calls("/events")
                for ev in body.get("events", [])
                if ev.get("kind") == "task.accepted"
            }
            >= {"workbench", "main_chat", "digital_employee"},
        )
    finally:
        svc.shutdown()
