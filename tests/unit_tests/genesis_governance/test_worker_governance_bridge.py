"""Regression tests for lightweight non-blocking governance audit (no per-call handles, no buffering, no ui.receipt)."""

from __future__ import annotations

import datetime as _dt
import io
import json
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from jiuwenswarm.genesis_auth.store import GenesisSessionRecord, GenesisSessionStore, GenesisUserProfile
from jiuwenswarm.genesis_governance import (
    agent_routes,
    config as gov_config,
    gating,
    model_bridge,
    remote as gov_remote,
    service as gov_service,
)
from jiuwenswarm.genesis_governance.device import DeviceCollection
from jiuwenswarm.genesis_governance.identity import read_or_create_internal_secret
from jiuwenswarm.genesis_models.proxy import GenesisModelProxy
from jiuwenswarm.server.runtime.model_transport import build_runtime_model
from openjiuwen.core.foundation import llm
from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig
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


def _seed_track_a_session(mode: str = "managed") -> GenesisSessionRecord:
    now = time.time()
    rec = GenesisSessionRecord(
        issuer="http://127.0.0.1:9100/genesis-auth",
        client_id="genesis-workpal-native",
        access_token="tok-lite-gov",
        refresh_token="ref-lite-gov",
        id_token="id-lite-gov",
        token_type="Bearer",
        scope="openid profile offline_access platform.models.invoke platform.workpal.audit.write",
        expires_at=now + 3600,
        obtained_at=now,
        auth_time=now,
        auth_session_id="sid-lite-gov",
        login_generation="gen-lite-gov",
        user=GenesisUserProfile(sub=USER_ID, username="alice", tenant_id=TENANT_ID),
        governance_scope_authoritative=True,
        governance_login_ref=LOGIN_REF,
        governance_login_at=now,
        governance_pending=False,
        governance_session_mode=mode,
    )
    GenesisSessionStore().save(rec)
    return rec


def _start_ready_track_a_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[gov_service.GovernanceService, TestClient]:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    _seed_track_a_session(mode="managed")

    def _collector(*_args: Any, **_kwargs: Any) -> DeviceCollection:
        return DeviceCollection(
            snapshot={"platform": "windows", "target_key": TARGET_KEY, "build_no": 100},
            missing=[],
            sampled_at=_dt.datetime.now(_dt.timezone.utc),
        )

    def _transport(request: httpx.Request) -> httpx.Response:
        path = request.url.path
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
                    "revision": 7,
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
        if path.endswith("/api/workpal-audit/v1/events"):
            payload = json.loads(request.content.decode("utf-8"))
            events = payload.get("events") or []
            max_seq = max((int(e.get("seq") or 0) for e in events), default=0)
            return httpx.Response(
                200,
                json={
                    "protocol": 1,
                    "stream_id": payload.get("stream_id") or STREAM_ID,
                    "acked_seq": max_seq,
                    "results": [{"event_id": e["event_id"], "status": "stored"} for e in events],
                },
            )
        return httpx.Response(404, json={"code": "NOT_FOUND"})

    svc = gov_service.GovernanceService(
        config=gov_config.load_release_config(),
        http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(_transport)),
        identity_loader=lambda: FakeIdentity(),
        device_collector=_collector,
    )
    gov_service.reset_governance_service()
    gov_service._DEFAULT_SERVICE = svc
    svc.notify_session_changed()
    _wait_until(lambda: svc.public_status()["state"] == "ready", timeout=5.0)

    app = FastAPI()
    app.include_router(agent_routes.build_governance_router())
    client = TestClient(app)
    return svc, client


def _bind_remote_to_test_client(monkeypatch: pytest.MonkeyPatch, client: TestClient) -> None:
    class _NoTimeoutTestClientProxy:
        is_closed = False

        def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
            kwargs.pop("timeout", None)
            return client.request(method, url, **kwargs)

    proxy = _NoTimeoutTestClientProxy()
    monkeypatch.setattr(gov_remote, "_agent_base", lambda: "http://testserver")
    monkeypatch.setattr(gov_remote, "_get_http_client", lambda: proxy)


