"""OIDC Authorization Code + PKCE (S256) authentication client for Genesis AI."""

from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterator, TextIO
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx
import portalocker
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils

from jiuwenswarm.genesis_auth.config import (
    GenesisAuthConfig,
    load_genesis_auth_config,
    normalize_client_id,
    prefer_ipv4_loopback,
    reset_genesis_auth_config,
    save_genesis_auth_config,
)
from jiuwenswarm.genesis_auth.errors import (
    GenesisAuthError,
    make_auth_server_error,
    make_auth_timeout_error,
    make_auth_unreachable_error,
    make_discovery_error,
    make_id_token_error,
    make_invalid_client_or_redirect_error,
    make_refresh_failed_error,
    make_state_expired_error,
    make_token_exchange_error,
    make_user_cancelled_error,
)
from jiuwenswarm.genesis_auth.store import (
    AuthSessionIdentity,
    GenesisSessionRecord,
    GenesisSessionStore,
    GenesisUserProfile,
)

logger = logging.getLogger(__name__)

_FLOW_TTL_SECONDS = 600.0
_DISCOVERY_TTL_SECONDS = 300.0
_JWKS_TTL_SECONDS = 300.0
_CLOCK_SKEW_SECONDS = 60.0
_MAX_PENDING_FLOWS = 24
_DEFINITIVE_REFRESH_REJECTION_ERRORS = {"invalid_grant", "invalid_token", "expired_token"}
_TRANSIENT_REFRESH_ERROR_CODES = {
    "AUTH_TIMEOUT",
    "AUTH_UNREACHABLE",
    "AUTH_SERVER_ERROR",
    "AUTH_SESSION_BUSY",
    "DISCOVERY_FAILED",
    "INVALID_CLIENT_OR_REDIRECT",
}
_REFRESH_BACKOFF_BASE_SECONDS = 5.0
_REFRESH_BACKOFF_MAX_SECONDS = 60.0
_REFRESH_FLIGHT_WAIT_SECONDS = 45.0


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(segment: str) -> bytes:
    padded = segment + "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _compute_pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return _b64url_encode(digest)


def _decode_jwt_parts(token: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
    """Split and decode a JWS compact token into header, payload, signing input, signature."""
    parts = token.split(".")
    if len(parts) != 3:
        raise make_id_token_error("JWT 格式无效（非三段结构）")
    try:
        header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
        payload = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
        signature = _b64url_decode(parts[2])
    except Exception as exc:
        raise make_id_token_error("JWT Base64/JSON 解析失败") from exc
    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise make_id_token_error("JWT 头或载荷不是 JSON 对象")
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    return header, payload, signing_input, signature


def _jwk_int(value: str) -> int:
    return int.from_bytes(_b64url_decode(value), "big")


def _verify_jws_signature(
    header: dict[str, Any],
    signing_input: bytes,
    signature: bytes,
    jwks: dict[str, Any],
) -> bool:
    """Verify an RS*/ES* JWT signature against a JWKS keyset."""
    alg = str(header.get("alg", ""))
    kid = header.get("kid")
    keys = jwks.get("keys")
    if not isinstance(keys, list) or not keys:
        return False

    candidates = [
        key for key in keys
        if isinstance(key, dict) and (kid is None or key.get("kid") == kid)
    ]
    if not candidates and kid is not None:
        return False

    rsa_hashes: dict[str, hashes.HashAlgorithm] = {
        "RS256": hashes.SHA256(),
        "RS384": hashes.SHA384(),
        "RS512": hashes.SHA512(),
    }
    ec_specs: dict[str, tuple[ec.EllipticCurve, hashes.HashAlgorithm, int]] = {
        "ES256": (ec.SECP256R1(), hashes.SHA256(), 32),
        "ES384": (ec.SECP384R1(), hashes.SHA384(), 48),
        "ES512": (ec.SECP521R1(), hashes.SHA512(), 66),
    }

    for jwk in candidates:
        kty = str(jwk.get("kty", ""))
        try:
            if kty == "RSA" and alg in rsa_hashes:
                n_val = jwk.get("n")
                e_val = jwk.get("e")
                if not isinstance(n_val, str) or not isinstance(e_val, str):
                    continue
                pub_key = rsa.RSAPublicNumbers(_jwk_int(e_val), _jwk_int(n_val)).public_key()
                pub_key.verify(signature, signing_input, padding.PKCS1v15(), rsa_hashes[alg])
                return True
            if kty == "EC" and alg in ec_specs:
                x_val = jwk.get("x")
                y_val = jwk.get("y")
                if not isinstance(x_val, str) or not isinstance(y_val, str):
                    continue
                curve, hash_alg, coord_len = ec_specs[alg]
                if len(signature) != coord_len * 2:
                    continue
                r_int = int.from_bytes(signature[:coord_len], "big")
                s_int = int.from_bytes(signature[coord_len:], "big")
                der_sig = utils.encode_dss_signature(r_int, s_int)
                pub_key_ec = ec.EllipticCurvePublicNumbers(
                    _jwk_int(x_val),
                    _jwk_int(y_val),
                    curve,
                ).public_key()
                pub_key_ec.verify(der_sig, signing_input, ec.ECDSA(hash_alg))
                return True
        except InvalidSignature:
            continue
        except Exception:
            continue
    return False


def _rewrite_for_server(endpoint: str) -> str:
    """Apply IPv4 loopback optimization for backend-to-auth requests."""
    return prefer_ipv4_loopback(endpoint)


def _governance_managed() -> bool:
    try:
        from jiuwenswarm.genesis_governance.config import is_managed_release

        return bool(is_managed_release())
    except Exception:  # noqa: BLE001
        return False


_GOVERNANCE_WAKEUP_CODES: frozenset[str] = frozenset(
    {
        "GOVERNANCE_ENROLLMENT_REQUIRED",
        "GOVERNANCE_STREAM_REQUIRED",
        "WORKPAL_GOVERNANCE_REQUIRED",
        "GOVERNANCE_NOT_READY",
        "GOVERNANCE_REQUIRED",
    },
)


def _is_governance_wakeup_403(resp: httpx.Response) -> bool:
    if resp.status_code != 403:
        return False
    if str(resp.headers.get("X-WorkPal-Governance-Required") or "").strip() == "1":
        return True
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(body, dict):
        return False
    candidates: list[Any] = [body.get("code")]
    err = body.get("error")
    if isinstance(err, dict):
        candidates.append(err.get("code"))
    return any(str(c or "").strip().upper() in _GOVERNANCE_WAKEUP_CODES for c in candidates)


def _unpack_platform_probe(result: tuple[Any, ...]) -> tuple[bool, str, bool, bool, str]:
    """Support both 5-tuple and legacy 3-tuple platform probe results."""
    if len(result) >= 5:
        return bool(result[0]), str(result[1]), bool(result[2]), bool(result[3]), str(result[4])
    return bool(result[0]), str(result[1]), bool(result[2]), False, ""


def _is_safe_http_url(url: str) -> bool:
    """Validate that a URL uses http(s), has a hostname, and embeds no credentials."""
    trimmed = (url or "").strip()
    if not trimmed:
        return False
    parsed = urlsplit(trimmed)
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
    )


_SSO_TARGET_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")


def _normalize_sso_target_path(raw_path: str | None) -> str:
    """Validate and normalize an optional in-app relative path for Web SSO Handoff."""
    trimmed = (raw_path or "").strip()
    if not trimmed or trimmed == "/":
        return ""
    if len(trimmed) > 256 or not trimmed.startswith("/") or trimmed.startswith("//"):
        raise GenesisAuthError(
            code="INVALID_REQUEST",
            message="目标子路径格式无效",
            hint="仅允许以单个 / 开头的合法站内路径。",
            http_status=400,
        )
    normalized = trimmed.rstrip("/")
    if not normalized:
        return ""
    if not _SSO_TARGET_PATH_RE.match(normalized):
        raise GenesisAuthError(
            code="INVALID_REQUEST",
            message="目标子路径格式无效",
            hint="仅允许以单个 / 开头的合法站内路径。",
            http_status=400,
        )
    segments = normalized[1:].split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        raise GenesisAuthError(
            code="INVALID_REQUEST",
            message="目标子路径格式无效",
            hint="不允许包含空路径段或相对目录跳转。",
            http_status=400,
        )
    return normalized


def _is_same_issuer_origin(url: str, issuer: str) -> bool:
    """Ensure an IdP-issued handoff URL belongs to the configured Auth issuer origin."""
    if not _is_safe_http_url(url) or not _is_safe_http_url(issuer):
        return False
    ep = urlsplit(url)
    iss = urlsplit(issuer)
    if ep.scheme != iss.scheme or ep.port != iss.port:
        return False
    if ep.hostname == iss.hostname:
        return True
    loopback = {"127.0.0.1", "localhost"}
    return ep.hostname in loopback and iss.hostname in loopback


def _parse_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


def _rewrite_origin_for_browser(endpoint: str, issuer: str) -> str:
    """Keep browser-facing authorization URL aligned with configured issuer host."""
    if not endpoint:
        return endpoint
    ep = urlsplit(endpoint)
    iss = urlsplit(issuer)
    if ep.hostname in {"127.0.0.1", "localhost"} and iss.hostname in {"127.0.0.1", "localhost"}:
        if ep.netloc != iss.netloc and ep.port == iss.port:
            return urlunsplit((iss.scheme, iss.netloc, ep.path, ep.query, ep.fragment))
    return endpoint


