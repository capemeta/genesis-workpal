"""Platform audit API client (fixed endpoints, strict DTO/byte limits, pooled connections)."""

from __future__ import annotations

import datetime as _dt
import json
import logging
import threading
from typing import Any, Callable

import httpx

logger = logging.getLogger(__name__)

AUDIT_PREFIX = "/api/workpal-audit/v1"
_MODEL_GATEWAY_PREFIX = "/api/model-gateway/v1"

MAX_LOGIN_BYTES = 32768
MAX_CONTEXT_BYTES = 16384
MAX_EVENTS_BYTES = 131072
MAX_SINGLE_EVENT_BYTES = 2048
MAX_HEALTH_BYTES = 16384
MAX_SAFE_INT = 9007199254740991

_PATH_MAX_BYTES = {
    "/logins": MAX_LOGIN_BYTES,
    "/context": MAX_CONTEXT_BYTES,
    "/events": MAX_EVENTS_BYTES,
    "/health": MAX_HEALTH_BYTES,
}


class AuditApiError(RuntimeError):
    """Normalized platform audit error with retry classification."""

    def __init__(
        self,
        *,
        status: int,
        code: str,
        retryable: bool,
        category: str,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(f"{status}:{code}")
        self.status = status
        self.code = code
        self.retryable = retryable
        self.category = category
        self.retry_after_s = retry_after_s


def utc_iso(value: _dt.datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=_dt.timezone.utc)
    return value.astimezone(_dt.timezone.utc).isoformat().replace("+00:00", "Z")


def parse_utc(value: Any) -> _dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        parsed = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(_dt.timezone.utc)


def strict_bool(value: Any) -> bool | None:
    return value if type(value) is bool else None


def strict_int(value: Any, *, minimum: int = 0, maximum: int = MAX_SAFE_INT) -> int | None:
    if type(value) is not int:
        return None
    if value < minimum or value > maximum:
        return None
    return value


def _extract_error(payload: Any) -> tuple[str, str]:
    if not isinstance(payload, dict):
        return "", ""
    error = payload.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or ""), str(error.get("message") or "")
    return str(payload.get("code") or ""), str(payload.get("message") or "")


def classify_error(status: int, code: str, headers: dict[str, str] | None = None) -> AuditApiError:
    retry_after: float | None = None
    if headers:
        raw_retry = str(headers.get("retry-after") or headers.get("Retry-After") or "").strip()
        if raw_retry:
            try:
                retry_after = max(0.0, min(300.0, float(raw_retry)))
            except ValueError:
                retry_after = None
    if status == 401:
        return AuditApiError(status=status, code=code or "UNAUTHORIZED", retryable=False, category="auth")
    if status == 403:
        if code == "AUDIT_SCOPE_MISSING":
            return AuditApiError(status=status, code=code, retryable=False, category="reauth")
        return AuditApiError(status=status, code=code or "PERMISSION_DENIED", retryable=False, category="denied")
    if status == 404:
        return AuditApiError(status=status, code=code or "NOT_FOUND", retryable=False, category="not_found")
    if status == 409:
        return AuditApiError(status=status, code=code or "CONFLICT", retryable=False, category="conflict")
    if status in (400, 413, 415, 422):
        return AuditApiError(status=status, code=code or "INVALID_REQUEST", retryable=False, category="invalid")
    if status == 429:
        return AuditApiError(status=status, code=code or "RATE_LIMITED", retryable=True, category="transient", retry_after_s=retry_after)
    if status == 503 and code == "STRONG_ADMISSION_DISABLED":
        return AuditApiError(status=status, code=code, retryable=False, category="strong_admission")
    if status == 503:
        return AuditApiError(status=status, code=code or "GOVERNANCE_UNAVAILABLE", retryable=True, category="transient", retry_after_s=retry_after)
    if status >= 500:
        return AuditApiError(status=status, code=code or "GOVERNANCE_UNAVAILABLE", retryable=True, category="transient", retry_after_s=retry_after)
    return AuditApiError(status=status, code=code or "INVALID_REQUEST", retryable=False, category="invalid")