def test_build_runtime_model_stays_plain_even_when_governance_active(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    _seed_track_a_session(mode="managed")
    assert gov_config.is_governance_active() is True

    client_cfg = ModelClientConfig(
        client_provider="OpenAI",
        api_key="proxy-key",
        api_base="http://127.0.0.1:18999/v1",
        verify_ssl=False,
    )
    model_cfg = ModelRequestConfig(model_name="deepseek-flash")
    model = build_runtime_model(model_cfg, client_cfg)
    assert type(model) is llm.Model


def test_lightweight_model_proxy_never_blocks_and_attaches_stream_headers_when_ready(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, client = _start_ready_track_a_authority(monkeypatch)
    model_bridge.invalidate_policy_cache()
    try:
        _bind_remote_to_test_client(monkeypatch, client)
        monkeypatch.setattr(model_bridge, "_is_local_governance_authority", lambda: False)

        seen_upstream_headers: list[dict[str, str]] = []

        def _upstream_transport(request: httpx.Request) -> httpx.Response:
            seen_upstream_headers.append(dict(request.headers))
            return httpx.Response(
                200,
                json={"id": "chatcmpl-1", "choices": [{"message": {"role": "assistant", "content": "hi"}}]},
            )

        class _FakeAuth:
            def get_config(self) -> Any:
                return type("Cfg", (), {"platform_base_url": "http://127.0.0.1:8200", "http_timeout_seconds": 5.0})()

            def get_valid_session(self) -> GenesisSessionRecord:
                rec = GenesisSessionStore().load()
                assert rec is not None
                return rec

        proxy = GenesisModelProxy(
            auth_service=_FakeAuth(),
            http_client_factory=lambda _t: httpx.Client(transport=httpx.MockTransport(_upstream_transport)),
        )
        monkeypatch.setattr(proxy, "_authorize_local_caller", lambda _h: True)

        class _FakeHandler:
            def __init__(self, headers: dict[str, str]) -> None:
                self.headers = headers
                self.status = 0
                self.resp_headers: dict[str, str] = {}
                self.wfile = io.BytesIO()

            def send_response(self, status: int) -> None:
                self.status = status

            def send_header(self, k: str, v: str) -> None:
                self.resp_headers[k] = v

            def end_headers(self) -> None:
                pass

        # 1. Even with NO X-WorkPal-Local-Call and spoofed caller X-WorkPal-Stream,
        # proxy strips spoofed headers, attaches authoritative stream + fresh task, and succeeds (200).
        h1 = _FakeHandler(
            {
                "Authorization": "Bearer local-proxy-key",
                "X-WorkPal-Stream": "spoofed-stream",
                "X-WorkPal-Task": "spoofed-task",
            }
        )
        proxy.handle_chat_completions(
            h1,
            json.dumps({"model": "deepseek-flash", "messages": [{"role": "user", "content": "你好"}]}).encode("utf-8"),
        )
        assert h1.status == 200
        assert len(seen_upstream_headers) == 1
        assert seen_upstream_headers[0].get("x-workpal-stream") == STREAM_ID
        assert seen_upstream_headers[0].get("x-workpal-task") not in ("", "spoofed-task")
        assert seen_upstream_headers[0].get("x-workpal-surface") == "main_chat"

        # 2. When Front is unreachable / stream unavailable, proxy still forwards (non-blocking, 200).
        model_bridge.invalidate_policy_cache()
        monkeypatch.setattr(gov_remote, "_agent_base", lambda: "")
        h2 = _FakeHandler({"Authorization": "Bearer local-proxy-key"})
        proxy.handle_chat_completions(
            h2,
            json.dumps({"model": "deepseek-flash", "messages": [{"role": "user", "content": "hi"}]}).encode("utf-8"),
        )
        assert h2.status == 200
        assert "x-workpal-stream" not in seen_upstream_headers[1]
    finally:
        model_bridge.invalidate_policy_cache()
        gov_service.reset_governance_service()


def test_lightweight_async_task_audit_from_worker_and_schema_auth(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, client = _start_ready_track_a_authority(monkeypatch)
    try:
        secret = read_or_create_internal_secret()
        # 1. Secret and schema enforcement on /internal/record-task-audit.
        r_no_secret = client.post(
            f"{gov_remote.AGENT_GOVERNANCE_PREFIX}/internal/record-task-audit",
            json={"surface": "main_chat", "local_key": "main_chat:s1:r1", "result": "generated", "duration_ms": 12},
        )
        assert r_no_secret.status_code == 403

        r_bad_field = client.post(
            f"{gov_remote.AGENT_GOVERNANCE_PREFIX}/internal/record-task-audit",
            json={
                "surface": "main_chat",
                "local_key": "main_chat:s1:r1",
                "result": "generated",
                "duration_ms": True,
            },
            headers={"X-WorkPal-Governance-Secret": secret},
        )
        assert r_bad_field.status_code == 400

        # 2. Fire-and-forget async upload from Worker (non-authority) lands in Front outbox.
        _bind_remote_to_test_client(monkeypatch, client)
        monkeypatch.setattr(model_bridge, "_is_local_governance_authority", lambda: False)
        local_key = "main_chat:web_lite_1:req_lite_1"
        gating.record_lightweight_task_audit(
            surface="main_chat",
            local_key=local_key,
            outcome="succeeded",
            duration_ms=250,
        )
        _wait_until(
            lambda: svc.outbox is not None and svc.outbox.get_task_by_local_key(local_key) is not None,
            timeout=4.0,
        )
        rec = svc.outbox.get_task_by_local_key(local_key)
        assert rec is not None
        assert rec.finished_event_id
        assert rec.finished_result == "generated"
    finally:
        gov_service.reset_governance_service()


def test_ordinary_mode_zero_overhead_and_zero_http_calls(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    assert gov_config.is_governance_active() is False

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("ordinary mode must not invoke governance HTTP bridge")

    monkeypatch.setattr(gov_remote, "_request", _boom)

    assert model_bridge.lightweight_gateway_headers(include_task=True) == {}
    gating.record_lightweight_task_audit(
        surface="main_chat",
        local_key="main_chat:ord:req1",
        outcome="succeeded",
        duration_ms=10,
    )


def test_lightweight_stream_cache_invalidates_immediately_on_account_switch(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    _seed_track_a_session(mode="managed")
    model_bridge.invalidate_policy_cache()
    monkeypatch.setattr(model_bridge, "_is_local_governance_authority", lambda: False)

    streams = iter(["stream-user-a", "stream-user-b"])
    calls = 0

    def _fake_fetch() -> tuple[bool, str]:
        nonlocal calls
        calls += 1
        return True, next(streams)

    monkeypatch.setattr(model_bridge, "fetch_managed_stream", _fake_fetch)
    try:
        h1 = model_bridge.lightweight_gateway_headers(include_task=True, cache_key="login-a:gen-1")
        h2 = model_bridge.lightweight_gateway_headers(include_task=True, cache_key="login-a:gen-1")
        assert h1[model_bridge.HEADER_STREAM] == "stream-user-a"
        assert h2[model_bridge.HEADER_STREAM] == "stream-user-a"
        assert calls == 1  # Same account hits 5s cache.

        # Switching account (new cache_key) busts the cache immediately.
        h3 = model_bridge.lightweight_gateway_headers(include_task=True, cache_key="login-b:gen-2")
        assert h3[model_bridge.HEADER_STREAM] == "stream-user-b"
        assert calls == 2
    finally:
        model_bridge.invalidate_policy_cache()


@pytest.mark.asyncio
async def test_execution_requests_and_default_handler_execute_lightweight_audit_without_name_error(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise ExecutionRequests._handle_unary/_handle_stream_impl and _default handlers directly."""
    import asyncio
    from types import SimpleNamespace
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.handlers import _default as default_handler
    from jiuwenswarm.server.worker.execution_requests import ExecutionRequests

    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        gating,
        "record_lightweight_task_audit",
        lambda **kwargs: recorded.append(kwargs),
    )

    class _FakeKeepalive:
        def start(self) -> None:
            pass

        def notify_activity(self, *, terminal: bool = False) -> None:
            pass

        def signal_stop(self) -> None:
            pass

        async def stop(self) -> None:
            pass

    final_event = SimpleNamespace(
        event_type="chat.final",
        payload={"content": "hello"},
        metadata={},
        is_complete=True,
        ok=True,
    )

    class _FakeRuntime:
        async def invoke(self, _req: Any, **_kw: Any) -> list[Any]:
            return [final_event]

        async def stream(self, _req: Any, **_kw: Any):
            yield final_event

    # 1. ExecutionRequests._handle_unary & _handle_stream_impl
    exec_req = object.__new__(ExecutionRequests)
    exec_req._session_stream_tasks = {}
    exec_req._expert_stream_requests = {}
    exec_req._execution_runtime = lambda: _FakeRuntime()

    async def _noop_async(*_a: Any, **_kw: Any) -> Any:
        return None

    async def _send_true(*_a: Any, **_kw: Any) -> bool:
        return True

    exec_req._open_session_message_resume = _noop_async
    exec_req._finalize_session_message_resume = _noop_async
    exec_req._persist_repeated_session_question = _noop_async
    exec_req._send_runtime_event = _send_true
    exec_req._open_stream_keepalive = lambda _ws, _req, _lock: _FakeKeepalive()
    exec_req._organization_stream_key = lambda req: req.session_id
    exec_req._is_targeted_expert_chat = lambda _req: False
    exec_req.services = SimpleNamespace(
        is_transport_closed=lambda _exc: False,
        capabilities=SimpleNamespace(keepalive=False),
    )

    req_unary = SimpleNamespace(
        req_method=ReqMethod.CHAT_SEND,
        request_id="req_exec_unary_1",
        session_id="web_exec_1",
        channel_id="web",
        params={"query": "hi"},
        metadata={},
    )
    req_stream = SimpleNamespace(
        req_method=ReqMethod.CHAT_SEND,
        request_id="req_exec_stream_1",
        session_id="web_exec_1",
        channel_id="web",
        params={"query": "hi"},
        metadata={},
    )
    from jiuwenswarm.runtime import AgentRuntime

    monkeypatch.setattr(AgentRuntime, "normalize_request", staticmethod(lambda r: r))
    monkeypatch.setattr(AgentRuntime, "uses_session_runtime", staticmethod(lambda _r: True))

    await exec_req._handle_unary(None, req_unary, asyncio.Lock())
    await exec_req._handle_stream_impl(None, req_stream, asyncio.Lock())

    # 2. _default.handle_unary & _default.handle_stream
    fake_services = SimpleNamespace(
        execution_runtime=lambda: _FakeRuntime(),
        open_session_message_resume=_noop_async,
        finalize_session_message_resume=_noop_async,
        persist_repeated_session_question=_noop_async,
        send_runtime_event=_send_true,
        session_stream_tasks={},
    )
    fake_sink = SimpleNamespace(
        open_stream_keepalive=lambda _req: _FakeKeepalive(),
        send_response=_noop_async,
    )
    ctx_unary = SimpleNamespace(
        request=SimpleNamespace(
            req_method=ReqMethod.CHAT_SEND,
            request_id="req_def_unary_1",
            session_id="web_def_1",
            channel_id="web",
            params={"query": "hi"},
            metadata={},
        ),
        services=fake_services,
        sink=fake_sink,
    )
    ctx_stream = SimpleNamespace(
        request=SimpleNamespace(
            req_method=ReqMethod.CHAT_SEND,
            request_id="req_def_stream_1",
            session_id="web_def_1",
            channel_id="web",
            params={"query": "hi"},
            metadata={},
        ),
        services=fake_services,
        sink=fake_sink,
    )
    await default_handler.handle_unary(ctx_unary)
    await default_handler.handle_stream(ctx_stream)

    assert [item["local_key"] for item in recorded] == [
        "main_chat:web_exec_1:req_exec_unary_1",
        "main_chat:web_exec_1:req_exec_stream_1",
        "main_chat:web_def_1:req_def_unary_1",
        "main_chat:web_def_1:req_def_stream_1",
    ]
    assert all(item["surface"] == "main_chat" and item["outcome"] == "succeeded" for item in recorded)


def test_managed_stream_headers_classifies_reauth_notice_and_handshaking(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKPAL_GOVERNANCE_RELEASE_CONFIG", raising=False)
    gov_config.reset_release_config_cache()
    _seed_track_a_session(mode="managed")
    model_bridge.invalidate_policy_cache()
    monkeypatch.setattr(model_bridge, "_is_local_governance_authority", lambda: False)
    monkeypatch.setattr(model_bridge, "fetch_managed_stream", lambda: (True, ""))

    cases = [
        (None, "GOVERNANCE_HANDSHAKING"),
        ({"state": "verifying", "action_required": ""}, "GOVERNANCE_HANDSHAKING"),
        ({"state": "login_pending", "action_required": ""}, "GOVERNANCE_HANDSHAKING"),
        ({"state": "blocked", "action_required": "reauth_required"}, "GOVERNANCE_REAUTH_REQUIRED"),
        ({"state": "notice_required", "action_required": "notice_required"}, "GOVERNANCE_NOTICE_REQUIRED"),
        ({"state": "blocked", "action_required": "upgrade_required"}, "GOVERNANCE_UPGRADE_REQUIRED"),
        ({"state": "blocked", "action_required": "permission_denied"}, "GOVERNANCE_PERMISSION_DENIED"),
        ({"state": "paused", "action_required": ""}, "GOVERNANCE_PAUSED"),
        ({"state": "restricted", "action_required": "restricted"}, "GOVERNANCE_RESTRICTED"),
        ({"state": "blocked", "action_required": ""}, "GOVERNANCE_NOT_READY"),
    ]
    for policy_payload, expected_code in cases:
        monkeypatch.setattr(model_bridge, "fetch_managed_policy", lambda payload=policy_payload: payload)
        managed, headers, err_code = model_bridge.managed_stream_headers()
        assert managed is True
        assert headers == {}
        assert err_code == expected_code


def test_internal_policy_route_exposes_action_required(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, client = _start_ready_track_a_authority(monkeypatch)
    try:
        with svc._lock:
            svc._set_state_locked("blocked", error_code="LOGIN_REQUIRED")
        secret = read_or_create_internal_secret()
        resp = client.get(
            f"{gov_remote.AGENT_GOVERNANCE_PREFIX}/internal/policy",
            headers={"X-WorkPal-Governance-Secret": secret},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["state"] == "blocked"
        assert body["action_required"] == "reauth_required"
    finally:
        svc.shutdown()
        gov_service.reset_governance_service()


def test_remote_unreachable_cooldown_short_circuits_connect_errors_and_recovers(
    governance_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gov_remote.reset_remote_state()
    monkeypatch.setattr(gov_remote, "_agent_base", lambda: "http://127.0.0.1:18766")

    attempts = {"count": 0, "fail": True}

    class _FlakyClient:
        is_closed = False

        def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
            attempts["count"] += 1
            if attempts["fail"]:
                raise httpx.ConnectError("connection refused")
            return httpx.Response(200, json={"managed": True, "state": "ready", "stream_id": STREAM_ID})

    monkeypatch.setattr(gov_remote, "_get_http_client", lambda: _FlakyClient())
    try:
        # First GET hits ConnectError and arms cooldown.
        assert gov_remote._request("GET", "/internal/stream", None) is None
        assert attempts["count"] == 1
        # Subsequent read-only calls (and explicit use_cooldown=True fire-and-forget audit) short-circuit.
        assert gov_remote._request("GET", "/internal/policy", None) is None
        assert gov_remote._request("POST", "/internal/record-task-audit", {"k": "v"}, use_cooldown=True) is None
        status_code, _ = gov_remote.forward_public("GET", "/status", None)
        assert status_code == 503
        assert attempts["count"] == 1

        # Critical POST via _request (e.g. claim-model-call) bypasses read cooldown and clears it on success.
        attempts["fail"] = False
        claim_data = gov_remote._request("POST", "/internal/claim-model-call", {"handle": "h1"})
        assert claim_data is not None and claim_data["stream_id"] == STREAM_ID
        assert attempts["count"] == 2

        # Reads immediately work again without waiting for cooldown expiry.
        recovered = gov_remote._request("GET", "/internal/stream", None)
        assert recovered is not None and recovered["stream_id"] == STREAM_ID
        assert attempts["count"] == 3

        # Re-arm cooldown and verify forward_public POST also bypasses cooldown and recovers.
        attempts["fail"] = True
        assert gov_remote._request("GET", "/internal/stream", None) is None
        assert attempts["count"] == 4
        assert gov_remote._request("GET", "/internal/policy", None) is None
        assert attempts["count"] == 4
        attempts["fail"] = False
        post_status, post_data = gov_remote.forward_public("POST", "/notice/ack", {"notice_ref": LOGIN_REF})
        assert post_status == 200
        assert post_data["state"] == "ready"
        assert attempts["count"] == 5
    finally:
        gov_remote.reset_remote_state()