def _safe_error_text(response: httpx.Response) -> tuple[str, str]:
    """Extract OAuth error / error_description without leaking raw HTML dumps."""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            err = str(payload.get("error") or payload.get("code") or "")
            desc = str(
                payload.get("error_description")
                or payload.get("message")
                or payload.get("detail")
                or ""
            )
            return err.strip(), desc.strip()[:300]
    except Exception:
        pass
    text = (response.text or "").strip()
    if text.startswith("<"):
        return "", f"HTTP {response.status_code}"
    return "", text[:200]


@dataclass
class _LoginFlow:
    """Transient PKCE login transaction tracked until callback or expiry."""

    flow_id: str
    state: str
    nonce: str
    code_verifier: str
    redirect_uri: str
    issuer: str
    client_id: str
    session_generation: str
    client_surface: str = ""
    created_at: float = field(default_factory=time.time)
    status: str = "pending"
    error: dict[str, Any] | None = None
    consumed: bool = False

    def is_expired(self) -> bool:
        return (time.time() - self.created_at) > _FLOW_TTL_SECONDS


HttpClientFactory = Callable[[float], httpx.Client]


@dataclass
class _RefreshFlight:
    """Single-flight coordination for one in-process token renewal."""

    identity: AuthSessionIdentity
    done: threading.Event = field(default_factory=threading.Event)
    record: GenesisSessionRecord | None = None
    error: GenesisAuthError | None = None


def _default_http_client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=False)


