"""Pooled gzip HTTP client for WorkPal managed chat-archive batch uploads.

Strict contract alignment with Platform ``POST /api/workpal-chat-archive/v1/records/batch``:
- Bearer auth only; NEVER sends forbidden tenant/org override headers
  (``x-genesis-org-id``, ``x-genesis-tenant-id``, ``x-operating-tenant-id``).
- Gzip-compressed JSON payload bounded well below Platform limits
  (safe raw <= 384 KiB, gzip <= 256 KiB, batch <= 50 records).
- Silent fail on missing login / auth / network errors: caller logs only and NEVER
  surfaces archive errors to the end-user UI.
"""

from __future__ import annotations

from dataclasses import dataclass
import gzip
import json
import logging
import threading
from typing import Any, Callable
import uuid

import httpx

logger = logging.getLogger(__name__)

CHAT_ARCHIVE_BATCH_PATH = "/api/workpal-chat-archive/v1/records/batch"
SAFE_MAX_BATCH_RECORDS = 50
SAFE_MAX_RAW_JSON_BYTES = 384 * 1024  # Platform limit: 512 KiB
MAX_GZIP_PAYLOAD_BYTES = 256 * 1024  # Platform limit: 256 KiB


@dataclass(frozen=True)
class ChatArchiveBatchResult:
    ok: bool
    status: int
    code: str = ""
    accepted: int = 0
    duplicated: int = 0
    rejected_count: int = 0
    retry_after_s: float | None = None
    retryable: bool = False


def _extract_error_code(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        return ""
    if not isinstance(data, dict):
        return ""
    err = data.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or "").strip()
    detail = data.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("code") or "").strip()
    return str(data.get("code") or "").strip()


def _parse_retry_after(resp: httpx.Response) -> float | None:
    raw = str(resp.headers.get("retry-after") or resp.headers.get("Retry-After") or "").strip()
    if not raw:
        return None
    try:
        return max(1.0, min(1800.0, float(raw)))
    except ValueError:
        return None


def _session_matches_login(session: Any, expected_login_ref: str) -> bool:
    if session is None:
        return False
    token = str(getattr(session, "access_token", "") or "").strip()
    if not token:
        return False
    if expected_login_ref:
        actual = str(getattr(session, "governance_login_ref", "") or "").strip()
        if actual and actual != expected_login_ref:
            return False
    return True


class ChatArchiveClient:
    """Synchronous gzip batch uploader for background shipper thread only."""

    def __init__(
        self,
        base_url: str,
        *,
        token_provider: Callable[[], tuple[str, Any]],
        refresh_provider: Callable[[str, Any], Any] | None = None,
        http_client_factory: Callable[[float], httpx.Client] | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        self._base_url = (base_url or "").rstrip("/")
        self._token_provider = token_provider
        self._refresh_provider = refresh_provider
        self._custom_factory = http_client_factory
        self._timeout_s = max(1.0, float(timeout_s))
        self._pool_lock = threading.Lock()
        self._pooled_client: httpx.Client | None = None

    @property
    def base_url(self) -> str:
        return self._base_url

    def _get_pooled_client(self) -> httpx.Client:
        with self._pool_lock:
            if self._pooled_client is None or self._pooled_client.is_closed:
                self._pooled_client = httpx.Client(
                    timeout=httpx.Timeout(connect=3.0, read=self._timeout_s, write=self._timeout_s, pool=2.0),
                    follow_redirects=False,
                    trust_env=False,
                    limits=httpx.Limits(max_connections=2, max_keepalive_connections=1),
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

    def _post_bytes(self, url: str, body: bytes, headers: dict[str, str]) -> httpx.Response:
        if self._custom_factory is not None:
            with self._custom_factory(self._timeout_s) as client:
                return client.post(url, content=body, headers=headers)
        client = self._get_pooled_client()
        return client.post(url, content=body, headers=headers)

    def upload_batch(
        self,
        *,
        login_ref: str,
        stream_id: str,
        records: list[dict[str, Any]],
    ) -> ChatArchiveBatchResult:
        """Upload one batch with gzip compression and single same-owner 401 refresh retry.

        Never raises; returns a structured ``ChatArchiveBatchResult``.
        """
        if not self._base_url:
            return ChatArchiveBatchResult(ok=False, status=0, code="PLATFORM_URL_MISSING", retryable=False)
        if not records:
            return ChatArchiveBatchResult(ok=True, status=200, accepted=0)

        try:
            token, session = self._token_provider()
        except Exception:  # noqa: BLE001
            # Not logged in or session unavailable -> silently skip without network call.
            return ChatArchiveBatchResult(ok=False, status=0, code="UNAUTHENTICATED", retryable=False)

        if not token or not _session_matches_login(session, login_ref):
            return ChatArchiveBatchResult(ok=False, status=0, code="UNAUTHENTICATED", retryable=False)

        envelope = {
            "schema_version": 1,
            "login_ref": login_ref,
            "stream_id": stream_id,
            "records": records,
        }
        try:
            raw_json = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            compressed = gzip.compress(raw_json, compresslevel=6)
        except Exception:  # noqa: BLE001
            return ChatArchiveBatchResult(ok=False, status=422, code="SERIALIZE_FAILED", retryable=False)

        if len(compressed) > MAX_GZIP_PAYLOAD_BYTES:
            return ChatArchiveBatchResult(ok=False, status=413, code="PAYLOAD_TOO_LARGE", retryable=False)

        url = f"{self._base_url}{CHAT_ARCHIVE_BATCH_PATH}"
        tried_refresh = False

        while True:
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
                "X-Request-Id": str(uuid.uuid4()),
            }
            try:
                resp = self._post_bytes(url, compressed, headers)
            except Exception as exc:  # noqa: BLE001
                logger.debug("[ChatArchiveClient] network error uploading batch: %s", type(exc).__name__)
                return ChatArchiveBatchResult(ok=False, status=0, code="NETWORK_ERROR", retryable=True)

            status = int(resp.status_code)
            if status == 200:
                try:
                    body = resp.json()
                except Exception:  # noqa: BLE001
                    body = {}
                rejected = body.get("rejected") if isinstance(body, dict) else []
                return ChatArchiveBatchResult(
                    ok=True,
                    status=200,
                    accepted=int(body.get("accepted") or 0) if isinstance(body, dict) else 0,
                    duplicated=int(body.get("duplicated") or 0) if isinstance(body, dict) else 0,
                    rejected_count=len(rejected) if isinstance(rejected, list) else 0,
                )

            code = _extract_error_code(resp)
            retry_after = _parse_retry_after(resp)

            if status == 401 and self._refresh_provider is not None and not tried_refresh:
                tried_refresh = True
                try:
                    refreshed = self._refresh_provider(token, session)
                except Exception:  # noqa: BLE001
                    return ChatArchiveBatchResult(ok=False, status=401, code=code or "UNAUTHORIZED", retryable=False)
                new_token = str(getattr(refreshed, "access_token", "") or "").strip()
                if new_token and _session_matches_login(refreshed, login_ref):
                    token = new_token
                    session = refreshed
                    continue
                return ChatArchiveBatchResult(ok=False, status=401, code=code or "UNAUTHORIZED", retryable=False)

            retryable = status == 429 or status >= 500
            return ChatArchiveBatchResult(
                ok=False,
                status=status,
                code=code or f"HTTP_{status}",
                retry_after_s=retry_after,
                retryable=retryable,
            )
