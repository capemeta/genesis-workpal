"""Unit tests for the standalone Genesis AI OIDC authentication package."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import io
import json
from threading import Event
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import portalocker
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from jiuwenswarm.genesis_auth.config import (
    DEFAULT_ADMIN_WEB_URL,
    GenesisAuthConfig,
    load_genesis_auth_config,
    prefer_ipv4_loopback,
    reset_genesis_auth_config,
    save_genesis_auth_config,
)
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService, _compute_pkce_challenge
from jiuwenswarm.genesis_auth.router import dispatch_genesis_auth_request
from jiuwenswarm.genesis_auth.store import GenesisSessionRecord, GenesisSessionStore, GenesisUserProfile


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _int_b64url(value: int) -> str:
    byte_len = max(1, (value.bit_length() + 7) // 8)
    return _b64url(value.to_bytes(byte_len, "big"))


def _generate_rsa_pair() -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_numbers = private_key.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "kid": "test-key-1",
        "use": "sig",
        "alg": "RS256",
        "n": _int_b64url(pub_numbers.n),
        "e": _int_b64url(pub_numbers.e),
    }
    return private_key, {"keys": [jwk]}


def _sign_rs256_jwt(private_key: rsa.RSAPrivateKey, claims: dict[str, Any], kid: str = "test-key-1") -> str:
    header = {"alg": "RS256", "typ": "JWT", "kid": kid}
    h_seg = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_seg = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_seg}.{p_seg}".encode("ascii")
    sig = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{h_seg}.{p_seg}.{_b64url(sig)}"


def _make_mock_client_factory(handler: Any) -> Any:
    transport = httpx.MockTransport(handler)

    def _factory(timeout: float) -> httpx.Client:
        return httpx.Client(transport=transport, timeout=timeout)

    return _factory


@pytest.fixture
def isolated_auth_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    import jiuwenswarm.common.paths as paths_mod

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GENESIS_AUTH_ISSUER", "http://127.0.0.1:9100/genesis-auth")
    monkeypatch.setenv("GENESIS_PLATFORM_BASE_URL", "http://127.0.0.1:8200")
    monkeypatch.setenv("GENESIS_AUTH_CLIENT_ID", "genesis-workpal-native")
    monkeypatch.setattr(paths_mod, "_workspace_base_dir", tmp_path)
    paths_mod.reset_path_caches()
    yield tmp_path
    paths_mod.reset_path_caches()


def test_prefer_ipv4_loopback_rewrites_localhost_only() -> None:
    assert prefer_ipv4_loopback("http://localhost:9100/genesis-auth") == "http://127.0.0.1:9100/genesis-auth"
    assert prefer_ipv4_loopback("http://[::1]:8200/api") == "http://127.0.0.1:8200/api"
    assert prefer_ipv4_loopback("https://auth.example.com/genesis-auth") == "https://auth.example.com/genesis-auth"


def test_config_persists_under_system_auth_dir(isolated_auth_env: Path) -> None:
    updated = save_genesis_auth_config(
        {
            "auth_issuer": "http://127.0.0.1:9200/genesis-auth/",
            "platform_base_url": "http://127.0.0.1:8200/",
            "client_id": "genesis-workpal-native",
            "scopes": "openid profile offline_access platform.models.invoke",
        },
    )
    assert updated.auth_issuer == "http://127.0.0.1:9200/genesis-auth"
    assert (isolated_auth_env / "auth" / "genesis_config.json").exists()
    assert not (isolated_auth_env / "profile").exists()

    reloaded = load_genesis_auth_config()
    assert reloaded.client_id == "genesis-workpal-native"
    assert "platform.models.invoke" in reloaded.scopes


def test_workpal_loads_legacy_defaults_without_replacing_custom_client(
    isolated_auth_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GENESIS_AUTH_CLIENT_ID", "genesis-worker-native")
    assert load_genesis_auth_config().client_id == "genesis-workpal-native"

    path = isolated_auth_env / "auth" / "genesis_config.json"
    path.write_text('{"client_id": "genesis-worker-native"}', encoding="utf-8")
    assert load_genesis_auth_config().client_id == "genesis-workpal-native"

    save_genesis_auth_config({"client_id": "custom-client"})
    assert load_genesis_auth_config().client_id == "custom-client"

    save_genesis_auth_config({"client_id": "genesis-worker-native"})
    assert json.loads(path.read_text(encoding="utf-8"))["client_id"] == "genesis-workpal-native"


def test_full_pkce_login_and_session_sanitization(isolated_auth_env: Path) -> None:
    private_key, jwks = _generate_rsa_pair()
    issuer = "http://127.0.0.1:9100/genesis-auth"
    captured_token_form: dict[str, str] = {}
    captured_nonce: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": f"{issuer}/oauth2/authorize",
                    "token_endpoint": f"{issuer}/oauth2/token",
                    "jwks_uri": f"{issuer}/oauth2/jwks",
                    "userinfo_endpoint": f"{issuer}/userinfo",
                    "revocation_endpoint": f"{issuer}/oauth2/revoke",
                    "end_session_endpoint": f"{issuer}/connect/logout",
                },
            )
        if url.endswith("/oauth2/jwks"):
            return httpx.Response(200, json=jwks)
        if url.endswith("/oauth2/token"):
            body = parse_qs(request.content.decode("utf-8"))
            for key, values in body.items():
                captured_token_form[key] = values[0]
            id_token = _sign_rs256_jwt(
                private_key,
                {
                    "iss": issuer,
                    "sub": "user-uuid-123",
                    "aud": "genesis-workpal-native",
                    "nonce": captured_nonce[0],
                    "sid": "sid-abc",
                    "exp": int(time.time()) + 600,
                },
            )
            return httpx.Response(
                200,
                json={
                    "access_token": "secret-access-token-xyz",
                    "refresh_token": "secret-refresh-token-1",
                    "id_token": id_token,
                    "token_type": "Bearer",
                    "expires_in": 600,
                    "scope": "openid profile offline_access",
                },
            )
        if url.endswith("/userinfo"):
            return httpx.Response(
                200,
                json={
                    "sub": "user-uuid-123",
                    "name": "张三",
                    "preferred_username": "zhangsan",
                    "email": "zhangsan@example.com",
                    "tenant_name": "启元研发中心",
                },
            )
        if url.endswith("/api/v1/health"):
            return httpx.Response(200, json={"status": "ok"})
        if url.endswith("/api/model-gateway/v1/models"):
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404)

    store = GenesisSessionStore()
    service = GenesisAuthService(store=store, http_client_factory=_make_mock_client_factory(handler))

    started = service.start_login(request_origin="http://127.0.0.1:5173")
    parsed_auth = urlparse(started["authorize_url"])
    params = {k: v[0] for k, v in parse_qs(parsed_auth.query).items()}
    captured_nonce.append(params["nonce"])
    assert params["code_challenge_method"] == "S256"
    assert params["redirect_uri"] == "http://127.0.0.1:5173/api/genesis/auth/callback"

    ok, record, err = service.complete_callback({"code": "auth-code-001", "state": params["state"]})
    assert ok is True
    assert err is None
    assert record is not None
    assert record.user.display_name == "张三"
    assert record.user.tenant_name == "启元研发中心"
    assert record.platform_connected is True
    assert record.model_gateway_ready is True
    assert _compute_pkce_challenge(captured_token_form["code_verifier"]) == params["code_challenge"]

    # Public status must never expose raw tokens.
    status = service.get_status(request_origin="http://127.0.0.1:5173")
    serialized = json.dumps(status, ensure_ascii=False)
    assert status["authenticated"] is True
    assert "secret-access-token-xyz" not in serialized
    assert "secret-refresh-token-1" not in serialized
    assert service.get_valid_access_token() == "secret-access-token-xyz"

    # Replaying the same state must be rejected.
    replay_ok, _, replay_err = service.complete_callback({"code": "auth-code-001", "state": params["state"]})
    assert replay_ok is False
    assert replay_err is not None
    assert replay_err.code == "STATE_MISMATCH_OR_EXPIRED"


def test_graceful_errors_when_auth_unreachable_or_timeout(isolated_auth_env: Path) -> None:
    def connect_fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    service_down = GenesisAuthService(
        store=GenesisSessionStore(),
        http_client_factory=_make_mock_client_factory(connect_fail),
    )
    with pytest.raises(GenesisAuthError) as exc_info:
        service_down.start_login(request_origin="http://127.0.0.1:5173")
    assert exc_info.value.code == "AUTH_UNREACHABLE"
    assert exc_info.value.http_status == 503
    assert exc_info.value.hint

    def timeout_fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    service_slow = GenesisAuthService(
        store=GenesisSessionStore(),
        http_client_factory=_make_mock_client_factory(timeout_fail),
    )
    with pytest.raises(GenesisAuthError) as timeout_info:
        service_slow.start_login(request_origin="http://127.0.0.1:5173")
    assert timeout_info.value.code == "AUTH_TIMEOUT"
    assert timeout_info.value.http_status == 504


def test_callback_maps_user_cancelled_and_invalid_redirect_uri(isolated_auth_env: Path) -> None:
    issuer = "http://127.0.0.1:9100/genesis-auth"

    def discovery_only(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "issuer": issuer,
                "authorization_endpoint": f"{issuer}/oauth2/authorize",
                "token_endpoint": f"{issuer}/oauth2/token",
            },
        )

    service = GenesisAuthService(
        store=GenesisSessionStore(),
        http_client_factory=_make_mock_client_factory(discovery_only),
    )

    flow1 = service.start_login(request_origin="http://127.0.0.1:5173")
    state1 = parse_qs(urlparse(flow1["authorize_url"]).query)["state"][0]
    ok1, _, err1 = service.complete_callback({"state": state1, "error": "access_denied"})
    assert ok1 is False
    assert err1 is not None
    assert err1.code == "USER_CANCELLED"
    poll1 = service.poll_login(flow1["flow_id"])
    assert poll1["status"] == "cancelled"

    flow2 = service.start_login(request_origin="http://127.0.0.1:5173")
    state2 = parse_qs(urlparse(flow2["authorize_url"]).query)["state"][0]
    ok2, _, err2 = service.complete_callback(
        {
            "state": state2,
            "error": "invalid_redirect_uri",
            "error_description": "redirect_uri mismatch",
        },
    )
    assert ok2 is False
    assert err2 is not None
    assert err2.code == "INVALID_CLIENT_OR_REDIRECT"
    assert "http://127.0.0.1:5173/api/genesis/auth/callback" in err2.hint


def test_platform_offline_degrades_gracefully_after_login(isolated_auth_env: Path) -> None:
    private_key, jwks = _generate_rsa_pair()
    issuer = "http://127.0.0.1:9100/genesis-auth"
    nonce_holder: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": f"{issuer}/oauth2/authorize",
                    "token_endpoint": f"{issuer}/oauth2/token",
                    "jwks_uri": f"{issuer}/oauth2/jwks",
                },
            )
        if url.endswith("/oauth2/jwks"):
            return httpx.Response(200, json=jwks)
        if url.endswith("/oauth2/token"):
            id_token = _sign_rs256_jwt(
                private_key,
                {
                    "iss": issuer,
                    "sub": "user-offline-platform",
                    "aud": "genesis-workpal-native",
                    "nonce": nonce_holder[0],
                    "exp": int(time.time()) + 600,
                },
            )
            return httpx.Response(
                200,
                json={"access_token": "tok-1", "refresh_token": "ref-1", "id_token": id_token, "expires_in": 600},
            )
        if "/api/v1/health" in url:
            raise httpx.ConnectError("platform down", request=request)
        return httpx.Response(404)

    service = GenesisAuthService(
        store=GenesisSessionStore(),
        http_client_factory=_make_mock_client_factory(handler),
    )
    started = service.start_login(request_origin="http://127.0.0.1:5173")
    params = {k: v[0] for k, v in parse_qs(urlparse(started["authorize_url"]).query).items()}
    nonce_holder.append(params["nonce"])

    ok, record, err = service.complete_callback({"code": "ok-code", "state": params["state"]})
    assert ok is True
    assert err is None
    assert record is not None
    assert record.platform_connected is False
    assert "暂无法连接" in record.platform_status_message


def test_refresh_rotation_and_revocation_cleanup(isolated_auth_env: Path) -> None:
    private_key, jwks = _generate_rsa_pair()
    issuer = "http://127.0.0.1:9100/genesis-auth"
    nonce_holder: list[str] = []
    refresh_calls: list[str] = []
    refresh_mode = {"fail_invalid_grant": False, "network_down": False}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": f"{issuer}/oauth2/authorize",
                    "token_endpoint": f"{issuer}/oauth2/token",
                    "jwks_uri": f"{issuer}/oauth2/jwks",
                    "revocation_endpoint": f"{issuer}/oauth2/revoke",
                    "end_session_endpoint": f"{issuer}/connect/logout",
                },
            )
        if url.endswith("/oauth2/jwks"):
            return httpx.Response(200, json=jwks)
        if url.endswith("/oauth2/token"):
            form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            if form.get("grant_type") == "authorization_code":
                id_token = _sign_rs256_jwt(
                    private_key,
                    {
                        "iss": issuer,
                        "sub": "user-rotate",
                        "aud": "genesis-workpal-native",
                        "nonce": nonce_holder[0],
                        "exp": int(time.time()) + 600,
                    },
                )
                return httpx.Response(
                    200,
                    json={"access_token": "at-1", "refresh_token": "rt-1", "id_token": id_token, "expires_in": 10},
                )
            refresh_calls.append(form["refresh_token"])
            if refresh_mode["network_down"]:
                raise httpx.ConnectError("auth offline", request=request)
            if refresh_mode["fail_invalid_grant"]:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "revoked"})
            return httpx.Response(
                200,
                json={"access_token": "at-2", "refresh_token": "rt-2", "expires_in": 600},
            )
        if url.endswith("/oauth2/revoke"):
            return httpx.Response(200)
        if url.endswith("/api/v1/health"):
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    store = GenesisSessionStore()
    service = GenesisAuthService(store=store, http_client_factory=_make_mock_client_factory(handler))
    started = service.start_login(request_origin="http://127.0.0.1:5173")
    params = {k: v[0] for k, v in parse_qs(urlparse(started["authorize_url"]).query).items()}
    nonce_holder.append(params["nonce"])
    ok, _, _ = service.complete_callback({"code": "c1", "state": params["state"]})
    assert ok is True

    # Refresh rotates refresh_token to rt-2.
    refreshed = service.refresh_session(force=True)
    assert refreshed.access_token == "at-2"
    assert refreshed.refresh_token == "rt-2"
    assert refresh_calls == ["rt-1"]

    # Transient network outage preserves local session.
    refresh_mode["network_down"] = True
    with pytest.raises(GenesisAuthError) as net_err:
        service.refresh_session(force=True)
    assert net_err.value.code == "AUTH_UNREACHABLE"
    assert store.load() is not None

    # Revoked refresh token clears local session cleanly.
    refresh_mode["network_down"] = False
    refresh_mode["fail_invalid_grant"] = True
    with pytest.raises(GenesisAuthError) as rev_err:
        service.refresh_session(force=True)
    assert rev_err.value.code == "SESSION_EXPIRED"
    assert store.load() is None


def _stored_workpal_session(store: GenesisSessionStore) -> GenesisSessionRecord:
    cfg = load_genesis_auth_config()
    record = GenesisSessionRecord(
        issuer=cfg.auth_issuer,
        client_id=cfg.client_id,
        access_token="workpal-access",
        refresh_token="workpal-refresh",
        expires_at=time.time() - 60,
        user=GenesisUserProfile(sub="account-a"),
    )
    store.save(record)
    return record


def test_workpal_requires_login_for_previous_client_session(isolated_auth_env: Path) -> None:
    store = GenesisSessionStore()
    session = _stored_workpal_session(store)
    store.save(replace(session, client_id="genesis-worker-native", expires_at=time.time() + 3600))
    service = GenesisAuthService(store=store)

    assert service.get_status()["status"] == "signed_out"
    with pytest.raises(GenesisAuthError) as inactive:
        service.get_valid_session()
    assert inactive.value.code == "SESSION_EXPIRED"
    with pytest.raises(GenesisAuthError) as refresh:
        service.refresh_session(force=True)
    assert refresh.value.code == "SESSION_EXPIRED"

    store.save(replace(session, expires_at=time.time() + 3600))
    assert service.get_status()["authenticated"]
    assert service.get_valid_session().client_id == "genesis-workpal-native"


@pytest.mark.parametrize(
    ("status_code", "payload", "error_code"),
    [
        (503, {"error": "temporarily_unavailable"}, "AUTH_SERVER_ERROR"),
        (429, {"error": "slow_down"}, "AUTH_SERVER_ERROR"),
        (404, {"code": "invalid_grant"}, "AUTH_SERVER_ERROR"),
        (401, {"error": "invalid_client"}, "INVALID_CLIENT_OR_REDIRECT"),
    ],
)
def test_refresh_retains_session_on_service_or_client_failure(
    isolated_auth_env: Path,
    status_code: int,
    payload: dict[str, str],
    error_code: str,
) -> None:
    store = GenesisSessionStore()
    original = _stored_workpal_session(store)

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={
                "authorization_endpoint": f"{original.issuer}/oauth2/authorize",
                "token_endpoint": f"{original.issuer}/oauth2/token",
            })
        return httpx.Response(status_code, json=payload)

    service = GenesisAuthService(store, _make_mock_client_factory(respond))
    with pytest.raises(GenesisAuthError) as error:
        service.refresh_session()
    assert error.value.code == error_code
    assert store.load() == original
    assert service.get_status()["status"] == "needs_refresh"


def test_refresh_waits_for_exclusive_session_lock(
    isolated_auth_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = GenesisSessionStore()
    original = _stored_workpal_session(store)

    def unavailable(_lock: portalocker.Lock) -> None:
        raise portalocker.AlreadyLocked()

    def request_unexpected(_timeout: float) -> httpx.Client:
        pytest.fail("A refresh must wait for exclusive ownership of the local session")

    monkeypatch.setattr(portalocker.Lock, "acquire", unavailable)
    service = GenesisAuthService(store, request_unexpected)
    with pytest.raises(GenesisAuthError) as error:
        service.refresh_session()
    assert error.value.http_status == 503
    assert store.load() == original


def test_logout_clears_rotated_session_and_revokes_latest_credentials(
    isolated_auth_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = GenesisSessionStore()
    original = _stored_workpal_session(store)
    refresh_started, logout_started, allow_refresh = Event(), Event(), Event()
    revoked: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={
                "authorization_endpoint": f"{original.issuer}/oauth2/authorize",
                "token_endpoint": f"{original.issuer}/oauth2/token",
                "revocation_endpoint": f"{original.issuer}/oauth2/revoke",
            })
        if request.url.path.endswith("/token"):
            refresh_started.set()
            assert allow_refresh.wait(timeout=5)
            return httpx.Response(200, json={
                "access_token": "access-after-refresh",
                "refresh_token": "refresh-after-rotation",
                "expires_in": 600,
            })
        assert store.load() is None
        revoked.append(parse_qs(request.content.decode())["token"][0])
        return httpx.Response(200)

    factory = _make_mock_client_factory(respond)
    refresh_service = GenesisAuthService(store, factory)
    logout_service = GenesisAuthService(GenesisSessionStore(store.path), factory)
    acquire_session = logout_service._session_mutation

    @contextmanager
    def ready_to_logout():
        logout_started.set()
        with acquire_session() as lock_file:
            yield lock_file

    monkeypatch.setattr(logout_service, "_session_mutation", ready_to_logout)
    with ThreadPoolExecutor(max_workers=2) as pool:
        refresh = pool.submit(refresh_service.refresh_session)
        assert refresh_started.wait(timeout=5)
        logout = pool.submit(logout_service.logout)
        try:
            assert logout_started.wait(timeout=5)
        finally:
            allow_refresh.set()
        assert refresh.result(timeout=5).refresh_token == "refresh-after-rotation"
        assert logout.result(timeout=5)["revoked_remote"] is True
    assert revoked == ["refresh-after-rotation"]
    assert refresh_service.get_status()["status"] == "signed_out"


def test_logout_invalidates_pending_login_in_another_workpal_instance(
    isolated_auth_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = GenesisSessionStore()
    cfg = load_genesis_auth_config()
    login_service = GenesisAuthService(store)
    monkeypatch.setattr(login_service, "_fetch_discovery", lambda *_args, **_kwargs: {
        "authorization_endpoint": f"{cfg.auth_issuer}/oauth2/authorize",
    })
    monkeypatch.setattr(login_service, "_exchange_code", lambda *_args: {
        "access_token": "login-result",
        "refresh_token": "login-refresh-result",
        "expires_in": 600,
    })
    monkeypatch.setattr(login_service, "_verify_id_token", lambda *_args: {"sub": "user-login"})
    monkeypatch.setattr(login_service, "_build_user_profile", lambda *_args: GenesisUserProfile(sub="user-login"))
    monkeypatch.setattr(login_service, "_probe_platform_after_login", lambda *_args: (True, "", True))

    started = login_service.start_login()
    params = parse_qs(urlparse(started["authorize_url"]).query)
    logout_service = GenesisAuthService(GenesisSessionStore(store.path))
    assert logout_service.logout()["logged_out"]

    success, record, err = login_service.complete_callback({"code": "code", "state": params["state"][0]})

    assert not success
    assert record is None
    assert err is not None and err.code == "USER_CANCELLED"
    assert store.load() is None


def test_router_renders_graceful_html_on_callback_error(isolated_auth_env: Path) -> None:
    class _FakeHandler:
        def __init__(self, method: str, path: str, body: bytes = b"") -> None:
            self.command = method
            self.path = path
            self.headers = {"Host": "127.0.0.1:5173", "Content-Length": str(len(body))}
            self.rfile = io.BytesIO(body)
            self.wfile = io.BytesIO()
            self.status_code = 0
            self.response_headers: dict[str, str] = {}

        def send_response(self, status: int) -> None:
            self.status_code = status

        def send_header(self, key: str, value: str) -> None:
            self.response_headers[key.lower()] = value

        def end_headers(self) -> None:
            pass

    service = GenesisAuthService(store=GenesisSessionStore())
    fake = _FakeHandler("GET", "/api/genesis/auth/callback?error=access_denied&state=missing")
    handled = dispatch_genesis_auth_request(fake, urlparse(fake.path), service=service)
    assert handled is True
    assert fake.status_code == 400
    assert "text/html" in fake.response_headers.get("content-type", "")
    html_text = fake.wfile.getvalue().decode("utf-8")
    assert "已取消登录授权" in html_text
    assert "· 启元AI WorkPal</title>" in html_text
    assert 'id="web-action" class="web-action" hidden' in html_text
    assert "请返回 启元AI WorkPal 重新发起登录" in html_text
    assert "Traceback" not in html_text


def test_hydrates_display_name_from_platform_profile_and_refreshes_without_refresh_token(
    isolated_auth_env: Path,
) -> None:
    private_key, jwks = _generate_rsa_pair()
    issuer = "http://127.0.0.1:9100/genesis-auth"
    nonce_holder: list[str] = []
    profile_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": f"{issuer}/oauth2/authorize",
                    "token_endpoint": f"{issuer}/oauth2/token",
                    "jwks_uri": f"{issuer}/oauth2/jwks",
                    "userinfo_endpoint": f"{issuer}/userinfo",
                },
            )
        if url.endswith("/oauth2/jwks"):
            return httpx.Response(200, json=jwks)
        if url.endswith("/oauth2/token"):
            # Simulate Spring Authorization Server public_native: minimal sub claim & no refresh_token.
            id_token = _sign_rs256_jwt(
                private_key,
                {
                    "iss": issuer,
                    "sub": "f87b5280-1111-2222-3333-444455556666",
                    "aud": "genesis-workpal-native",
                    "nonce": nonce_holder[0],
                    "exp": int(time.time()) + 600,
                },
            )
            return httpx.Response(
                200,
                json={
                    "access_token": "valid-public-access-token",
                    "id_token": id_token,
                    "token_type": "Bearer",
                    "expires_in": 600,
                },
            )
        if url.endswith("/userinfo"):
            return httpx.Response(200, json={"sub": "f87b5280-1111-2222-3333-444455556666"})
        if url.endswith("/api/v1/profile/me"):
            profile_calls["count"] += 1
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "id": "f87b5280-1111-2222-3333-444455556666",
                        "username": "caoshouling",
                        "nickname": "曹守岭" if profile_calls["count"] == 1 else "曹守岭（已更新）",
                        "email": "cao@example.com",
                        "avatar_url": "/uploads/avatars/demo.png",
                        "tenant_id": "tenant-1",
                        "tenant_name": "启元研发部",
                    },
                },
            )
        if url.endswith("/api/v1/health"):
            return httpx.Response(200, json={"status": "ok"})
        if url.endswith("/api/model-gateway/v1/models"):
            return httpx.Response(401, json={"detail": "audience mismatch"})
        return httpx.Response(404)

    store = GenesisSessionStore()
    service = GenesisAuthService(store=store, http_client_factory=_make_mock_client_factory(handler))
    started = service.start_login(request_origin="http://127.0.0.1:5173")
    params = {k: v[0] for k, v in parse_qs(urlparse(started["authorize_url"]).query).items()}
    nonce_holder.append(params["nonce"])

    ok, record, err = service.complete_callback({"code": "code-1", "state": params["state"]})
    assert ok is True
    assert err is None
    assert record is not None
    assert record.user.display_name == "曹守岭"
    assert record.user.username == "caoshouling"
    assert record.user.tenant_name == "启元研发部"
    assert record.user.avatar_url == "http://127.0.0.1:8200/uploads/avatars/demo.png"
    assert record.refresh_token == ""

    # Clicking refresh while access_token is still valid must NOT clear session; it refreshes profile in place.
    refreshed = service.refresh_session(force=True)
    assert refreshed.user.display_name == "曹守岭（已更新）"
    assert refreshed.platform_connected is True
    assert refreshed.platform_auth_degraded is True
    assert "HTTP 401" in refreshed.platform_auth_message
    assert store.load() is not None


def test_session_store_encrypts_credentials_and_migrates_legacy_plaintext(
    isolated_auth_env: Path,
) -> None:
    import os

    from jiuwenswarm.genesis_auth.protector import SCHEME_WIN_DPAPI

    store = GenesisSessionStore()
    record = GenesisSessionRecord(
        issuer="http://127.0.0.1:9100/genesis-auth",
        client_id="genesis-workpal-native",
        access_token="top-secret-access-token",
        refresh_token="top-secret-refresh-token",
        id_token="top-secret-id-token",
        expires_at=time.time() + 3600,
        obtained_at=time.time(),
        auth_time=1733500000.0,
        user=GenesisUserProfile(sub="user-enc-1", display_name="测试用户"),
    )
    store.save(record)

    raw_text = store.path.read_text(encoding="utf-8")
    raw_json = json.loads(raw_text)
    assert raw_json["version"] == 2
    assert "access_token" not in raw_json
    assert "refresh_token" not in raw_json
    assert "id_token" not in raw_json
    assert "top-secret-access-token" not in raw_text
    assert "top-secret-refresh-token" not in raw_text
    assert isinstance(raw_json.get("protected_credentials"), dict)
    if os.name == "nt":
        assert raw_json["protected_credentials"]["scheme"] == SCHEME_WIN_DPAPI

    reloaded = store.load()
    assert reloaded is not None
    assert reloaded.access_token == "top-secret-access-token"
    assert reloaded.refresh_token == "top-secret-refresh-token"
    assert reloaded.id_token == "top-secret-id-token"
    assert reloaded.auth_time == 1733500000.0

    # Corrupted ciphertext must fail closed to None rather than raising.
    raw_json["protected_credentials"]["ciphertext"] = "!!!corrupted-not-valid!!!"
    store.path.write_text(json.dumps(raw_json), encoding="utf-8")
    assert store.load() is None

    # Legacy v1 plaintext session remains readable for zero-downtime upgrade.
    legacy_payload = record.to_storage_dict(protector=None)
    assert legacy_payload["version"] == 1
    assert legacy_payload["access_token"] == "top-secret-access-token"
    store.path.write_text(json.dumps(legacy_payload), encoding="utf-8")
    migrated_read = store.load()
    assert migrated_read is not None
    assert migrated_read.access_token == "top-secret-access-token"
    assert migrated_read.credentials_protection == "legacy_plaintext_v1"

    # Calling get_status() transparently upgrades legacy plaintext v1 to encrypted v2 under lock.
    svc = GenesisAuthService(store=store)
    status_after_migrate = svc.get_status()
    assert status_after_migrate["authenticated"] is True
    upgraded_raw = json.loads(store.path.read_text(encoding="utf-8"))
    if os.name == "nt":
        assert upgraded_raw["version"] == 2
        assert "access_token" not in upgraded_raw
        assert upgraded_raw["protected_credentials"]["scheme"] == SCHEME_WIN_DPAPI


def test_request_with_auth_retry_and_sso_launch_handoff_and_reauth_gate(
    isolated_auth_env: Path,
) -> None:
    issuer = "http://127.0.0.1:9100/genesis-auth"
    store = GenesisSessionStore()
    store.save(
        GenesisSessionRecord(
            issuer=issuer,
            client_id="genesis-workpal-native",
            access_token="stale-access-token",
            refresh_token="valid-refresh-token",
            expires_at=time.time() + 3600,
            obtained_at=time.time(),
            auth_time=1733500123.0,
            login_generation="gen-1",
            user=GenesisUserProfile(sub="user-sso-1", tenant_id="tenant-1", display_name="管理员"),
            platform_connected=True,
            platform_status_message="启元平台连接正常",
        ),
    )

    state = {"handoff_mode": "ok", "handoff_calls": 0, "refresh_calls": 0, "api_always_401": False}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": f"{issuer}/oauth2/authorize",
                    "token_endpoint": f"{issuer}/oauth2/token",
                },
            )
        if url.endswith("/oauth2/token"):
            state["refresh_calls"] += 1
            return httpx.Response(
                200,
                json={
                    "access_token": f"fresh-access-token-{state['refresh_calls']}",
                    "refresh_token": f"rotated-refresh-{state['refresh_calls']}",
                    "expires_in": 3600,
                },
            )
        if url.endswith("/oauth2/web-sso-handoff"):
            state["handoff_calls"] += 1
            auth_hdr = request.headers.get("Authorization", "")
            if auth_hdr == "Bearer stale-access-token":
                return httpx.Response(401, json={"error": "invalid_token"})
            if state["handoff_mode"] == "ok":
                return httpx.Response(
                    200,
                    json={
                        "launch_url": "http://localhost:9100/genesis-auth/sso/handoff?ticket=tkt-123",
                        "expires_in": 30,
                        "mode": "handoff_redirect",
                    },
                )
            if state["handoff_mode"] == "reauth":
                return httpx.Response(
                    403,
                    json={
                        "error": "reauth_required",
                        "error_description": "已超过免重认证期限，请重新登录",
                    },
                )
            return httpx.Response(404)
        if url.endswith("/api/v1/protected-check"):
            if state["api_always_401"]:
                return httpx.Response(401, json={"detail": "audience mismatch"})
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    service = GenesisAuthService(store=store, http_client_factory=_make_mock_client_factory(handler))

    # 1. Handoff hits 401 with stale token -> auto-refreshes -> retries -> returns browser-aligned launch_url.
    launch = service.request_sso_launch(target_app="genesis-studio")
    assert launch["supported"] is True
    assert launch["mode"] == "handoff_redirect"
    assert launch["launch_url"] == "http://127.0.0.1:9100/genesis-auth/sso/handoff?ticket=tkt-123"
    assert state["refresh_calls"] == 1
    assert state["handoff_calls"] == 2
    # auth_time must be preserved across token rotations.
    reloaded = store.load()
    assert reloaded is not None and reloaded.auth_time == 1733500123.0

    # 2. max_handoff_age / reauth_required gate surfaces structured reauth_required + fallback_url.
    state["handoff_mode"] = "reauth"
    reauth = service.request_sso_launch(
        target_app="genesis-studio",
        fallback_url="http://127.0.0.1:8100/genesis-studio",
    )
    assert reauth["supported"] is False
    assert reauth["reason"] == "reauth_required"
    assert reauth["reauth_required"] is True
    assert reauth["launch_url"] == "http://127.0.0.1:8100/genesis-studio"

    # 3. Persistent 401 after refresh marks runtime platform_auth_degraded=True (no false green badge),
    #    and domain-scoped clearing prevents another domain's 200 from erasing workbench's 401 warning.
    state["api_always_401"] = True
    resp, _ = service.request_with_auth_retry(
        "GET",
        "http://127.0.0.1:8200/api/v1/protected-check",
        issue_source="workbench",
    )
    assert resp.status_code == 401
    service.clear_platform_auth_issue(expected_identity=reloaded.auth_identity, source="models")
    status_after_401 = service.get_status()
    assert status_after_401["session"]["platform_auth_degraded"] is True

    # 4. Subsequent 200 on the same domain clears the degraded flag.
    state["api_always_401"] = False
    resp_ok, _ = service.request_with_auth_retry(
        "GET",
        "http://127.0.0.1:8200/api/v1/protected-check",
        issue_source="workbench",
    )
    assert resp_ok.status_code == 200
    assert service.get_status()["session"]["platform_auth_degraded"] is False

    # 5. Untrusted external launch_url origin from handoff is rejected safely.
    def _evil_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/oauth2/web-sso-handoff"):
            return httpx.Response(200, json={"launch_url": "https://evil.phishing.test/steal?ticket=1"})
        return httpx.Response(404)

    evil_svc = GenesisAuthService(store=store, http_client_factory=_make_mock_client_factory(_evil_handler))
    blocked = evil_svc.request_sso_launch(
        target_app="genesis-studio",
        fallback_url="http://127.0.0.1:8100/genesis-studio",
    )
    assert blocked["supported"] is False
    assert blocked["reason"] == "untrusted_launch_origin"
    assert blocked["launch_url"] == "http://127.0.0.1:8100/genesis-studio"

    # 6. genesis-portal resolves configured portal_web_url as default fallback when fallback_url is omitted.
    portal_fallback = evil_svc.request_sso_launch(target_app="genesis-portal")
    assert portal_fallback["supported"] is False
    assert portal_fallback["launch_url"] == service.get_config().portal_web_url


def test_router_sso_launch_enforces_same_origin_and_safe_fallback(isolated_auth_env: Path) -> None:
    class _StubHandler:
        def __init__(self, body: dict[str, Any], headers: dict[str, str]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.command = "POST"
            self.headers = {"Host": "127.0.0.1:19199", "Content-Length": str(len(raw)), **headers}
            self.rfile = io.BytesIO(raw)
            self.wfile = io.BytesIO()
            self.status_code = 0

        def send_response(self, status: int) -> None:
            self.status_code = status

        def send_header(self, _k: str, _v: str) -> None:
            return None

        def end_headers(self) -> None:
            return None

        def json_body(self) -> dict[str, Any]:
            return json.loads(self.wfile.getvalue().decode("utf-8"))

    service = GenesisAuthService(store=GenesisSessionStore())

    # Cross-site CSRF attempt is blocked with 403.
    bad_origin = _StubHandler(
        {"target_app": "genesis-studio"},
        {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert dispatch_genesis_auth_request(bad_origin, urlparse("/api/genesis/auth/sso/launch"), service=service)
    assert bad_origin.status_code == 403
    assert bad_origin.json_body()["error"]["code"] == "FORBIDDEN_ORIGIN"

    # Unsafe javascript: fallback URL is rejected with 400.
    bad_url = _StubHandler(
        {"target_app": "genesis-studio", "fallback_url": "javascript:alert(1)"},
        {"Origin": "http://127.0.0.1:5173", "Sec-Fetch-Site": "same-site"},
    )
    assert dispatch_genesis_auth_request(bad_url, urlparse("/api/genesis/auth/sso/launch"), service=service)
    assert bad_url.status_code == 400
    assert bad_url.json_body()["error"]["code"] == "INVALID_REQUEST"



@pytest.mark.parametrize(
    ("status_code", "payload"),
    [
        (400, {"error": "invalid_grant"}),
        (401, {"error": "invalid_token"}),
        (400, {"error": "expired_token"}),
    ],
)
def test_refresh_treats_revoked_or_expired_token_responses_as_session_expired(
    isolated_auth_env: Path,
    status_code: int,
    payload: dict[str, str],
) -> None:
    store = GenesisSessionStore()
    original = _stored_workpal_session(store)

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={
                "authorization_endpoint": f"{original.issuer}/oauth2/authorize",
                "token_endpoint": f"{original.issuer}/oauth2/token",
            })
        return httpx.Response(status_code, json=payload)

    service = GenesisAuthService(store, _make_mock_client_factory(respond))
    with pytest.raises(GenesisAuthError) as error:
        service.refresh_session()
    assert error.value.code == "SESSION_EXPIRED"
    assert store.load() is None


def test_concurrent_get_valid_session_single_flight_and_transient_backoff(
    isolated_auth_env: Path,
) -> None:
    store = GenesisSessionStore()
    original = _stored_workpal_session(store)
    token_started, release_token = Event(), Event()
    token_calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        if request.method == "GET":
            return httpx.Response(200, json={
                "authorization_endpoint": f"{original.issuer}/oauth2/authorize",
                "token_endpoint": f"{original.issuer}/oauth2/token",
            })
        token_calls += 1
        token_started.set()
        assert release_token.wait(timeout=5)
        return httpx.Response(503, json={"error": "temporarily_unavailable"})

    service = GenesisAuthService(store, _make_mock_client_factory(respond))
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(service.get_valid_session)
        assert token_started.wait(timeout=5)
        followers = [pool.submit(service.get_valid_session) for _ in range(2)]
        release_token.set()
        for future in [first, *followers]:
            with pytest.raises(GenesisAuthError) as error:
                future.result(timeout=10)
            assert error.value.code == "AUTH_SERVER_ERROR"
    assert token_calls == 1

    # While the transient backoff window is active, an unexpired token is reused without
    # another IdP round-trip.
    store.save(replace(original, expires_at=time.time() + 30, obtained_at=time.time()))
    fallback = service.get_valid_session()
    assert fallback.access_token == original.access_token
    assert token_calls == 1


def test_callback_html_omits_dead_button_for_desktop_and_shows_return_link_for_web(
    isolated_auth_env: Path,
) -> None:
    from jiuwenswarm.genesis_auth.router import _render_callback_html

    desktop_html = _render_callback_html(
        success=True,
        title="登录成功",
        message="账号身份已安全同步至启元AI WorkPal。",
        user_name="超级管理员",
        user_subtitle="启元研发中心",
        client_surface="desktop",
    )
    assert 'id="web-action" class="web-action" hidden' in desktop_html
    assert 'id="desktop-guide" class="guide-panel">' in desktop_html
    assert "超级管理员" in desktop_html
    assert "启元研发中心" in desktop_html
    assert 'onclick="window.close()"' not in desktop_html

    web_html = _render_callback_html(
        success=True,
        title="登录成功",
        message="账号身份已安全同步至启元AI WorkPal。",
        user_name="张三",
        client_surface="web",
    )
    assert 'id="web-action" class="web-action">' in web_html
    assert 'id="desktop-guide" class="guide-panel" hidden' in web_html
    assert 'href="/"' in web_html

    # Script payload and HTML slots must escape untrusted input cleanly.
    xss_html = _render_callback_html(
        success=False,
        title="未能完成登录",
        message="</script><img src=x onerror=alert(1)>",
        hint="<b>hint</b>",
        detail="<script>bad()</script>",
        client_surface="desktop",
    )
    assert "</script><img" not in xss_html
    assert "\\u003c/script\\u003e" in xss_html
    assert "&lt;b&gt;hint&lt;/b&gt;" in xss_html
    assert 'id="web-action" class="web-action" hidden' in xss_html


def test_start_login_records_client_surface_for_callback_rendering(
    isolated_auth_env: Path,
) -> None:
    issuer = "http://127.0.0.1:9100/genesis-auth"

    def discovery_only(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "issuer": issuer,
                "authorization_endpoint": f"{issuer}/oauth2/authorize",
                "token_endpoint": f"{issuer}/oauth2/token",
            },
        )

    service = GenesisAuthService(
        store=GenesisSessionStore(),
        http_client_factory=_make_mock_client_factory(discovery_only),
    )

    desktop_flow = service.start_login(request_origin="http://127.0.0.1:5173", client_surface="desktop")
    desktop_state = parse_qs(urlparse(desktop_flow["authorize_url"]).query)["state"][0]
    assert service.get_flow_client_surface(desktop_state) == "desktop"

    web_flow = service.start_login(request_origin="http://127.0.0.1:5173", client_surface="web")
    web_state = parse_qs(urlparse(web_flow["authorize_url"]).query)["state"][0]
    assert service.get_flow_client_surface(web_state) == "web"

    unknown_flow = service.start_login(request_origin="http://127.0.0.1:5173", client_surface="invalid")
    unknown_state = parse_qs(urlparse(unknown_flow["authorize_url"]).query)["state"][0]
    assert service.get_flow_client_surface(unknown_state) == ""


def test_layered_config_precedence_packaged_env_and_sparse_overrides(
    isolated_auth_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GENESIS_AUTH_ISSUER", raising=False)
    monkeypatch.delenv("GENESIS_PLATFORM_BASE_URL", raising=False)
    monkeypatch.delenv("GENESIS_AUTH_CLIENT_ID", raising=False)

    packaged_path = isolated_auth_env / "packaged-genesis-env.json"
    packaged_path.write_text(
        json.dumps(
            {
                "environment_name": "启元AI 预发环境",
                "auth_issuer": "https://auth.staging.example.com/genesis-auth/",
                "platform_base_url": "https://platform.staging.example.com/",
                "assistant_web_url": "https://assistant.staging.example.com/genesis-assistant",
                "studio_web_url": "https://studio.staging.example.com/genesis-studio",
                "admin_web_url": "https://admin.staging.example.com/genesis-admin/",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GENESIS_ENV_CONFIG_PATH", str(packaged_path))
    monkeypatch.setenv("GENESIS_ADMIN_WEB_URL", "https://admin-override.example.com/genesis-admin/")

    loaded = load_genesis_auth_config()
    assert loaded.environment_name == "启元AI 预发环境"
    assert loaded.auth_issuer == "https://auth.staging.example.com/genesis-auth"
    assert loaded.admin_web_url == "https://admin-override.example.com/genesis-admin"
    assert loaded.has_packaged_env is True
    assert loaded.has_local_overrides is False
    assert loaded.field_sources["auth_issuer"] == "packaged"
    assert loaded.field_sources["admin_web_url"] == "env"
    assert loaded.field_sources["scopes"] == "default"

    public_dict = loaded.to_public_dict("http://127.0.0.1:5173/api/genesis/auth/callback")
    assert public_dict["admin_web_url"] == "https://admin-override.example.com/genesis-admin"
    assert str(packaged_path) not in json.dumps(public_dict, ensure_ascii=False)

    # Sparse save: changing only platform_base_url must not freeze untouched defaults on disk.
    updated = save_genesis_auth_config(
        {
            "auth_issuer": "https://auth.staging.example.com/genesis-auth",
            "platform_base_url": "https://platform-dev.example.com",
        },
    )
    assert updated.has_local_overrides is True
    assert updated.field_sources["platform_base_url"] == "override"
    assert updated.field_sources["auth_issuer"] == "packaged"
    disk_data = json.loads((isolated_auth_env / "auth" / "genesis_config.json").read_text(encoding="utf-8"))
    assert disk_data == {"platform_base_url": "https://platform-dev.example.com"}

    # Reverting an overridden field back to its base value clears that override automatically.
    reverted = save_genesis_auth_config({"platform_base_url": "https://platform.staging.example.com/"})
    assert reverted.has_local_overrides is False
    assert reverted.field_sources["platform_base_url"] == "packaged"
    assert not (isolated_auth_env / "auth" / "genesis_config.json").exists()

    # Re-create an override and verify reset removes it cleanly.
    save_genesis_auth_config({"platform_base_url": "https://platform-dev.example.com"})
    assert (isolated_auth_env / "auth" / "genesis_config.json").exists()

    # Reset removes local overrides cleanly and reverts to packaged + env layers.
    restored = reset_genesis_auth_config()
    assert restored.has_local_overrides is False
    assert restored.platform_base_url == "https://platform.staging.example.com"
    assert restored.admin_web_url == "https://admin-override.example.com/genesis-admin"
    assert not (isolated_auth_env / "auth" / "genesis_config.json").exists()


def test_config_locked_policy_ignores_overrides_and_blocks_mutations(
    isolated_auth_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_genesis_auth_config({"admin_web_url": "http://127.0.0.1:9999/custom-admin"})
    assert load_genesis_auth_config().admin_web_url == "http://127.0.0.1:9999/custom-admin"

    packaged_path = isolated_auth_env / "locked-env.json"
    packaged_path.write_text(
        json.dumps(
            {
                "environment_name": "政企专有云",
                "admin_web_url": "https://admin.corp.example.com/genesis-admin",
                "config_locked": True,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GENESIS_ENV_CONFIG_PATH", str(packaged_path))

    locked_cfg = load_genesis_auth_config()
    assert locked_cfg.config_locked is True
    assert locked_cfg.has_local_overrides is False
    assert locked_cfg.admin_web_url == "https://admin.corp.example.com/genesis-admin"

    with pytest.raises(GenesisAuthError) as save_err:
        save_genesis_auth_config({"platform_base_url": "https://evil.example.com"})
    assert save_err.value.code == "CONFIG_LOCKED"
    assert save_err.value.http_status == 403

    with pytest.raises(GenesisAuthError) as reset_err:
        reset_genesis_auth_config()
    assert reset_err.value.code == "CONFIG_LOCKED"
    assert reset_err.value.http_status == 403

    # Explicit env override can unlock when ops need emergency recovery.
    monkeypatch.setenv("GENESIS_AUTH_CONFIG_LOCKED", "0")
    unlocked_cfg = load_genesis_auth_config()
    assert unlocked_cfg.config_locked is False
    assert unlocked_cfg.admin_web_url == "http://127.0.0.1:9999/custom-admin"


def test_config_router_put_delete_and_same_origin_guard(
    isolated_auth_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _StubConfigHandler:
        def __init__(self, command: str, body: dict[str, Any] | None, headers: dict[str, str]) -> None:
            self.command = command
            raw = json.dumps(body).encode("utf-8") if body is not None else b""
            self.headers = {"Content-Length": str(len(raw)), "Host": "127.0.0.1:19199", **headers}
            self.rfile = io.BytesIO(raw)
            self.wfile = io.BytesIO()
            self.status_code = 0

        def send_response(self, code: int) -> None:
            self.status_code = code

        def send_header(self, _k: str, _v: str) -> None:
            return None

        def end_headers(self) -> None:
            return None

        def json_body(self) -> dict[str, Any]:
            return json.loads(self.wfile.getvalue().decode("utf-8"))

    service = GenesisAuthService(store=GenesisSessionStore())

    # Cross-site PUT and DELETE are rejected with 403 FORBIDDEN_ORIGIN.
    cross_put = _StubConfigHandler(
        "PUT",
        {"admin_web_url": "https://evil.example/admin"},
        {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert dispatch_genesis_auth_request(cross_put, urlparse("/api/genesis/auth/config"), service=service)
    assert cross_put.status_code == 403
    assert cross_put.json_body()["error"]["code"] == "FORBIDDEN_ORIGIN"

    cross_delete = _StubConfigHandler(
        "DELETE",
        None,
        {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert dispatch_genesis_auth_request(cross_delete, urlparse("/api/genesis/auth/config"), service=service)
    assert cross_delete.status_code == 403

    # Same-origin PUT persists sparse override, and DELETE restores defaults.
    ok_put = _StubConfigHandler(
        "PUT",
        {"admin_web_url": "http://127.0.0.1:8103/genesis-admin-custom/"},
        {"Origin": "http://127.0.0.1:5173", "Sec-Fetch-Site": "same-site"},
    )
    assert dispatch_genesis_auth_request(ok_put, urlparse("/api/genesis/auth/config"), service=service)
    assert ok_put.status_code == 200
    assert ok_put.json_body()["config"]["admin_web_url"] == "http://127.0.0.1:8103/genesis-admin-custom"
    assert ok_put.json_body()["config"]["has_local_overrides"] is True

    ok_delete = _StubConfigHandler(
        "DELETE",
        None,
        {"Origin": "http://127.0.0.1:5173", "Sec-Fetch-Site": "same-site"},
    )
    assert dispatch_genesis_auth_request(ok_delete, urlparse("/api/genesis/auth/config"), service=service)
    assert ok_delete.status_code == 200
    assert ok_delete.json_body()["config"]["admin_web_url"] == DEFAULT_ADMIN_WEB_URL
    assert ok_delete.json_body()["config"]["has_local_overrides"] is False

    # Locked policy rejects PUT via router with 403 CONFIG_LOCKED.
    monkeypatch.setenv("GENESIS_AUTH_CONFIG_LOCKED", "true")
    locked_put = _StubConfigHandler(
        "PUT",
        {"admin_web_url": "http://127.0.0.1:8103/other"},
        {"Origin": "http://127.0.0.1:5173", "Sec-Fetch-Site": "same-site"},
    )
    assert dispatch_genesis_auth_request(locked_put, urlparse("/api/genesis/auth/config"), service=service)
    assert locked_put.status_code == 403
    assert locked_put.json_body()["error"]["code"] == "CONFIG_LOCKED"


def test_sso_launch_supports_genesis_admin_fallback_and_rejects_credential_urls(
    isolated_auth_env: Path,
) -> None:
    service = GenesisAuthService(store=GenesisSessionStore())
    result = service.request_sso_launch(target_app="genesis-admin")
    assert result["supported"] is False
    assert result["reason"] == "not_authenticated"
    assert result["launch_url"] == DEFAULT_ADMIN_WEB_URL

    deep_result = service.request_sso_launch(target_app="genesis-admin", target_path="/my-usage")
    assert deep_result["supported"] is False
    assert deep_result["launch_url"] == f"{DEFAULT_ADMIN_WEB_URL}/my-usage"

    with pytest.raises(GenesisAuthError) as exc_info:
        save_genesis_auth_config({"admin_web_url": "https://user:pass@admin.example.com/genesis-admin"})
    assert exc_info.value.code == "INVALID_CONFIG"


def test_sso_launch_forwards_target_path_and_rejects_unsafe_paths(isolated_auth_env: Path) -> None:
    store = GenesisSessionStore()
    now = time.time()
    store.save(
        GenesisSessionRecord(
            issuer="http://127.0.0.1:9100/genesis-auth",
            client_id="genesis-workpal-native",
            access_token="valid-token",
            refresh_token="refresh-token",
            expires_at=now + 3600,
            obtained_at=now,
            auth_time=now,
            user=GenesisUserProfile(sub="user-1", display_name="User 1", tenant_id="tenant-1"),
        )
    )
    captured_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/oauth2/web-sso-handoff"):
            captured_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "launch_url": "http://127.0.0.1:9100/genesis-auth/sso/handoff?ticket=tkt-deep",
                    "expires_in": 30,
                    "mode": "handoff_redirect",
                },
            )
        return httpx.Response(404)

    service = GenesisAuthService(store=store, http_client_factory=_make_mock_client_factory(handler))
    res = service.request_sso_launch(
        target_app="genesis-admin",
        fallback_url="http://127.0.0.1:8103/genesis-admin/my-usage",
        target_path="/my-usage/",
    )
    assert res["supported"] is True
    assert res["launch_url"] == "http://127.0.0.1:9100/genesis-auth/sso/handoff?ticket=tkt-deep"
    assert len(captured_payloads) == 1
    assert captured_payloads[0]["target_app"] == "genesis-admin"
    assert captured_payloads[0]["target_path"] == "/my-usage"

    for bad_path in (
        "//evil.example/my-usage",
        "/../secret",
        "/my-usage?next=1",
        "/my-usage#frag",
        "/\\evil.example",
        "https://evil.example/my-usage",
    ):
        with pytest.raises(GenesisAuthError) as exc_info:
            service.request_sso_launch(target_app="genesis-admin", target_path=bad_path)
        assert exc_info.value.code == "INVALID_REQUEST"
        assert exc_info.value.http_status == 400


def test_sso_launch_surfaces_unsupported_target_reason_and_message(
    isolated_auth_env: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = GenesisSessionStore()
    now = time.time()
    store.save(
        GenesisSessionRecord(
            issuer="http://127.0.0.1:9100/genesis-auth",
            client_id="genesis-workpal-native",
            access_token="valid-token",
            refresh_token="refresh-token",
            expires_at=now + 3600,
            obtained_at=now,
            auth_time=now,
            user=GenesisUserProfile(sub="user-1", display_name="User 1", tenant_id="tenant-1"),
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/oauth2/web-sso-handoff"):
            return httpx.Response(
                400,
                json={
                    "error": "unsupported_target",
                    "error_description": "目标应用未在跨端免登白名单中登记",
                },
            )
        return httpx.Response(404)

    service = GenesisAuthService(store=store, http_client_factory=_make_mock_client_factory(handler))
    with caplog.at_level("WARNING"):
        res = service.request_sso_launch(
            target_app="genesis-portal",
            fallback_url="http://127.0.0.1:8104/genesis-portal",
        )
    assert res["supported"] is False
    assert res["mode"] == "direct"
    assert res["reason"] == "unsupported_target"
    assert res["reauth_required"] is False
    assert res["launch_url"] == "http://127.0.0.1:8104/genesis-portal"
    assert "跨端免登白名单" in res["message"]
    assert any("unsupported_target" in rec.message and "genesis-portal" in rec.message for rec in caplog.records)