class GenesisAuthService:
    """Coordinator for Genesis AI OIDC PKCE login, session refresh, and probing."""

    def __init__(
        self,
        store: GenesisSessionStore | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        self._store = store if store is not None else GenesisSessionStore()
        self._http_factory = http_client_factory if http_client_factory is not None else _default_http_client
        self._flows_lock = threading.Lock()
        self._flows_by_id: dict[str, _LoginFlow] = {}
        self._flow_id_by_state: dict[str, str] = {}
        self._session_lock = threading.Lock()
        # Status readers must not wait for network I/O in credential mutations.
        self._runtime_auth_issues_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._discovery_cache: tuple[str, float, dict[str, Any]] | None = None
        self._jwks_cache: tuple[str, float, dict[str, Any]] | None = None
        self._last_error: dict[str, Any] | None = None
        self._runtime_auth_issues: dict[str, tuple[AuthSessionIdentity, str]] = {}
        self._refresh_coord_lock = threading.Lock()
        self._refresh_flight: _RefreshFlight | None = None
        self._refresh_backoff_identity: AuthSessionIdentity | None = None
        self._refresh_backoff_until = 0.0
        self._refresh_backoff_error: GenesisAuthError | None = None
        self._refresh_backoff_failures = 0

    def _refresh_backoff_error_for(self, identity: AuthSessionIdentity) -> GenesisAuthError | None:
        """Return the cached transient refresh failure while its backoff window is active."""
        with self._refresh_coord_lock:
            if (
                self._refresh_backoff_identity == identity
                and self._refresh_backoff_error is not None
                and time.monotonic() < self._refresh_backoff_until
            ):
                return self._refresh_backoff_error
            return None

    def _record_refresh_backoff(self, identity: AuthSessionIdentity, error: GenesisAuthError) -> None:
        """Record a refresh failure so retries back off instead of hammering a struggling IdP."""
        if error.code not in _TRANSIENT_REFRESH_ERROR_CODES:
            self._clear_refresh_backoff()
            return
        with self._refresh_coord_lock:
            if self._refresh_backoff_identity == identity:
                self._refresh_backoff_failures += 1
            else:
                self._refresh_backoff_identity = identity
                self._refresh_backoff_failures = 1
            delay = min(
                _REFRESH_BACKOFF_MAX_SECONDS,
                _REFRESH_BACKOFF_BASE_SECONDS * (2 ** (self._refresh_backoff_failures - 1)),
            )
            self._refresh_backoff_until = time.monotonic() + delay
            self._refresh_backoff_error = error

    def _clear_refresh_backoff(self) -> None:
        with self._refresh_coord_lock:
            self._refresh_backoff_identity = None
            self._refresh_backoff_until = 0.0
            self._refresh_backoff_error = None
            self._refresh_backoff_failures = 0

    def get_config(self) -> GenesisAuthConfig:
        """Return current active configuration."""
        return load_genesis_auth_config()

    def update_config(self, updates: dict[str, Any]) -> GenesisAuthConfig:
        """Save configuration and invalidate discovery/JWKS caches."""
        updated = save_genesis_auth_config(updates)
        with self._cache_lock:
            self._discovery_cache = None
            self._jwks_cache = None
        self._last_error = None
        self._clear_models_cache_safe()
        return updated

    def reset_config(self) -> GenesisAuthConfig:
        """Clear local configuration overrides and invalidate caches."""
        restored = reset_genesis_auth_config()
        with self._cache_lock:
            self._discovery_cache = None
            self._jwks_cache = None
        self._last_error = None
        self._clear_models_cache_safe()
        return restored

    def resolve_redirect_uri(self, request_origin: str = "") -> str:
        """Determine the exact OAuth callback URI.

        Uses the explicit configured redirect_uri if set; otherwise builds one
        from the caller's loopback origin.
        """
        cfg = self.get_config()
        if cfg.redirect_uri:
            return cfg.redirect_uri
        origin = (request_origin or "").strip().rstrip("/")
        if origin:
            parsed = urlsplit(origin)
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}/api/genesis/auth/callback"
        return "http://127.0.0.1:19199/api/genesis/auth/callback"

    def _load_active_session(self) -> GenesisSessionRecord | None:
        record = self._store.load()
        # 签发给旧客户端的令牌仍携带旧 ID，用户需以新客户端重新登录。
        if record is not None and normalize_client_id(record.client_id) != record.client_id:
            return None
        return record

    def get_status(self, request_origin: str = "", *, migrate_legacy: bool = True) -> dict[str, Any]:
        """Return frontend-safe authentication status and configuration summary."""
        cfg = self.get_config()
        effective_redirect = self.resolve_redirect_uri(request_origin)
        record = self._load_active_session()
        if record is None:
            return {
                "authenticated": False,
                "status": "signed_out",
                "session": None,
                "config": cfg.to_public_dict(effective_redirect),
                "last_error": self._last_error,
            }
        # Transparently migrate legacy v1 plaintext session files under the cross-process lock.
        if (
            migrate_legacy
            and record.credentials_protection == "legacy_plaintext_v1"
            and self._store.protector.active_scheme != "plaintext_fallback_v1"
        ):
            record = self._migrate_legacy_plaintext_session(record)
        token_valid = record.is_access_token_valid()
        status = "authenticated" if token_valid else ("needs_refresh" if record.refresh_token else "expired")
        summary = record.to_public_summary()
        with self._runtime_auth_issues_lock:
            active_issues = [
                msg
                for identity, msg in self._runtime_auth_issues.values()
                if identity == record.auth_identity and msg
            ]
        if active_issues:
            merged_issue = active_issues[0]
            summary["platform_auth_degraded"] = True
            summary["platform_auth_message"] = merged_issue
            if not summary.get("platform_status_message") or summary.get("platform_connected"):
                summary["platform_status_message"] = merged_issue
        return {
            "authenticated": token_valid or bool(record.refresh_token),
            "status": status,
            "session": summary,
            "config": cfg.to_public_dict(effective_redirect),
            "last_error": self._last_error,
        }

    def _migrate_legacy_plaintext_session(
        self,
        expected_record: GenesisSessionRecord,
    ) -> GenesisSessionRecord:
        """Upgrade a legacy v1 plaintext genesis_session.json to encrypted v2 under session lock."""
        try:
            with self._session_mutation():
                current = self._load_active_session()
                if (
                    current is not None
                    and current.auth_identity == expected_record.auth_identity
                    and current.credentials_protection == "legacy_plaintext_v1"
                ):
                    self._store.save(current)
                    return current
                return current if current is not None else expected_record
        except Exception as exc:
            logger.debug("Deferred legacy session encryption migration: %s", type(exc).__name__)
            return expected_record

    def start_login(self, request_origin: str = "", client_surface: str = "") -> dict[str, Any]:
        """Validate Auth server reachability and start a new OIDC PKCE flow.

        Pre-fetching OIDC discovery ensures that an unreachable or misconfigured
        auth server fails immediately with a clean UI error instead of opening
        a broken browser tab.
        """
        with self._session_mutation() as lock_file:
            session_generation = self._read_session_generation(lock_file)
            if not session_generation:
                session_generation = self._advance_session_generation(lock_file)
        cfg = self.get_config()
        if cfg.base_url:
            from jiuwenswarm.genesis_env.bridge import refresh_bootstrap_from_platform

            if refresh_bootstrap_from_platform(timeout=min(cfg.http_timeout_seconds, 3.0)) is not None:
                cfg = self.get_config()
        metadata = self._fetch_discovery(cfg, force=False)
        auth_endpoint = metadata.get("authorization_endpoint")
        if not isinstance(auth_endpoint, str) or not auth_endpoint:
            raise make_discovery_error(cfg.auth_issuer, "缺少 authorization_endpoint")

        normalized_surface = (client_surface or "").strip().lower()
        if normalized_surface not in {"desktop", "web"}:
            normalized_surface = ""

        redirect_uri = self.resolve_redirect_uri(request_origin)
        flow_id = secrets.token_urlsafe(18)
        state = secrets.token_urlsafe(24)
        nonce = secrets.token_urlsafe(24)
        code_verifier = secrets.token_urlsafe(48)
        code_challenge = _compute_pkce_challenge(code_verifier)

        flow = _LoginFlow(
            flow_id=flow_id,
            state=state,
            nonce=nonce,
            code_verifier=code_verifier,
            redirect_uri=redirect_uri,
            issuer=cfg.auth_issuer,
            client_id=cfg.client_id,
            session_generation=session_generation,
            client_surface=normalized_surface,
        )
        self._register_flow(flow)
        self._last_error = None

        browser_auth_endpoint = _rewrite_origin_for_browser(auth_endpoint, cfg.auth_issuer)
        requested_scope = cfg.scopes
        if _governance_managed() and "platform.workpal.audit.write" not in requested_scope.split():
            requested_scope = f"{requested_scope} platform.workpal.audit.write".strip()
        params = {
            "response_type": "code",
            "client_id": cfg.client_id,
            "redirect_uri": redirect_uri,
            "scope": requested_scope,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        separator = "&" if "?" in browser_auth_endpoint else "?"
        authorize_url = f"{browser_auth_endpoint}{separator}{urlencode(params)}"
        return {
            "flow_id": flow_id,
            "authorize_url": authorize_url,
            "redirect_uri": redirect_uri,
            "expires_in": int(_FLOW_TTL_SECONDS),
        }

    def poll_login(self, flow_id: str) -> dict[str, Any]:
        """Poll the state of an active PKCE login transaction."""
        with self._flows_lock:
            self._prune_expired_flows_locked()
            flow = self._flows_by_id.get(flow_id)
            if flow is None:
                return {
                    "flow_id": flow_id,
                    "status": "expired",
                    "error": make_state_expired_error().to_dict(),
                }
            if flow.status == "pending" and flow.is_expired():
                flow.status = "expired"
                flow.error = make_state_expired_error().to_dict()
            result: dict[str, Any] = {
                "flow_id": flow.flow_id,
                "status": flow.status,
                "error": flow.error,
            }
        if result["status"] == "completed":
            record = self._store.load()
            result["session"] = record.to_public_summary() if record else None
        return result

    def cancel_login(self, flow_id: str) -> dict[str, Any]:
        """Cancel an in-flight login flow."""
        with self._flows_lock:
            flow = self._flows_by_id.get(flow_id)
            if flow is not None and flow.status == "pending":
                flow.status = "cancelled"
                flow.consumed = True
                flow.error = make_user_cancelled_error().to_dict()
        return {"flow_id": flow_id, "status": "cancelled"}

    def complete_callback(self, query: dict[str, str]) -> tuple[bool, GenesisSessionRecord | None, GenesisAuthError | None]:
        """Handle the browser OAuth2 redirect callback and exchange the code."""
        state = (query.get("state") or "").strip()
        code = (query.get("code") or "").strip()
        oauth_error = (query.get("error") or "").strip()
        oauth_error_desc = (query.get("error_description") or "").strip()

        flow = self._consume_flow_by_state(state)
        if flow is None:
            if oauth_error:
                err = self._map_oauth_callback_error(
                    oauth_error,
                    oauth_error_desc,
                    self.get_config().client_id,
                    self.resolve_redirect_uri(),
                )
            else:
                err = make_state_expired_error("未找到对应的 state 或登录流程已过期")
            self._last_error = err.to_dict()
            return False, None, err

        if oauth_error:
            err = self._map_oauth_callback_error(
                oauth_error,
                oauth_error_desc,
                flow.client_id,
                flow.redirect_uri,
            )
            self._mark_flow_failed(flow, err)
            return False, None, err

        if not code:
            err = make_token_exchange_error("回调地址缺少授权码 (code)")
            self._mark_flow_failed(flow, err)
            return False, None, err

        cfg = self.get_config()
        try:
            metadata = self._fetch_discovery(cfg, force=False)
            tokens = self._exchange_code(cfg, metadata, flow, code)
            id_claims = self._verify_id_token(cfg, metadata, tokens.get("id_token"), flow.nonce)
            profile = self._build_user_profile(cfg, metadata, id_claims, tokens["access_token"])
            managed = _governance_managed()
            platform_ok, platform_msg, gateway_ready, auth_degraded, auth_msg = _unpack_platform_probe(
                self._probe_platform_for_login(cfg, tokens["access_token"], include_models=not managed),
            )
        except GenesisAuthError as exc:
            self._mark_flow_failed(flow, exc)
            return False, None, exc
        except Exception as exc:
            logger.exception("Unexpected error during Genesis OIDC callback")
            wrapped = make_token_exchange_error(str(exc))
            self._mark_flow_failed(flow, wrapped)
            return False, None, wrapped

        now = time.time()
        expires_in = self._parse_expires_in(tokens.get("expires_in"))
        raw_auth_time = id_claims.get("auth_time")
        auth_time = float(raw_auth_time) if isinstance(raw_auth_time, (int, float)) and raw_auth_time > 0 else now
        granted_scope = tokens.get("scope")
        scope_authoritative = isinstance(granted_scope, str) and bool(granted_scope.strip())
        managed_login = _governance_managed()
        record = GenesisSessionRecord(
            issuer=cfg.auth_issuer,
            client_id=flow.client_id,
            access_token=str(tokens["access_token"]),
            refresh_token=str(tokens.get("refresh_token") or ""),
            id_token=str(tokens.get("id_token") or ""),
            token_type=str(tokens.get("token_type") or "Bearer"),
            scope=str(granted_scope) if scope_authoritative else ("" if managed_login else cfg.scopes),
            expires_at=now + expires_in if expires_in > 0 else 0.0,
            obtained_at=now,
            auth_time=auth_time,
            auth_session_id=str(id_claims.get("sid") or ""),
            user=profile,
            platform_connected=platform_ok,
            platform_status_message=platform_msg,
            platform_auth_degraded=auth_degraded,
            platform_auth_message=auth_msg,
            model_gateway_ready=gateway_ready,
            governance_scope_authoritative=scope_authoritative,
            governance_login_ref=str(uuid.uuid4()),
            governance_login_at=now,
            governance_pending=True,
            governance_session_mode="managed" if managed_login else "verifying",
        )
        try:
            with self._session_mutation() as lock_file, self._flows_lock:
                if flow.status == "cancelled":
                    raise make_user_cancelled_error()
                if self._flows_by_id.get(flow.flow_id) is not flow or flow.is_expired():
                    raise make_state_expired_error()
                if self._read_session_generation(lock_file) != flow.session_generation:
                    raise make_user_cancelled_error()
                record.login_generation = self._advance_session_generation(lock_file)
                self._store.save(record)
                self._last_error = None
                self.clear_platform_auth_issue()
                flow.status = "completed"
                flow.error = None
        except GenesisAuthError as exc:
            self._mark_flow_failed(flow, exc)
            return False, None, exc
        except OSError:
            err = make_token_exchange_error("无法保存本机登录会话")
            self._mark_flow_failed(flow, err)
            return False, None, err
        self._clear_models_cache_safe()
        self._clear_refresh_backoff()
        return True, record, None

    @contextmanager
    def _session_mutation(self) -> Iterator[TextIO]:
        """Serialize credential changes by the desktop host and local development bridge."""
        lock_path = self._store.path.parent / "genesis_refresh.lock"
        with self._session_lock:
            lock_ctx = portalocker.Lock(str(lock_path), mode="a+", timeout=15.0)
            try:
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                lock_file = lock_ctx.acquire()
            except (OSError, portalocker.LockException) as exc:
                raise GenesisAuthError(
                    code="AUTH_SESSION_BUSY",
                    message="暂时无法更新本机登录会话",
                    hint="如果其他窗口正在更新登录状态，请稍后重试。",
                    http_status=503,
                ) from exc
            try:
                yield lock_file
            finally:
                try:
                    lock_ctx.release()
                except (OSError, portalocker.LockException):
                    logger.warning("Failed to release the local Genesis auth session lock")

    @staticmethod
    def _read_session_generation(lock_file: TextIO) -> str:
        lock_file.seek(0)
        return lock_file.read()

    @staticmethod
    def _advance_session_generation(lock_file: TextIO) -> str:
        # The non-secret generation survives sign-out and is guarded by the same lock as token writes.
        generation = secrets.token_hex(16)
        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(generation)
        lock_file.flush()
        return generation

    def update_governance_metadata(
        self,
        expected_login_generation: str,
        updates: dict[str, Any],
        *,
        expected_identity: AuthSessionIdentity | None = None,
    ) -> GenesisSessionRecord | None:
        """Merge governance metadata into the same login generation under the session lock."""
        allowed = {
            "governance_login_seq",
            "governance_login_at",
            "governance_client_ref",
            "governance_pending",
            "governance_verified_tenant_id",
            "governance_verified_user_id",
            "governance_verified_at",
            "governance_scope_authoritative",
            "governance_session_mode",
            "governance_deployment_id",
        }
        clean = {key: value for key, value in updates.items() if key in allowed}
        if not clean:
            return None
        if not expected_login_generation and expected_identity is None:
            return None
        with self._session_mutation() as lock_file:
            current = self._load_active_session()
            if current is None:
                return None
            if expected_login_generation:
                if current.login_generation != expected_login_generation:
                    return None
            else:
                # Legacy sessions persisted before login_generation was introduced:
                # match strictly by auth_identity and only when current.login_generation is empty.
                if current.login_generation or current.auth_identity != expected_identity:
                    return None
                clean = {
                    **clean,
                    "login_generation": self._advance_session_generation(lock_file),
                    "governance_login_ref": current.governance_login_ref or str(uuid.uuid4()),
                    "governance_login_at": current.governance_login_at or time.time(),
                }
            updated = replace(current, **clean)
            self._store.save(updated)
            return updated

    def refresh_session(
        self,
        force: bool = False,
        *,
        stale_access_token: str | None = None,
        probe_platform: bool | None = None,
        expected_identity: AuthSessionIdentity | None = None,
    ) -> GenesisSessionRecord:
        """Refresh the active session, optionally hydrating profile & platform health.

        The session lock keeps local credential changes ordered across WorkPal
        processes. Save rotated tokens before optional Platform probes.
        """
        should_probe = force if probe_platform is None else probe_platform
        with self._session_mutation():
            current = self._load_active_session()
            if current is None:
                raise make_refresh_failed_error("本地无已登录会话")
            if expected_identity is not None and current.auth_identity != expected_identity:
                raise make_refresh_failed_error("当前登录会话已更换，请重试原操作")

            cfg = self.get_config()
            access_valid = current.is_access_token_valid()
            # Another thread/process already rotated the token while we waited on the lock.
            if (
                stale_access_token
                and current.access_token != stale_access_token
                and current.is_access_token_unexpired()
            ):
                return current
            if not force and access_valid:
                return current

            if not current.refresh_token:
                if current.is_access_token_unexpired():
                    return self._refresh_in_place(cfg, current) if should_probe else current
                self._store.clear()
                self._clear_models_cache_safe()
                self._clear_refresh_backoff()
                err = make_refresh_failed_error("会话已过期，请重新登录")
                self._last_error = err.to_dict()
                raise err

            if not force:
                cached_failure = self._refresh_backoff_error_for(current.auth_identity)
                if cached_failure is not None:
                    raise cached_failure

            try:
                metadata = self._fetch_discovery(cfg, force=False)
            except GenesisAuthError as exc:
                self._record_refresh_backoff(current.auth_identity, exc)
                raise
            token_endpoint = metadata.get("token_endpoint")
            if not isinstance(token_endpoint, str) or not token_endpoint:
                err = make_discovery_error(cfg.auth_issuer, "缺少 token_endpoint")
                self._record_refresh_backoff(current.auth_identity, err)
                raise err

            try:
                with self._http_factory(cfg.http_timeout_seconds) as client:
                    response = client.post(
                        _rewrite_for_server(token_endpoint),
                        data={
                            "grant_type": "refresh_token",
                            "client_id": current.client_id or cfg.client_id,
                            "refresh_token": current.refresh_token,
                        },
                        headers={"Accept": "application/json"},
                    )
            except httpx.TimeoutException as exc:
                err = make_auth_timeout_error(cfg.auth_issuer, str(exc))
                self._last_error = err.to_dict()
                self._record_refresh_backoff(current.auth_identity, err)
                raise err from exc
            except httpx.HTTPError as exc:
                err = make_auth_unreachable_error(cfg.auth_issuer, str(exc))
                self._last_error = err.to_dict()
                self._record_refresh_backoff(current.auth_identity, err)
                raise err from exc

            if response.status_code >= 500 or response.status_code == 429:
                err = make_auth_server_error(response.status_code)
                self._last_error = err.to_dict()
                self._record_refresh_backoff(current.auth_identity, err)
                raise err

            if response.status_code != 200:
                try:
                    error_payload = response.json()
                except ValueError:
                    error_payload = None
                oauth_err = error_payload.get("error") if isinstance(error_payload, dict) else None
                if (
                    isinstance(oauth_err, str)
                    and oauth_err in _DEFINITIVE_REFRESH_REJECTION_ERRORS
                    and response.status_code in {400, 401}
                ):
                    self._store.clear()
                    self._clear_models_cache_safe()
                    self._clear_refresh_backoff()
                    err = make_refresh_failed_error("认证中心确认刷新授权已失效")
                elif oauth_err in ("invalid_client", "unauthorized_client", "unsupported_grant_type"):
                    config_err = make_invalid_client_or_redirect_error(
                        current.client_id or cfg.client_id,
                        self.resolve_redirect_uri(),
                        oauth_err,
                    )
                    self._record_refresh_backoff(current.auth_identity, config_err)
                    if current.is_access_token_unexpired():
                        return self._refresh_in_place(cfg, current) if should_probe else current
                    err = config_err
                else:
                    err = make_auth_server_error(response.status_code)
                    self._record_refresh_backoff(current.auth_identity, err)
                self._last_error = err.to_dict()
                raise err

            try:
                tokens = response.json()
            except ValueError as exc:
                err = make_token_exchange_error("刷新接口返回非 JSON 响应")
                self._last_error = err.to_dict()
                raise err from exc

            access_token = tokens.get("access_token") if isinstance(tokens, dict) else None
            if not isinstance(access_token, str) or not access_token:
                err = make_token_exchange_error("刷新响应缺少 access_token")
                self._last_error = err.to_dict()
                raise err

            now = time.time()
            expires_in = self._parse_expires_in(tokens.get("expires_in"))
            new_refresh = str(tokens.get("refresh_token") or current.refresh_token)
            new_id_token = str(tokens.get("id_token") or current.id_token)

            # Persist rotated credentials immediately before any optional Platform HTTP probe
            # so a crash or probe failure can never lose a newly rotated one-time refresh_token.
            rotated = replace(
                current,
                access_token=access_token,
                refresh_token=new_refresh,
                id_token=new_id_token,
                token_type=str(tokens.get("token_type") or current.token_type),
                scope=str(tokens.get("scope") or current.scope),
                expires_at=now + expires_in if expires_in > 0 else 0.0,
                obtained_at=now,
                platform_auth_degraded=False,
                platform_auth_message="",
            )
            self._store.save(rotated)
            self._last_error = None
            self._clear_refresh_backoff()
            self.clear_platform_auth_issue()
            return self._refresh_in_place(cfg, rotated) if should_probe else rotated

    def _refresh_in_place(
        self,
        cfg: GenesisAuthConfig,
        current: GenesisSessionRecord,
    ) -> GenesisSessionRecord:
        """Refresh user profile and platform status using an already-valid access token."""
        hydrated_user = self._hydrate_profile_from_platform(cfg, current.access_token, current.user)
        is_confirmed_managed = _governance_managed() or current.governance_session_mode == "managed"
        include_models = not is_confirmed_managed
        platform_ok, platform_msg, gateway_ready, auth_degraded, auth_msg = _unpack_platform_probe(
            self._probe_platform_for_login(
                cfg,
                current.access_token,
                include_models=include_models,
            ),
        )
        if not include_models and platform_ok:
            gateway_ready = current.model_gateway_ready
        if not platform_ok:
            try:
                from jiuwenswarm.genesis_governance.gating import record_governance_health_error

                record_governance_health_error(
                    "sync",
                    "AUTH_EXPIRED" if auth_degraded else "DEPENDENCY_DOWN",
                )
            except Exception:  # noqa: BLE001
                pass
        updated = replace(
            current,
            user=hydrated_user,
            platform_connected=platform_ok,
            platform_status_message=platform_msg,
            platform_auth_degraded=auth_degraded,
            platform_auth_message=auth_msg,
            model_gateway_ready=gateway_ready,
        )
        self._store.save(updated)
        self._last_error = None
        self.clear_platform_auth_issue()
        return updated

    def _acquire_refresh_flight(
        self,
        record: GenesisSessionRecord,
    ) -> tuple[_RefreshFlight | None, bool]:
        with self._refresh_coord_lock:
            flight = self._refresh_flight
            if flight is None:
                flight = _RefreshFlight(identity=record.auth_identity)
                self._refresh_flight = flight
                return flight, True
            if flight.identity == record.auth_identity:
                return flight, False
            return None, True

    def _finish_refresh_flight(
        self,
        flight: _RefreshFlight,
        *,
        record: GenesisSessionRecord | None = None,
        error: GenesisAuthError | None = None,
    ) -> None:
        flight.record = record
        flight.error = error
        with self._refresh_coord_lock:
            if self._refresh_flight is flight:
                self._refresh_flight = None
        flight.done.set()

    def _await_refresh_flight(
        self,
        flight: _RefreshFlight,
        record: GenesisSessionRecord,
    ) -> GenesisSessionRecord:
        if not flight.done.wait(timeout=_REFRESH_FLIGHT_WAIT_SECONDS):
            raise make_auth_timeout_error(self.get_config().auth_issuer, "等待本机令牌刷新超时")
        if flight.record is not None and flight.record.auth_identity == record.auth_identity:
            return flight.record
        if flight.error is not None:
            current = self._store.load()
            if (
                current is not None
                and current.auth_identity == record.auth_identity
                and current.is_access_token_unexpired()
            ):
                return current
            raise flight.error
        current = self._store.load()
        if current is not None and current.auth_identity == record.auth_identity:
            return current
        raise make_refresh_failed_error("未登录启元 AI")

    def get_valid_session(self) -> GenesisSessionRecord:
        """Return the current identity and usable token for downstream WorkPal consumers.

        Proactively rotates the token before expiry. Concurrent callers share a
        single in-process refresh attempt, and transient auth-server failures are
        retried with backoff. If the current access_token is still unexpired when
        renewal fails transiently, it is returned so conversations are not interrupted.
        """
        record = self._load_active_session()
        if record is None:
            raise make_refresh_failed_error("未登录启元 AI")
        if record.is_access_token_valid():
            return record

        flight, is_leader = self._acquire_refresh_flight(record)
        if flight is not None and not is_leader:
            if record.is_access_token_unexpired():
                return record
            return self._await_refresh_flight(flight, record)

        try:
            result = self.refresh_session(
                force=False,
                stale_access_token=record.access_token,
                probe_platform=False,
                expected_identity=record.auth_identity,
            )
        except GenesisAuthError as exc:
            if flight is not None:
                self._finish_refresh_flight(flight, error=exc)
            if exc.code in _TRANSIENT_REFRESH_ERROR_CODES:
                current = self._store.load()
                if (
                    current is not None
                    and current.auth_identity == record.auth_identity
                    and current.is_access_token_unexpired()
                ):
                    return current
            raise
        except Exception as exc:
            if flight is not None:
                issuer = ""
                try:
                    issuer = self.get_config().auth_issuer
                except Exception:
                    pass
                self._finish_refresh_flight(
                    flight,
                    error=make_auth_unreachable_error(issuer, type(exc).__name__),
                )
            raise
        if flight is not None:
            self._finish_refresh_flight(flight, record=result)
        return result

    def get_valid_access_token(self) -> str:
        """Return a usable Bearer access token for downstream WorkPal consumers."""
        return self.get_valid_session().access_token

    def report_platform_auth_issue(
        self,
        *,
        expected_identity: AuthSessionIdentity,
        message: str,
        source: str = "default",
    ) -> None:
        """Record a runtime 401/auth mismatch scoped by capability domain so UI avoids a false green badge."""
        cleaned = (message or "").strip() or "平台受权接口鉴权未通过（HTTP 401），请重新登录"
        key = (source or "default").strip() or "default"
        with self._runtime_auth_issues_lock:
            self._runtime_auth_issues[key] = (expected_identity, cleaned)

    def clear_platform_auth_issue(
        self,
        *,
        expected_identity: AuthSessionIdentity | None = None,
        source: str | None = None,
    ) -> None:
        """Clear runtime platform auth warning for a specific capability domain (or all domains)."""
        with self._runtime_auth_issues_lock:
            if not self._runtime_auth_issues:
                return
            if source is None:
                if expected_identity is None:
                    self._runtime_auth_issues.clear()
                else:
                    for key in [k for k, (ident, _) in self._runtime_auth_issues.items() if ident == expected_identity]:
                        self._runtime_auth_issues.pop(key, None)
                return
            key = source.strip() or "default"
            existing = self._runtime_auth_issues.get(key)
            if existing is not None and (expected_identity is None or existing[0] == expected_identity):
                self._runtime_auth_issues.pop(key, None)

    def request_with_auth_retry(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout_seconds: float | None = None,
        http_client_factory: HttpClientFactory | None = None,
        report_401_issue: bool = True,
        issue_source: str = "default",
    ) -> tuple[httpx.Response, GenesisSessionRecord]:
        """Execute an authorized HTTP request with a single forced-refresh retry on HTTP 401.

        If the server still returns HTTP 401 after forced refresh (e.g., audience/scope
        mismatch or revoked server-side authorization), records a domain-scoped runtime
        auth warning so the account status badge degrades instead of staying green.
        """
        cfg = self.get_config()
        session = self.get_valid_session()
        client_factory = http_client_factory if http_client_factory is not None else self._http_factory
        effective_timeout = timeout_seconds if timeout_seconds is not None else cfg.http_timeout_seconds
        req_headers = {
            "Accept": "application/json",
            **(headers or {}),
            "Authorization": f"Bearer {session.access_token}",
        }
        rewritten_url = _rewrite_for_server(url)

        with client_factory(effective_timeout) as client:
            response = client.request(
                method,
                rewritten_url,
                params=params,
                json=json_body,
                headers=req_headers,
            )
            if response.status_code == 401:
                stale_token = session.access_token
                try:
                    refreshed = self.refresh_session(
                        force=True,
                        stale_access_token=stale_token,
                        probe_platform=False,
                        expected_identity=session.auth_identity,
                    )
                except GenesisAuthError as exc:
                    if exc.code == "SESSION_EXPIRED" or exc.http_status == 401:
                        raise
                    # Transient refresh outage (5xx/network): surface the original 401 without clearing session.
                    return response, session

                if refreshed.access_token and refreshed.access_token != stale_token:
                    session = refreshed
                    req_headers["Authorization"] = f"Bearer {refreshed.access_token}"
                    response = client.request(
                        method,
                        rewritten_url,
                        params=params,
                        json=json_body,
                        headers=req_headers,
                    )

        if response.status_code == 401 and report_401_issue:
            self.report_platform_auth_issue(
                expected_identity=session.auth_identity,
                message="平台受权接口返回 HTTP 401，请重新登录或核对客户端受众权限",
                source=issue_source,
            )
        elif response.status_code < 400 and report_401_issue:
            self.clear_platform_auth_issue(
                expected_identity=session.auth_identity,
                source=issue_source,
            )

        return response, session

    def request_sso_launch(
        self,
        *,
        target_app: str,
        fallback_url: str = "",
        target_path: str = "",
        surface: str = "external_browser",
        http_client_factory: HttpClientFactory | None = None,
    ) -> dict[str, Any]:
        """Request a one-time Web SSO Handoff launch URL from Genesis Auth (with graceful fallback).

        Primary path: POST <auth_issuer>/oauth2/web-sso-handoff (native IdP ticket -> 302 redirect).
        Compatibility path (embedded only): POST <platform_base_url>/api/v1/auth/sso/exchange-code.
        Always degrades cleanly to fallback_url when the endpoint is unavailable or unreachable.
        """
        cleaned_target = (target_app or "").strip()
        if not cleaned_target or len(cleaned_target) > 128:
            raise GenesisAuthError(
                code="INVALID_REQUEST",
                message="缺少有效的目标应用标识",
                hint="请提供合法的 target_app 参数。",
                http_status=400,
            )

        normalized_target_path = _normalize_sso_target_path(target_path)

        cfg = self.get_config()
        resolved_fallback = (fallback_url or "").strip()
        if not resolved_fallback:
            if cleaned_target == "genesis-studio":
                resolved_fallback = cfg.studio_web_url
            elif cleaned_target == "genesis-assistant":
                resolved_fallback = cfg.assistant_web_url
            elif cleaned_target == "genesis-admin":
                resolved_fallback = cfg.admin_web_url
            elif cleaned_target == "genesis-portal":
                resolved_fallback = cfg.portal_web_url
            if resolved_fallback and normalized_target_path:
                resolved_fallback = f"{resolved_fallback.rstrip('/')}{normalized_target_path}"

        if resolved_fallback and not _is_safe_http_url(resolved_fallback):
            raise GenesisAuthError(
                code="INVALID_REQUEST",
                message="目标地址格式无效",
                hint="仅允许 http:// 或 https:// 且不包含内嵌凭据的地址。",
                http_status=400,
            )

        normalized_surface = (surface or "external_browser").strip().lower()
        if normalized_surface not in {"external_browser", "workpal_embedded"}:
            normalized_surface = "external_browser"

        record = self._load_active_session()
        if record is None or (not record.is_access_token_valid() and not record.refresh_token):
            return {
                "supported": False,
                "mode": "direct",
                "reason": "not_authenticated",
                "reauth_required": False,
                "launch_url": resolved_fallback,
                "bootstrap_url": None,
                "expires_in": None,
                "message": "",
            }

        org_id = (record.user.tenant_id or "").strip()
        timeout = min(cfg.http_timeout_seconds, 5.0)
        issuer = (cfg.auth_issuer or "").strip().rstrip("/")
        handoff_endpoint = f"{issuer}/oauth2/web-sso-handoff" if issuer else ""

        if handoff_endpoint:
            handoff_payload: dict[str, Any] = {
                "target_app": cleaned_target,
                "org_id": org_id or None,
                "surface": normalized_surface,
            }
            if normalized_target_path:
                handoff_payload["target_path"] = normalized_target_path
            try:
                resp, _ = self.request_with_auth_retry(
                    "POST",
                    handoff_endpoint,
                    json_body=handoff_payload,
                    headers={"Content-Type": "application/json"},
                    timeout_seconds=timeout,
                    http_client_factory=http_client_factory,
                    report_401_issue=False,
                )
            except GenesisAuthError as exc:
                if exc.code == "SESSION_EXPIRED":
                    return {
                        "supported": False,
                        "mode": "direct",
                        "reason": "session_expired",
                        "reauth_required": True,
                        "launch_url": resolved_fallback,
                        "bootstrap_url": None,
                        "expires_in": None,
                        "message": "启元 AI 登录会话已失效，请重新登录",
                    }
                return {
                    "supported": False,
                    "mode": "direct",
                    "reason": "token_unavailable",
                    "reauth_required": False,
                    "launch_url": resolved_fallback,
                    "bootstrap_url": None,
                    "expires_in": None,
                    "message": "",
                }
            except Exception as exc:
                logger.info("Auth web-sso-handoff unavailable: %s", type(exc).__name__)
                return {
                    "supported": False,
                    "mode": "direct",
                    "reason": "network_error",
                    "reauth_required": False,
                    "launch_url": resolved_fallback,
                    "bootstrap_url": None,
                    "expires_in": None,
                    "message": "",
                }

            if resp.status_code == 200:
                try:
                    body = resp.json()
                except ValueError:
                    body = None
                raw_launch = body.get("launch_url") if isinstance(body, dict) else None
                if isinstance(raw_launch, str) and _is_same_issuer_origin(raw_launch, cfg.auth_issuer):
                    browser_url = _rewrite_origin_for_browser(raw_launch.strip(), cfg.auth_issuer)
                    mode = str(body.get("mode") or "handoff_redirect")
                    return {
                        "supported": True,
                        "mode": mode,
                        "reason": None,
                        "reauth_required": False,
                        "launch_url": browser_url,
                        "bootstrap_url": browser_url,
                        "expires_in": _parse_positive_int(body.get("expires_in"), 30),
                        "message": "",
                    }
                if isinstance(raw_launch, str) and raw_launch.strip():
                    logger.warning("Rejected web-sso-handoff launch_url outside configured auth issuer origin")
                    return {
                        "supported": False,
                        "mode": "direct",
                        "reason": "untrusted_launch_origin",
                        "reauth_required": False,
                        "launch_url": resolved_fallback,
                        "bootstrap_url": None,
                        "expires_in": None,
                        "message": "",
                    }
            elif resp.status_code == 403:
                err_code, err_desc = _safe_error_text(resp)
                if err_code.lower() == "reauth_required":
                    return {
                        "supported": False,
                        "mode": "direct",
                        "reason": "reauth_required",
                        "reauth_required": True,
                        "launch_url": resolved_fallback,
                        "bootstrap_url": None,
                        "expires_in": None,
                        "message": err_desc or "为保障账号安全，网页端需重新验证身份",
                    }
                logger.warning(
                    "Auth web-sso-handoff forbidden: target_app=%s error=%s",
                    cleaned_target,
                    err_code or "forbidden",
                )
                return {
                    "supported": False,
                    "mode": "direct",
                    "reason": "forbidden",
                    "reauth_required": False,
                    "launch_url": resolved_fallback,
                    "bootstrap_url": None,
                    "expires_in": None,
                    "message": "",
                }
            elif resp.status_code not in {404, 405, 501}:
                err_code, err_desc = _safe_error_text(resp)
                normalized_code = err_code.strip().lower()
                safe_reason = (
                    normalized_code
                    if normalized_code and re.fullmatch(r"[a-z0-9_]{2,64}", normalized_code)
                    else f"http_{resp.status_code}"
                )
                logger.warning(
                    "Auth web-sso-handoff degraded to direct open: target_app=%s status=%d reason=%s",
                    cleaned_target,
                    resp.status_code,
                    safe_reason,
                )
                degraded_message = ""
                if normalized_code == "unsupported_target":
                    degraded_message = err_desc or "当前目标应用暂未开通跨端免登，已为你直接打开页面"
                return {
                    "supported": False,
                    "mode": "direct",
                    "reason": safe_reason,
                    "reauth_required": False,
                    "launch_url": resolved_fallback,
                    "bootstrap_url": None,
                    "expires_in": None,
                    "message": degraded_message,
                }

        # Compatibility fallback for embedded Electron partition using legacy Platform exchange endpoint.
        platform_base = (cfg.platform_base_url or "").strip().rstrip("/")
        if normalized_surface == "workpal_embedded" and platform_base:
            legacy_ep = f"{platform_base}/api/v1/auth/sso/exchange-code"
            try:
                legacy_resp, _ = self.request_with_auth_retry(
                    "POST",
                    legacy_ep,
                    json_body={
                        "target_partition": "workpal_desktop",
                        "org_id": org_id or None,
                        "app_id": cleaned_target,
                    },
                    headers={"Content-Type": "application/json"},
                    timeout_seconds=timeout,
                    http_client_factory=http_client_factory,
                    report_401_issue=False,
                )
                if legacy_resp.status_code == 200:
                    body = legacy_resp.json()
                    raw_bootstrap = body.get("bootstrap_url") if isinstance(body, dict) else None
                    if isinstance(raw_bootstrap, str) and _is_same_issuer_origin(raw_bootstrap, cfg.auth_issuer):
                        browser_boot = _rewrite_origin_for_browser(raw_bootstrap.strip(), cfg.auth_issuer)
                        return {
                            "supported": True,
                            "mode": "bootstrap_only",
                            "reason": None,
                            "reauth_required": False,
                            "launch_url": resolved_fallback,
                            "bootstrap_url": browser_boot,
                            "expires_in": _parse_positive_int(body.get("expires_in"), 30),
                            "message": "",
                        }
            except GenesisAuthError as exc:
                if exc.code == "SESSION_EXPIRED":
                    return {
                        "supported": False,
                        "mode": "direct",
                        "reason": "session_expired",
                        "reauth_required": True,
                        "launch_url": resolved_fallback,
                        "bootstrap_url": None,
                        "expires_in": None,
                        "message": "启元 AI 登录会话已失效，请重新登录",
                    }
            except Exception as exc:
                logger.info("Legacy Platform SSO exchange unavailable: %s", type(exc).__name__)

        return {
            "supported": False,
            "mode": "direct",
            "reason": "endpoint_not_enabled",
            "reauth_required": False,
            "launch_url": resolved_fallback,
            "bootstrap_url": None,
            "expires_in": None,
            "message": "",
        }

    def logout(self, unified: bool = False) -> dict[str, Any]:
        """Clear local session and best-effort revoke remote refresh token."""
        with self._session_mutation() as lock_file, self._flows_lock:
            record = self._store.load()
            cfg = self.get_config()
            self._advance_session_generation(lock_file)
            self._store.clear()
            for flow in self._flows_by_id.values():
                if flow.status == "pending":
                    flow.status = "cancelled"
                    flow.consumed = True
                    flow.error = make_user_cancelled_error().to_dict()
            self._last_error = None
            self.clear_platform_auth_issue()
        self._clear_models_cache_safe()
        self._clear_refresh_backoff()

        revoked_remote = False
        logout_url: str | None = None

        if record is not None:
            try:
                metadata = self._fetch_discovery(cfg, force=False)
            except GenesisAuthError:
                metadata = {}

            revocation_ep = metadata.get("revocation_endpoint")
            if isinstance(revocation_ep, str) and revocation_ep and record.refresh_token:
                try:
                    with self._http_factory(min(cfg.http_timeout_seconds, 5.0)) as client:
                        resp = client.post(
                            _rewrite_for_server(revocation_ep),
                            data={
                                "client_id": record.client_id or cfg.client_id,
                                "token": record.refresh_token,
                                "token_type_hint": "refresh_token",
                            },
                        )
                        revoked_remote = resp.is_success
                except Exception as exc:
                    logger.warning("Remote refresh token revocation failed: %s", type(exc).__name__)

            if unified:
                end_session_ep = metadata.get("end_session_endpoint")
                if isinstance(end_session_ep, str) and end_session_ep:
                    browser_end_ep = _rewrite_origin_for_browser(end_session_ep, cfg.auth_issuer)
                    params: dict[str, str] = {"client_id": record.client_id or cfg.client_id}
                    if record.id_token:
                        params["id_token_hint"] = record.id_token
                    logout_url = f"{browser_end_ep}?{urlencode(params)}"

        return {
            "logged_out": True,
            "revoked_remote": revoked_remote,
            "logout_url": logout_url,
        }

    @staticmethod
    def _clear_models_cache_safe() -> None:
        try:
            from jiuwenswarm.genesis_models.catalog import clear_genesis_models_cache

            clear_genesis_models_cache()
        except Exception:
            pass
        try:
            from jiuwenswarm.genesis_skills.admission import clear_genesis_skills_admission
            from jiuwenswarm.genesis_skills.client import clear_genesis_skills_cache

            clear_genesis_skills_cache()
            clear_genesis_skills_admission()
        except Exception:
            pass

    def probe_connectivity(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        """Check reachability of Genesis Auth (OIDC discovery) and Platform health."""
        cfg = self.get_config()
        override_map = overrides or {}
        override_base = str(override_map.get("base_url") or "").strip().rstrip("/")
        raw_issuer = str(override_map.get("auth_issuer") or "").strip().rstrip("/")
        raw_platform = str(override_map.get("platform_base_url") or "").strip().rstrip("/")
        if override_base and not raw_issuer:
            issuer = f"{override_base}/genesis-auth"
        else:
            issuer = raw_issuer or cfg.auth_issuer.strip().rstrip("/")
        if override_base and not raw_platform:
            platform_url = override_base
        else:
            platform_url = raw_platform or cfg.platform_base_url.strip().rstrip("/")
        temp_cfg = GenesisAuthConfig(
            auth_issuer=issuer,
            platform_base_url=platform_url,
            assistant_web_url=cfg.assistant_web_url,
            studio_web_url=cfg.studio_web_url,
            admin_web_url=cfg.admin_web_url,
            client_id=normalize_client_id(str((overrides or {}).get("client_id") or cfg.client_id).strip()),
            scopes=cfg.scopes,
            redirect_uri=cfg.redirect_uri,
            http_timeout_seconds=min(cfg.http_timeout_seconds, 6.0),
        )

        auth_probe: dict[str, Any]
        t0 = time.perf_counter()
        try:
            meta = self._fetch_discovery(temp_cfg, force=True)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            auth_probe = {
                "ok": True,
                "latency_ms": latency_ms,
                "issuer": meta.get("issuer", issuer),
                "message": "启元认证服务连接正常",
            }
        except GenesisAuthError as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            auth_probe = {
                "ok": False,
                "latency_ms": latency_ms,
                "error": exc.to_dict(),
            }

        platform_probe: dict[str, Any]
        if not platform_url:
            platform_probe = {
                "ok": False,
                "skipped": True,
                "message": "未配置平台地址",
            }
        else:
            t1 = time.perf_counter()
            try:
                health_url = _rewrite_for_server(f"{platform_url}/api/v1/health")
                with self._http_factory(temp_cfg.http_timeout_seconds) as client:
                    resp = client.get(health_url, headers={"Accept": "application/json"})
                latency_ms = int((time.perf_counter() - t1) * 1000)
                if resp.status_code < 400:
                    platform_probe = {
                        "ok": True,
                        "latency_ms": latency_ms,
                        "message": "启元平台连接正常",
                    }
                    if (
                        (not override_base or override_base == cfg.base_url.rstrip("/"))
                        and platform_url == cfg.platform_base_url.strip().rstrip("/")
                    ):
                        try:
                            from jiuwenswarm.genesis_env.bridge import refresh_bootstrap_from_platform

                            refresh_bootstrap_from_platform(timeout=min(temp_cfg.http_timeout_seconds, 3.0))
                        except Exception:
                            logger.debug("Ignoring bootstrap refresh failure during connectivity probe", exc_info=True)
                else:
                    platform_probe = {
                        "ok": False,
                        "latency_ms": latency_ms,
                        "message": f"启元平台返回 HTTP {resp.status_code}",
                    }
            except httpx.TimeoutException:
                platform_probe = {
                    "ok": False,
                    "latency_ms": int((time.perf_counter() - t1) * 1000),
                    "message": "连接启元平台超时（不影响完成账号登录）",
                }
            except httpx.HTTPError:
                platform_probe = {
                    "ok": False,
                    "latency_ms": int((time.perf_counter() - t1) * 1000),
                    "message": "暂无法连接到启元平台（不影响完成账号登录）",
                }

        return {
            "auth": auth_probe,
            "platform": platform_probe,
        }

    def _register_flow(self, flow: _LoginFlow) -> None:
        with self._flows_lock:
            self._prune_expired_flows_locked()
            if len(self._flows_by_id) >= _MAX_PENDING_FLOWS:
                oldest = min(self._flows_by_id.values(), key=lambda item: item.created_at)
                self._flows_by_id.pop(oldest.flow_id, None)
                self._flow_id_by_state.pop(oldest.state, None)
            self._flows_by_id[flow.flow_id] = flow
            self._flow_id_by_state[flow.state] = flow.flow_id

    def _prune_expired_flows_locked(self) -> None:
        expired_ids = [
            fid for fid, item in self._flows_by_id.items()
            if item.is_expired() and item.status == "pending"
        ]
        for fid in expired_ids:
            item = self._flows_by_id.get(fid)
            if item is not None:
                item.status = "expired"
                item.error = make_state_expired_error().to_dict()

    def get_flow_client_surface(self, state: str) -> str:
        """Return the normalized client surface ('desktop', 'web', or '') for a login state."""
        normalized_state = (state or "").strip()
        if not normalized_state:
            return ""
        with self._flows_lock:
            flow_id = self._flow_id_by_state.get(normalized_state)
            if not flow_id:
                return ""
            flow = self._flows_by_id.get(flow_id)
            return flow.client_surface if flow is not None else ""

    def _consume_flow_by_state(self, state: str) -> _LoginFlow | None:
        if not state:
            return None
        with self._flows_lock:
            flow_id = self._flow_id_by_state.get(state)
            if not flow_id:
                return None
            flow = self._flows_by_id.get(flow_id)
            if flow is None or flow.consumed or flow.is_expired():
                return None
            flow.consumed = True
            return flow

    def _mark_flow_failed(self, flow: _LoginFlow, err: GenesisAuthError) -> None:
        err_dict = err.to_dict()
        with self._flows_lock:
            if flow.status != "pending":
                return
            self._last_error = err_dict
            flow.status = "cancelled" if err.code == "USER_CANCELLED" else "error"
            flow.error = err_dict

    def _map_oauth_callback_error(
        self,
        oauth_error: str,
        oauth_error_desc: str,
        client_id: str,
        redirect_uri: str,
    ) -> GenesisAuthError:
        normalized = oauth_error.lower()
        if normalized == "access_denied":
            return make_user_cancelled_error(oauth_error_desc)
        if normalized in {
            "invalid_client",
            "unauthorized_client",
            "invalid_redirect_uri",
            "invalid_scope",
            "invalid_request",
        }:
            return make_invalid_client_or_redirect_error(
                client_id=client_id,
                redirect_uri=redirect_uri,
                oauth_error=oauth_error,
                detail=oauth_error_desc,
            )
        return make_token_exchange_error(f"{oauth_error}: {oauth_error_desc}".strip(": "))

    def _fetch_discovery(self, cfg: GenesisAuthConfig, *, force: bool) -> dict[str, Any]:
        issuer = cfg.auth_issuer.rstrip("/")
        now = time.time()
        with self._cache_lock:
            if (
                not force
                and self._discovery_cache is not None
                and self._discovery_cache[0] == issuer
                and (now - self._discovery_cache[1]) < _DISCOVERY_TTL_SECONDS
            ):
                return self._discovery_cache[2]

        url = _rewrite_for_server(f"{issuer}/.well-known/openid-configuration")
        try:
            with self._http_factory(cfg.http_timeout_seconds) as client:
                response = client.get(url, headers={"Accept": "application/json"})
        except httpx.TimeoutException as exc:
            err = make_auth_timeout_error(issuer, str(exc))
            self._last_error = err.to_dict()
            raise err from exc
        except httpx.HTTPError as exc:
            err = make_auth_unreachable_error(issuer, str(exc))
            self._last_error = err.to_dict()
            raise err from exc

        if response.status_code >= 500:
            _, desc = _safe_error_text(response)
            err = make_auth_server_error(response.status_code, desc)
            self._last_error = err.to_dict()
            raise err
        if response.status_code != 200:
            _, desc = _safe_error_text(response)
            err = make_discovery_error(issuer, f"HTTP {response.status_code}: {desc}".strip(": "))
            self._last_error = err.to_dict()
            raise err

        try:
            metadata = response.json()
        except ValueError as exc:
            err = make_discovery_error(issuer, "发现文档不是有效的 JSON")
            self._last_error = err.to_dict()
            raise err from exc

        if (
            not isinstance(metadata, dict)
            or not isinstance(metadata.get("authorization_endpoint"), str)
            or not isinstance(metadata.get("token_endpoint"), str)
        ):
            err = make_discovery_error(issuer, "发现文档缺少 authorization_endpoint 或 token_endpoint")
            self._last_error = err.to_dict()
            raise err

        with self._cache_lock:
            self._discovery_cache = (issuer, now, metadata)
        return metadata

    def _fetch_jwks(self, cfg: GenesisAuthConfig, jwks_uri: str, *, force: bool) -> dict[str, Any]:
        now = time.time()
        with self._cache_lock:
            if (
                not force
                and self._jwks_cache is not None
                and self._jwks_cache[0] == jwks_uri
                and (now - self._jwks_cache[1]) < _JWKS_TTL_SECONDS
            ):
                return self._jwks_cache[2]

        try:
            with self._http_factory(cfg.http_timeout_seconds) as client:
                response = client.get(_rewrite_for_server(jwks_uri), headers={"Accept": "application/json"})
        except httpx.TimeoutException as exc:
            raise make_auth_timeout_error(cfg.auth_issuer, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise make_auth_unreachable_error(cfg.auth_issuer, str(exc)) from exc

        if response.status_code != 200:
            raise make_id_token_error(f"拉取 JWKS 公钥失败 (HTTP {response.status_code})")
        try:
            jwks = response.json()
        except ValueError as exc:
            raise make_id_token_error("JWKS 公钥响应不是有效 JSON") from exc
        if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
            raise make_id_token_error("JWKS 公钥格式无效")

        with self._cache_lock:
            self._jwks_cache = (jwks_uri, now, jwks)
        return jwks

    def _exchange_code(
        self,
        cfg: GenesisAuthConfig,
        metadata: dict[str, Any],
        flow: _LoginFlow,
        code: str,
    ) -> dict[str, Any]:
        token_endpoint = metadata.get("token_endpoint")
        if not isinstance(token_endpoint, str) or not token_endpoint:
            raise make_discovery_error(cfg.auth_issuer, "缺少 token_endpoint")

        try:
            with self._http_factory(cfg.http_timeout_seconds) as client:
                response = client.post(
                    _rewrite_for_server(token_endpoint),
                    data={
                        "grant_type": "authorization_code",
                        "client_id": flow.client_id,
                        "code": code,
                        "redirect_uri": flow.redirect_uri,
                        "code_verifier": flow.code_verifier,
                    },
                    headers={"Accept": "application/json"},
                )
        except httpx.TimeoutException as exc:
            raise make_auth_timeout_error(cfg.auth_issuer, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise make_auth_unreachable_error(cfg.auth_issuer, str(exc)) from exc

        if response.status_code >= 500:
            _, desc = _safe_error_text(response)
            raise make_auth_server_error(response.status_code, desc)

        if response.status_code != 200:
            oauth_err, desc = _safe_error_text(response)
            if oauth_err in {"invalid_client", "unauthorized_client", "invalid_redirect_uri"}:
                raise make_invalid_client_or_redirect_error(
                    client_id=flow.client_id,
                    redirect_uri=flow.redirect_uri,
                    oauth_error=oauth_err,
                    detail=desc,
                )
            raise make_token_exchange_error(f"{oauth_err}: {desc}".strip(": "))

        try:
            tokens = response.json()
        except ValueError as exc:
            raise make_token_exchange_error("令牌端点返回非 JSON 响应") from exc

        if not isinstance(tokens, dict) or not isinstance(tokens.get("access_token"), str) or not tokens["access_token"]:
            raise make_token_exchange_error("令牌响应缺少 access_token")
        return tokens

    def _verify_id_token(
        self,
        cfg: GenesisAuthConfig,
        metadata: dict[str, Any],
        id_token: Any,
        expected_nonce: str,
    ) -> dict[str, Any]:
        if not isinstance(id_token, str) or not id_token:
            raise make_id_token_error("认证中心未返回 id_token")

        header, claims, signing_input, signature = _decode_jwt_parts(id_token)
        jwks_uri = metadata.get("jwks_uri")
        if isinstance(jwks_uri, str) and jwks_uri:
            jwks = self._fetch_jwks(cfg, jwks_uri, force=False)
            verified = _verify_jws_signature(header, signing_input, signature, jwks)
            if not verified:
                # Key rotation fallback: refresh JWKS once and retry verification.
                jwks = self._fetch_jwks(cfg, jwks_uri, force=True)
                verified = _verify_jws_signature(header, signing_input, signature, jwks)
            if not verified:
                raise make_id_token_error("ID Token 签名校验未通过")

        expected_iss = str(metadata.get("issuer") or cfg.auth_issuer).rstrip("/")
        actual_iss = str(claims.get("iss") or "").rstrip("/")
        if actual_iss != expected_iss:
            raise make_id_token_error(f"ID Token 签发方不匹配（期望 {expected_iss}）")

        aud = claims.get("aud")
        aud_list = [aud] if isinstance(aud, str) else (aud if isinstance(aud, list) else [])
        if cfg.client_id not in aud_list:
            raise make_id_token_error("ID Token 受众 (aud) 不包含当前客户端")

        if claims.get("nonce") != expected_nonce:
            raise make_id_token_error("ID Token 防重放标识 (nonce) 不匹配")

        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or time.time() > (float(exp) + _CLOCK_SKEW_SECONDS):
            raise make_id_token_error("ID Token 已过期")

        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise make_id_token_error("ID Token 缺少主体标识 (sub)")

        return claims

    def _build_user_profile(
        self,
        cfg: GenesisAuthConfig,
        metadata: dict[str, Any],
        id_claims: dict[str, Any],
        access_token: str,
    ) -> GenesisUserProfile:
        merged: dict[str, Any] = dict(id_claims)
        userinfo_ep = metadata.get("userinfo_endpoint")
        if isinstance(userinfo_ep, str) and userinfo_ep:
            try:
                with self._http_factory(min(cfg.http_timeout_seconds, 5.0)) as client:
                    resp = client.get(
                        _rewrite_for_server(userinfo_ep),
                        headers={
                            "Authorization": f"Bearer {access_token}",
                            "Accept": "application/json",
                        },
                    )
                if resp.status_code == 200:
                    extra = resp.json()
                    if isinstance(extra, dict):
                        merged.update(extra)
            except Exception as exc:
                logger.debug("Optional userinfo fetch skipped: %s", exc)

        sub = str(merged.get("sub") or "")
        username = str(merged.get("preferred_username") or merged.get("username") or "")
        display_name = str(
            merged.get("name")
            or merged.get("nickname")
            or username
            or merged.get("email")
            or (f"用户 {sub[:8]}" if sub else "启元用户")
        )
        email = str(merged.get("email") or "")
        avatar_url = str(merged.get("picture") or merged.get("avatar_url") or "")
        tenant_id = str(merged.get("tenant_id") or merged.get("org_id") or "")
        tenant_name = str(merged.get("tenant_name") or merged.get("org_name") or "")
        roles_raw = merged.get("roles")
        roles = [str(role) for role in roles_raw] if isinstance(roles_raw, list) else []

        base_profile = GenesisUserProfile(
            sub=sub,
            display_name=display_name,
            username=username,
            email=email,
            avatar_url=avatar_url,
            tenant_id=tenant_id,
            tenant_name=tenant_name,
            roles=roles,
        )
        return self._hydrate_profile_from_platform(cfg, access_token, base_profile)

    def _hydrate_profile_from_platform(
        self,
        cfg: GenesisAuthConfig,
        access_token: str,
        fallback: GenesisUserProfile,
    ) -> GenesisUserProfile:
        """Fetch business profile (nickname, username, email, tenant) from Genesis Platform.

        Genesis Auth intentionally issues minimal OIDC claims (sub only); business
        identity lives in Genesis Platform's GET /api/v1/profile/me endpoint.
        """
        if not cfg.platform_base_url or not access_token:
            return fallback
        data: dict[str, Any] | None = None
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        base = cfg.platform_base_url.rstrip("/")
        # Prefer WorkPal Model Gateway /me (matches genesis-model-gateway audience),
        # falling back to /api/v1/profile/me for platform-api audience tokens.
        for endpoint in (f"{base}/api/model-gateway/v1/me", f"{base}/api/v1/profile/me"):
            try:
                with self._http_factory(min(cfg.http_timeout_seconds, 5.0)) as client:
                    resp = client.get(_rewrite_for_server(endpoint), headers=headers)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                candidate = (
                    payload.get("data")
                    if isinstance(payload, dict) and isinstance(payload.get("data"), dict)
                    else payload
                )
                if isinstance(candidate, dict):
                    data = candidate
                    break
            except Exception as exc:
                logger.debug("Optional platform profile hydration skipped for %s: %s", endpoint, exc)
        if data is None:
            return fallback

        nickname = str(data.get("nickname") or "").strip()
        username = str(data.get("username") or fallback.username or "").strip()
        email = str(data.get("email") or fallback.email or "").strip()
        display_name = nickname or username or email or fallback.display_name
        raw_avatar = str(data.get("avatar_url") or fallback.avatar_url or "").strip()
        if raw_avatar.startswith("/"):
            avatar_url = f"{cfg.platform_base_url.rstrip('/')}{raw_avatar}"
        else:
            avatar_url = raw_avatar
        tenant_id = str(data.get("tenant_id") or fallback.tenant_id or "").strip()
        tenant_name = str(
            data.get("tenant_name")
            or data.get("organization_name")
            or fallback.tenant_name
            or ""
        ).strip()
        roles_raw = data.get("roles")
        roles = [str(r) for r in roles_raw] if isinstance(roles_raw, list) else fallback.roles

        return GenesisUserProfile(
            sub=str(data.get("id") or fallback.sub),
            display_name=display_name,
            username=username,
            email=email,
            avatar_url=avatar_url,
            tenant_id=tenant_id,
            tenant_name=tenant_name,
            roles=roles,
        )

    def _probe_platform_for_login(
        self,
        cfg: GenesisAuthConfig,
        access_token: str,
        *,
        include_models: bool = True,
    ) -> tuple[bool, str, bool, bool, str]:
        try:
            return self._probe_platform_after_login(
                cfg,
                access_token,
                include_models=include_models,
            )
        except TypeError:
            # Compatibility with existing monkeypatched/legacy probe implementations.
            return self._probe_platform_after_login(cfg, access_token)

    def _probe_platform_after_login(
        self,
        cfg: GenesisAuthConfig,
        access_token: str,
        *,
        include_models: bool = True,
    ) -> tuple[bool, str, bool, bool, str]:
        """Probe Genesis Platform connectivity and WorkPal model gateway readiness."""
        if not cfg.platform_base_url:
            return False, "未配置启元平台地址", False, False, ""
        timeout = min(cfg.http_timeout_seconds, 4.0)
        platform_ok = False
        platform_msg = ""
        gateway_ready = False
        auth_degraded = False
        auth_msg = ""

        try:
            with self._http_factory(timeout) as client:
                health_resp = client.get(
                    _rewrite_for_server(f"{cfg.platform_base_url}/api/v1/health"),
                    headers={"Accept": "application/json"},
                )
                if health_resp.status_code < 400:
                    platform_ok = True
                    platform_msg = "启元平台连接正常"
                else:
                    platform_msg = f"启元平台健康检查返回 HTTP {health_resp.status_code}"

                if platform_ok and include_models:
                    gw_resp = client.get(
                        _rewrite_for_server(f"{cfg.platform_base_url}/api/model-gateway/v1/models"),
                        headers={
                            "Authorization": f"Bearer {access_token}",
                            "Accept": "application/json",
                        },
                    )
                    if gw_resp.status_code == 200:
                        gateway_ready = True
                    elif gw_resp.status_code == 403:
                        if _is_governance_wakeup_403(gw_resp):
                            platform_msg = "启元平台连接正常"
                        else:
                            platform_msg = "启元平台已连接（企业模型网关权限待开通）"
                    elif gw_resp.status_code == 401:
                        auth_degraded = True
                        auth_msg = "启元平台已连通，但当前令牌鉴权未通过（HTTP 401），请重新登录"
                        platform_msg = auth_msg
        except httpx.TimeoutException:
            platform_msg = "已登录启元账号，但连接启元平台超时"
        except httpx.HTTPError:
            platform_msg = "已登录启元账号，但暂无法连接到启元平台"
        except Exception:
            platform_msg = "已登录启元账号，平台状态待同步"

        return platform_ok, platform_msg, gateway_ready, auth_degraded, auth_msg

    @staticmethod
    def _parse_expires_in(value: Any) -> float:
        try:
            parsed = float(value)
            return parsed if parsed > 0 else 0.0
        except (TypeError, ValueError):
            return 0.0


_SERVICE_LOCK = threading.Lock()
_DEFAULT_SERVICE: GenesisAuthService | None = None


def get_genesis_auth_service() -> GenesisAuthService:
    """Return process-wide singleton GenesisAuthService."""
    global _DEFAULT_SERVICE
    with _SERVICE_LOCK:
        if _DEFAULT_SERVICE is None:
            _DEFAULT_SERVICE = GenesisAuthService()
        return _DEFAULT_SERVICE