def _validate_outgoing_payload(path: str, payload: dict[str, Any]) -> bytes:
    if type(payload.get("protocol")) is not int or payload.get("protocol") != 1:
        raise AuditApiError(status=400, code="INVALID_REQUEST", retryable=False, category="invalid")
    if path == "/events":
        events = payload.get("events")
        if not isinstance(events, list) or not (1 <= len(events) <= 50):
            raise AuditApiError(status=400, code="INVALID_REQUEST", retryable=False, category="invalid")
        for ev in events:
            if not isinstance(ev, dict):
                raise AuditApiError(status=400, code="INVALID_REQUEST", retryable=False, category="invalid")
            ev_bytes = json.dumps(ev, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(ev_bytes) > MAX_SINGLE_EVENT_BYTES:
                raise AuditApiError(status=413, code="PAYLOAD_TOO_LARGE", retryable=False, category="invalid")
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    max_bytes = _PATH_MAX_BYTES.get(path)
    if max_bytes is not None and len(body) > max_bytes:
        raise AuditApiError(status=413, code="PAYLOAD_TOO_LARGE", retryable=False, category="invalid")
    return body


def _session_matches_expected(
    session: Any,
    *,
    expected_login_ref: str = "",
    expected_generation: str = "",
    expected_identity: Any | None = None,
) -> bool:
    if session is None:
        return False
    if expected_login_ref and str(getattr(session, "governance_login_ref", "") or "") != expected_login_ref:
        return False
    if expected_generation and str(getattr(session, "login_generation", "") or "") != expected_generation:
        return False
    if expected_identity is not None:
        actual_identity = getattr(session, "auth_identity", None)
        if actual_identity is not None and actual_identity != expected_identity:
            return False
    return True


class AuditClient:
    """Synchronous client intended for governance worker threads only.

    Reuses a shared connection pool when no custom ``http_client_factory`` is
    supplied, never caches credentials on the pool, and verifies the expected
    subject on every token fetch and 401 refresh.
    """

    def __init__(
        self,
        base_url: str,
        *,
        token_provider: Callable[[], tuple[str, Any]],
        refresh_provider: Callable[[str, Any], Any] | None = None,
        http_client_factory: Callable[[float], httpx.Client] | None = None,
        timeout_s: float = 6.0,
    ) -> None:
        self._base_url = (base_url or "").rstrip("/")
        self._token_provider = token_provider
        self._refresh_provider = refresh_provider
        self._custom_factory = http_client_factory
        self._timeout_s = timeout_s
        self._pool_lock = threading.Lock()
        self._pooled_client: httpx.Client | None = None

    def _get_pooled_client(self) -> httpx.Client:
        with self._pool_lock:
            if self._pooled_client is None or self._pooled_client.is_closed:
                self._pooled_client = httpx.Client(
                    timeout=httpx.Timeout(connect=2.0, read=self._timeout_s, write=self._timeout_s, pool=2.0),
                    follow_redirects=False,
                    trust_env=False,
                    limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
                )
            return self._pooled_client

    def close(self) -> None:
        with self._pool_lock:
            client = self._pooled_client
            self._pooled_client = None
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def _send_http(
        self,
        method: str,
        url: str,
        *,
        content: bytes | None,
        headers: dict[str, str],
        timeout_s: float,
    ) -> httpx.Response:
        if self._custom_factory is not None:
            with self._custom_factory(timeout_s) as client:
                return client.request(method, url, content=content, headers=headers)
        client = self._get_pooled_client()
        return client.request(
            method,
            url,
            content=content,
            headers=headers,
            timeout=httpx.Timeout(connect=min(2.0, timeout_s), read=timeout_s, write=timeout_s, pool=2.0),
        )

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        *,
        expected_login_ref: str = "",
        expected_generation: str = "",
        expected_identity: Any | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        if not self._base_url:
            raise AuditApiError(status=0, code="PLATFORM_URL_MISSING", retryable=False, category="config")
        body = None if payload is None else _validate_outgoing_payload(path, payload)
        url = f"{self._base_url}{AUDIT_PREFIX}{path}"
        token, session = self._token_provider()
        if not token:
            raise AuditApiError(status=401, code="UNAUTHORIZED", retryable=False, category="auth")
        if (expected_login_ref or expected_generation or expected_identity is not None) and not _session_matches_expected(
            session,
            expected_login_ref=expected_login_ref,
            expected_generation=expected_generation,
            expected_identity=expected_identity,
        ):
            raise AuditApiError(status=401, code="IDENTITY_CHANGED", retryable=False, category="auth")
        bound_identity = expected_identity if expected_identity is not None else getattr(session, "auth_identity", None)
        bound_login_ref = expected_login_ref or str(getattr(session, "governance_login_ref", "") or "")
        bound_generation = expected_generation or str(getattr(session, "login_generation", "") or "")
        req_timeout = self._timeout_s if timeout_s is None else max(0.2, float(timeout_s))
        tried_refresh = False
        while True:
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            }
            if body is not None:
                headers["Content-Type"] = "application/json"
            try:
                resp = self._send_http(method, url, content=body, headers=headers, timeout_s=req_timeout)
            except httpx.TimeoutException as exc:
                raise AuditApiError(status=0, code="TIMEOUT", retryable=True, category="transient") from exc
            except httpx.HTTPError as exc:
                raise AuditApiError(status=0, code="NETWORK_ERROR", retryable=True, category="transient") from exc
            if resp.status_code == 200:
                try:
                    parsed = resp.json()
                except ValueError as exc:
                    raise AuditApiError(status=200, code="INVALID_RESPONSE", retryable=True, category="transient") from exc
                if not isinstance(parsed, dict):
                    raise AuditApiError(status=200, code="INVALID_RESPONSE", retryable=True, category="transient")
                return parsed
            code, _ = _extract_error(_safe_json(resp))
            error = classify_error(resp.status_code, code, dict(resp.headers))
            if error.status == 401 and self._refresh_provider is not None and not tried_refresh:
                tried_refresh = True
                try:
                    refreshed = self._refresh_provider(token, session)
                except Exception as exc:  # noqa: BLE001
                    raise error from exc
                if refreshed is None:
                    raise error
                new_token, new_session = self._token_provider()
                if not new_token:
                    raise error
                if not _session_matches_expected(
                    new_session,
                    expected_login_ref=bound_login_ref,
                    expected_generation=bound_generation,
                    expected_identity=bound_identity,
                ):
                    raise AuditApiError(status=401, code="IDENTITY_CHANGED", retryable=False, category="auth")
                token = new_token
                session = new_session
                continue
            raise error

    def get_session_init(
        self,
        *,
        expected_login_ref: str = "",
        expected_generation: str = "",
        expected_identity: Any | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/session-init",
            None,
            expected_login_ref=expected_login_ref,
            expected_generation=expected_generation,
            expected_identity=expected_identity,
            timeout_s=timeout_s,
        )

    def post_notice_ack(
        self,
        payload: dict[str, Any],
        *,
        expected_login_ref: str = "",
        expected_generation: str = "",
        expected_identity: Any | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/notice-ack",
            payload,
            expected_login_ref=expected_login_ref,
            expected_generation=expected_generation,
            expected_identity=expected_identity,
            timeout_s=timeout_s,
        )

    def post_login(
        self,
        payload: dict[str, Any],
        *,
        expected_login_ref: str = "",
        expected_generation: str = "",
        expected_identity: Any | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/logins",
            payload,
            expected_login_ref=expected_login_ref,
            expected_generation=expected_generation,
            expected_identity=expected_identity,
            timeout_s=timeout_s,
        )

    def post_context(
        self,
        payload: dict[str, Any],
        *,
        expected_login_ref: str = "",
        expected_generation: str = "",
        expected_identity: Any | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/context",
            payload,
            expected_login_ref=expected_login_ref,
            expected_generation=expected_generation,
            expected_identity=expected_identity,
            timeout_s=timeout_s,
        )

    def post_events(
        self,
        payload: dict[str, Any],
        *,
        expected_login_ref: str = "",
        expected_generation: str = "",
        expected_identity: Any | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/events",
            payload,
            expected_login_ref=expected_login_ref,
            expected_generation=expected_generation,
            expected_identity=expected_identity,
            timeout_s=timeout_s,
        )

    def put_health(
        self,
        payload: dict[str, Any],
        *,
        expected_login_ref: str = "",
        expected_generation: str = "",
        expected_identity: Any | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "PUT",
            "/health",
            payload,
            expected_login_ref=expected_login_ref,
            expected_generation=expected_generation,
            expected_identity=expected_identity,
            timeout_s=timeout_s,
        )

    def fetch_me(self, access_token: str) -> dict[str, Any] | None:
        """Fetch the current platform profile from the gateway /me endpoint only."""
        if not self._base_url or not access_token:
            return None
        url = f"{self._base_url}{_MODEL_GATEWAY_PREFIX}/me"
        try:
            resp = self._send_http(
                "GET",
                url,
                content=None,
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                timeout_s=min(self._timeout_s, 4.0),
            )
        except Exception:  # noqa: BLE001
            return None
        if resp.status_code != 200:
            return None
        try:
            payload = resp.json()
        except ValueError:
            return None
        candidate = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
        return candidate if isinstance(candidate, dict) else None


def _safe_json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except Exception:  # noqa: BLE001
        return None
