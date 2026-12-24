"""Platform Worker Assist desktop channel HTTP client (C1-C7, /api/worker-assist/v1/*).

Handles OIDC Bearer token attachment, single 401 forced-refresh retry, insufficient_scope
detection, RFC 9457 problem+json error mapping, digest verification on upload/download,
and chunked (<=100) object-ID-keyed C4 batch verification.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any, Callable
import uuid

import httpx

from jiuwenswarm.genesis_auth.config import (
    ASSIST_SCOPE,
    GenesisAuthConfig,
    has_assist_scope,
    load_genesis_auth_config,
    prefer_ipv4_loopback,
)
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService, get_genesis_auth_service
from jiuwenswarm.genesis_workbench.assistants.package_codec import (
    compute_bundle_sha256,
    compute_content_digest,
    read_package_zip,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

logger = logging.getLogger(__name__)

WORKER_ASSIST_PREFIX = "/api/worker-assist/v1"
WORKER_ASSIST_AUDIENCE = "genesis-worker-assist"
WORKER_ASSIST_VERIFY_BATCH_LIMIT = 100
DEFAULT_ASSIST_TIMEOUT_SECONDS = 8.0
_CONNECT_TIMEOUT_SECONDS = 3.0
UPLOAD_ASSIST_TIMEOUT_SECONDS = 60.0

HttpClientFactory = Callable[[float], httpx.Client]

PLATFORM_ERROR_DETAIL_KEYS: dict[str, str] = {
    "PAYLOAD_TOO_LARGE": "workbenchAssistants.errors.payloadTooLarge",
    "PACKAGE_SCHEMA_UNSUPPORTED": "workbenchAssistants.errors.packageSchemaUnsupported",
    "PACKAGE_INVALID": "workbenchAssistants.errors.packageInvalid",
    "PACKAGE_DIGEST_MISMATCH": "workbenchAssistants.errors.packageDigestMismatch",
    "PACKAGE_RISK_MISMATCH": "workbenchAssistants.errors.packageRiskMismatch",
    "PACKAGE_SENSITIVE_CONTENT": "workbenchAssistants.errors.packageSensitiveContent",
    "PACKAGE_REFERENCE_BROKEN": "workbenchAssistants.errors.packageReferenceBroken",
    "PACKAGE_NOT_FOUND": "workbenchAssistants.errors.packageNotFound",
    "QUOTA_EXCEEDED": "workbenchAssistants.errors.quotaExceeded",
    "PERMISSION_DENIED": "workbenchAssistants.errors.permissionDenied",
    "ASSIST_SCOPE_MISSING": "workbenchAssistants.errors.assistScopeMissing",
    "TENANT_DISABLED": "workbenchAssistants.errors.tenantDisabled",
    "UNAUTHORIZED": "workbenchAssistants.errors.unauthorized",
    "SHARE_CEILING_EXCEEDED": "workbenchAssistants.errors.shareCeilingExceeded",
    "SHARE_EGRESS_FORBIDDEN": "workbenchAssistants.errors.shareEgressForbidden",
    "SHARE_PII_FOUND": "workbenchAssistants.errors.sharePiiFound",
    "SHARE_TERM_EXCEEDED": "workbenchAssistants.errors.shareTermExceeded",
    "SHARE_RECIPIENTS_EXCEEDED": "workbenchAssistants.errors.shareRecipientsExceeded",
    "SHARE_RECIPIENT_INVALID": "workbenchAssistants.errors.shareRecipientInvalid",
    "SHARE_DUPLICATE": "workbenchAssistants.errors.shareDuplicate",
    "SHARE_NOT_FOUND": "workbenchAssistants.errors.shareNotFound",
    "SHARE_ENDED": "workbenchAssistants.errors.shareEnded",
    "IDEMPOTENCY_CONFLICT": "workbenchAssistants.errors.idempotencyConflict",
    "INVALID_REQUEST": "workbenchAssistants.errors.invalidRequest",
    "SUBMISSION_PENDING": "workbenchAssistants.errors.submissionPending",
    "SUBMISSION_REVISION_CLOSED": "workbenchAssistants.errors.submissionRevisionClosed",
    "SUBMISSION_PREVIOUS_INVALID": "workbenchAssistants.errors.submissionPreviousInvalid",
    "SUBMISSION_NOT_FOUND": "workbenchAssistants.errors.submissionNotFound",
    "APP_NOT_FOUND": "workbenchAssistants.errors.appNotFound",
    "SUBMISSION_CLOSED": "workbenchAssistants.errors.submissionClosed",
    "RATE_LIMITED": "workbenchAssistants.errors.rateLimited",
    "SERVICE_UNAVAILABLE": "workbenchAssistants.errors.serviceUnavailable",
}


class WorkerAssistApiError(WorkbenchError):
    """Typed error raised when Platform /api/worker-assist/v1 returns an error or network failure."""

    def __init__(
        self,
        *,
        http_status: int,
        code: str,
        message: str,
        request_id: str | None = None,
        retryable: bool = False,
        extra_detail: dict[str, Any] | None = None,
    ) -> None:
        detail: dict[str, Any] = {
            "detail_key": PLATFORM_ERROR_DETAIL_KEYS.get(code, "workbenchAssistants.errors.platformRequestFailed"),
            "reason_code": code,
            "retryable": retryable,
        }
        if request_id:
            detail["request_id"] = request_id
        if extra_detail:
            detail.update(extra_detail)
        super().__init__(http_status, code, message, detail=detail)
        self.request_id = request_id
        self.retryable = retryable


@dataclass(frozen=True)
class ConditionalResponse:
    """Result of an ETag-aware GET request (C1/C2/C7)."""

    not_modified: bool
    etag: str | None
    payload: dict[str, Any] | None


@dataclass(frozen=True)
class DownloadedBundle:
    """Verified ZIP bytes downloaded from C5 with matching headers and hashes."""

    zip_bytes: bytes
    bundle_sha256: str
    content_digest: str


def _default_http_client(timeout: float) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(timeout, connect=min(timeout, _CONNECT_TIMEOUT_SECONDS)),
        follow_redirects=False,
    )


def _extract_problem(response: httpx.Response) -> tuple[str, str, str | None]:
    request_id = response.headers.get("X-Request-Id") or None
    www_auth = response.headers.get("WWW-Authenticate") or ""
    if "insufficient_scope" in www_auth.lower():
        return (
            "ASSIST_SCOPE_MISSING",
            f"当前企业登录令牌缺少 {ASSIST_SCOPE} 授权，请重新登录并授权。",
            request_id,
        )
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        code = str(
            body.get("reason_code")
            or body.get("code")
            or body.get("error")
            or ("UNAUTHORIZED" if response.status_code == 401 else "SERVICE_UNAVAILABLE")
        ).strip()
        detail = str(
            body.get("detail")
            or body.get("title")
            or body.get("message")
            or f"Platform request failed (HTTP {response.status_code})"
        ).strip()
        req_id = str(body.get("request_id") or request_id or "").strip() or None
        return code, detail, req_id
    fallback_code = {
        400: "INVALID_REQUEST",
        401: "UNAUTHORIZED",
        403: "PERMISSION_DENIED",
        404: "PACKAGE_NOT_FOUND",
        409: "IDEMPOTENCY_CONFLICT",
        413: "PAYLOAD_TOO_LARGE",
        429: "RATE_LIMITED",
        503: "SERVICE_UNAVAILABLE",
    }.get(response.status_code, "SERVICE_UNAVAILABLE")
    return fallback_code, f"平台服务返回异常状态（HTTP {response.status_code}）", request_id


def _verify_item_key(item: dict[str, Any]) -> tuple[str, str, int]:
    kind = str(item.get("type") or "")
    obj_id = str(item.get("id") or "").lower()
    if kind == "release":
        return (kind, obj_id, int(item.get("release_no") or 0))
    return (kind, obj_id, int(item.get("revision_no") or 0))


class WorkerAssistPlatformClient:
    """Client for Platform /api/worker-assist/v1/* (C1-C7)."""

    def __init__(
        self,
        *,
        auth_service: GenesisAuthService | None = None,
        config_loader: Callable[[], GenesisAuthConfig] = load_genesis_auth_config,
        http_client_factory: HttpClientFactory | None = None,
        timeout_seconds: float = DEFAULT_ASSIST_TIMEOUT_SECONDS,
    ) -> None:
        self._auth_service = auth_service
        self._config_loader = config_loader
        self._http_client_factory = http_client_factory or _default_http_client
        self._timeout_seconds = timeout_seconds

    def _auth(self) -> GenesisAuthService:
        return self._auth_service if self._auth_service is not None else get_genesis_auth_service()

    def get_auth_readiness(self) -> dict[str, Any]:
        """Inspect current enterprise login state and platform.assist.use scope readiness."""
        cfg = self._config_loader()
        base_url = (cfg.platform_base_url or "").strip().rstrip("/")
        if not base_url:
            return {
                "authenticated": False,
                "platform_configured": False,
                "has_assist_scope": False,
                "reason_code": "PLATFORM_UNCONFIGURED",
                "owner_identity": None,
            }
        try:
            session = self._auth().get_valid_session()
        except GenesisAuthError as exc:
            return {
                "authenticated": False,
                "platform_configured": True,
                "has_assist_scope": False,
                "reason_code": exc.code or "ENTERPRISE_LOGIN_REQUIRED",
                "owner_identity": None,
            }
        scope_ok = has_assist_scope(getattr(session, "scope", ""))
        return {
            "authenticated": True,
            "platform_configured": True,
            "has_assist_scope": scope_ok,
            "reason_code": None if scope_ok else "ASSIST_SCOPE_MISSING",
            "owner_identity": {
                "issuer": getattr(session, "issuer", ""),
                "subject": getattr(session, "subject", ""),
                "tenant_id": getattr(session, "tenant_id", ""),
            },
        }

    def _endpoint(self, path: str) -> str:
        cfg = self._config_loader()
        base_url = (cfg.platform_base_url or "").strip().rstrip("/")
        if not base_url:
            raise WorkerAssistApiError(
                http_status=503,
                code="SERVICE_UNAVAILABLE",
                message="尚未配置启元平台服务地址",
                retryable=False,
            )
        return prefer_ipv4_loopback(f"{base_url}{WORKER_ASSIST_PREFIX}{path}")

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout_seconds: float | None = None,
        accept: str = "application/json",
    ) -> httpx.Response:
        auth = self._auth()
        try:
            session = auth.get_valid_session()
        except GenesisAuthError as exc:
            raise WorkerAssistApiError(
                http_status=401,
                code="UNAUTHORIZED",
                message=exc.message or "尚未登录企业账号",
                retryable=False,
            ) from exc

        if not has_assist_scope(getattr(session, "scope", "")):
            raise WorkerAssistApiError(
                http_status=403,
                code="ASSIST_SCOPE_MISSING",
                message=f"当前企业登录缺少 {ASSIST_SCOPE} 权限范围，请重新登录后再使用分发功能。",
                retryable=False,
            )

        url = self._endpoint(path)
        req_headers = {
            "Accept": accept,
            **(headers or {}),
            "Authorization": f"Bearer {session.access_token}",
        }
        timeout = timeout_seconds if timeout_seconds is not None else self._timeout_seconds

        try:
            with self._http_client_factory(timeout) as client:
                response = client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    content=content,
                    headers=req_headers,
                )
                if response.status_code == 401:
                    stale = session.access_token
                    try:
                        refreshed = auth.refresh_session(
                            force=True,
                            stale_access_token=stale,
                            probe_platform=False,
                            expected_identity=session.auth_identity,
                        )
                    except GenesisAuthError:
                        refreshed = None
                    if refreshed is not None and refreshed.access_token and refreshed.access_token != stale:
                        session = refreshed
                        req_headers["Authorization"] = f"Bearer {refreshed.access_token}"
                        response = client.request(
                            method,
                            url,
                            params=params,
                            json=json_body,
                            content=content,
                            headers=req_headers,
                        )
        except httpx.TimeoutException as exc:
            raise WorkerAssistApiError(
                http_status=503,
                code="SERVICE_UNAVAILABLE",
                message="连接启元平台超时，请稍后重试",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise WorkerAssistApiError(
                http_status=503,
                code="SERVICE_UNAVAILABLE",
                message=f"无法连接启元平台：{type(exc).__name__}",
                retryable=True,
            ) from exc

        if response.status_code == 401:
            auth.report_platform_auth_issue(
                expected_identity=session.auth_identity,
                message="应用助理平台通道鉴权未通过（HTTP 401），请重新登录",
                source="worker_assist",
            )
        elif response.status_code < 400:
            auth.clear_platform_auth_issue(
                expected_identity=session.auth_identity,
                source="worker_assist",
            )

        if response.status_code >= 400:
            code, detail, req_id = _extract_problem(response)
            retryable = response.status_code in {429, 502, 503, 504}
            raise WorkerAssistApiError(
                http_status=response.status_code,
                code=code,
                message=detail,
                request_id=req_id,
                retryable=retryable,
            )
        return response

    # ── C7: Member Capabilities & Limits ─────────────────────────────────────

    def get_capabilities(self, *, if_none_match: str | None = None) -> ConditionalResponse:
        """Fetch C7 /me/capabilities with optional ETag conditional check."""
        headers = {"If-None-Match": if_none_match} if if_none_match else None
        resp = self._send(
            "GET",
            "/me/capabilities",
            headers=headers,
            timeout_seconds=min(self._timeout_seconds, 5.0),
        )
        etag = resp.headers.get("ETag") or if_none_match
        if resp.status_code == 304:
            return ConditionalResponse(not_modified=True, etag=etag, payload=None)
        payload = resp.json()
        if not isinstance(payload, dict):
            raise WorkerAssistApiError(
                http_status=503,
                code="SERVICE_UNAVAILABLE",
                message="C7 能力响应格式无效",
                retryable=False,
            )
        return ConditionalResponse(not_modified=False, etag=etag, payload=payload)

    # ── C5: Packages ─────────────────────────────────────────────────────────

    def upload_package_revision(
        self,
        *,
        package_key: str,
        zip_bytes: bytes,
        declared_bundle_sha256: str,
        declared_content_digest: str,
    ) -> dict[str, Any]:
        """Upload deterministic ZIP to C5 and verify returned digests match local hashes."""
        resp = self._send(
            "POST",
            f"/packages/{package_key}/revisions",
            content=zip_bytes,
            headers={
                "Content-Type": "application/zip",
                "X-Content-SHA256": declared_bundle_sha256,
                "X-Genesis-Content-Digest": declared_content_digest,
            },
            timeout_seconds=UPLOAD_ASSIST_TIMEOUT_SECONDS,
        )
        summary = resp.json()
        if not isinstance(summary, dict):
            raise WorkerAssistApiError(
                http_status=503,
                code="SERVICE_UNAVAILABLE",
                message="C5 上传响应格式无效",
                retryable=False,
            )
        remote_bundle = str(summary.get("bundle_sha256") or "").lower()
        remote_content = str(summary.get("content_digest") or "").lower()
        if remote_bundle != declared_bundle_sha256.lower() or remote_content != declared_content_digest.lower():
            raise WorkerAssistApiError(
                http_status=422,
                code="PACKAGE_DIGEST_MISMATCH",
                message="平台返回的包摘要与本机计算摘要不一致，已中止同步确认",
                retryable=False,
                extra_detail={
                    "local_bundle_sha256": declared_bundle_sha256,
                    "remote_bundle_sha256": remote_bundle,
                    "local_content_digest": declared_content_digest,
                    "remote_content_digest": remote_content,
                },
            )
        summary["created"] = resp.status_code == 201
        return summary

    def list_packages(self, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        resp = self._send("GET", "/packages", params={"limit": limit, "offset": offset})
        return resp.json()

    def get_package(self, package_id: str) -> dict[str, Any]:
        resp = self._send("GET", f"/packages/{package_id}")
        return resp.json()

    def get_revision_manifest(self, package_id: str, revision_no: int) -> dict[str, Any]:
        resp = self._send("GET", f"/packages/{package_id}/revisions/{revision_no}/manifest")
        return resp.json()

    def download_revision_bundle(
        self,
        package_id: str,
        revision_no: int,
        *,
        expected_bundle_sha256: str | None = None,
        expected_content_digest: str | None = None,
    ) -> DownloadedBundle:
        """Download ZIP bytes from C5 and verify headers + expected hashes + local recomputation."""
        resp = self._send(
            "GET",
            f"/packages/{package_id}/revisions/{revision_no}/bundle",
            accept="application/zip",
            timeout_seconds=UPLOAD_ASSIST_TIMEOUT_SECONDS,
        )
        raw = resp.content
        actual_bundle = compute_bundle_sha256(raw)
        header_bundle = (resp.headers.get("X-Content-SHA256") or "").strip().lower()
        if header_bundle and header_bundle != actual_bundle:
            raise WorkerAssistApiError(
                http_status=422,
                code="PACKAGE_DIGEST_MISMATCH",
                message="下载的助理包与响应头 X-Content-SHA256 不一致",
            )
        if expected_bundle_sha256 and expected_bundle_sha256.lower() != actual_bundle:
            raise WorkerAssistApiError(
                http_status=422,
                code="PACKAGE_DIGEST_MISMATCH",
                message="下载的助理包与期望 bundle_sha256 不一致",
            )
        extracted = read_package_zip(raw)
        actual_content = compute_content_digest(extracted.files)
        header_content = (resp.headers.get("X-Genesis-Content-Digest") or "").strip().lower()
        if header_content and header_content != actual_content:
            raise WorkerAssistApiError(
                http_status=422,
                code="PACKAGE_DIGEST_MISMATCH",
                message="下载的助理包与响应头 X-Genesis-Content-Digest 不一致",
            )
        if expected_content_digest and expected_content_digest.lower() != actual_content:
            raise WorkerAssistApiError(
                http_status=422,
                code="PACKAGE_DIGEST_MISMATCH",
                message="下载的助理包与期望 content_digest 不一致",
            )
        return DownloadedBundle(
            zip_bytes=raw,
            bundle_sha256=actual_bundle,
            content_digest=actual_content,
        )

    # ── C6: Peer Shares ──────────────────────────────────────────────────────

    def search_recipient_candidates(self, query: str) -> dict[str, Any]:
        cleaned = (query or "").strip()
        if len(cleaned) < 2:
            return {"data": []}
        resp = self._send("GET", "/shares/recipient-candidates", params={"q": cleaned[:64]})
        return resp.json()

    def create_share(
        self,
        *,
        package_id: str,
        revision_no: int,
        recipient_user_ids: list[str],
        term_days: int | None = None,
        note: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        idem_key = (idempotency_key or f"share-{uuid.uuid4().hex}").strip()[:128]
        payload: dict[str, Any] = {
            "package_id": package_id,
            "revision_no": int(revision_no),
            "recipient_user_ids": list(recipient_user_ids),
            "note": (note or "").strip()[:200],
        }
        if term_days is not None:
            payload["term_days"] = int(term_days)
        resp = self._send(
            "POST",
            "/shares",
            json_body=payload,
            headers={"Idempotency-Key": idem_key},
        )
        item = resp.json()
        if isinstance(item, dict):
            item["created"] = resp.status_code == 201
            item["idempotency_key"] = idem_key
        return item

    def list_sent_shares(self, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        resp = self._send("GET", "/shares/sent", params={"limit": limit, "offset": offset})
        return resp.json()

    def revoke_share(self, share_id: str, *, reason: str | None = None) -> dict[str, Any]:
        params = {"reason": reason[:200]} if reason else None
        resp = self._send("DELETE", f"/shares/{share_id}", params=params)
        return resp.json()

    def list_received_shares(
        self,
        *,
        status: str = "open",
        include_inactive: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        resp = self._send(
            "GET",
            "/shares/received",
            params={
                "status": status,
                "include_inactive": str(bool(include_inactive)).lower(),
                "limit": limit,
                "offset": offset,
            },
        )
        return resp.json()

    def accept_share(self, share_id: str) -> dict[str, Any]:
        resp = self._send("POST", f"/shares/{share_id}/accept")
        return resp.json()

    def decline_share(self, share_id: str) -> dict[str, Any]:
        resp = self._send("POST", f"/shares/{share_id}/decline")
        return resp.json()

    # ── C6: Enterprise Review Submissions ────────────────────────────────────

    def create_submission(
        self,
        *,
        package_id: str,
        revision_no: int,
        summary: str,
        title: str | None = None,
        submit_reason: str = "",
        suggested_audience_note: str = "",
        test_evidence: dict[str, Any] | None = None,
        previous_submission_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        idem_key = (idempotency_key or f"sub-{uuid.uuid4().hex}").strip()[:128]
        payload: dict[str, Any] = {
            "package_id": package_id,
            "revision_no": int(revision_no),
            "summary": (summary or "").strip()[:500],
            "submit_reason": (submit_reason or "").strip()[:500],
            "suggested_audience_note": (suggested_audience_note or "").strip()[:200],
        }
        if title:
            payload["title"] = title.strip()[:120]
        if test_evidence is not None:
            payload["test_evidence"] = test_evidence
        if previous_submission_id:
            payload["previous_submission_id"] = previous_submission_id
        resp = self._send(
            "POST",
            "/submissions",
            json_body=payload,
            headers={"Idempotency-Key": idem_key},
        )
        item = resp.json()
        if isinstance(item, dict):
            item["created"] = resp.status_code == 201
            item["idempotency_key"] = idem_key
        return item

    def list_submissions(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if status:
            params["status"] = status
        resp = self._send("GET", "/submissions", params=params)
        return resp.json()

    def get_submission(self, submission_id: str) -> dict[str, Any]:
        resp = self._send("GET", f"/submissions/{submission_id}")
        return resp.json()

    def withdraw_submission(self, submission_id: str) -> dict[str, Any]:
        resp = self._send("DELETE", f"/submissions/{submission_id}")
        return resp.json()

    # ── C1 / C2: Enterprise App Catalog & Resolution ─────────────────────────

    def get_catalog(self, *, if_none_match: str | None = None) -> ConditionalResponse:
        headers = {"If-None-Match": if_none_match} if if_none_match else None
        resp = self._send("GET", "/catalog", headers=headers)
        etag = resp.headers.get("ETag") or if_none_match
        if resp.status_code == 304:
            return ConditionalResponse(not_modified=True, etag=etag, payload=None)
        return ConditionalResponse(not_modified=False, etag=etag, payload=resp.json())

    def get_app_resolution(
        self,
        app_instance_id: str,
        *,
        host: str = "workpal",
        if_none_match: str | None = None,
    ) -> ConditionalResponse:
        headers = {"If-None-Match": if_none_match} if if_none_match else None
        resp = self._send(
            "GET",
            f"/apps/{app_instance_id}/resolution",
            params={"host": host},
            headers=headers,
        )
        etag = resp.headers.get("ETag") or if_none_match
        if resp.status_code == 304:
            return ConditionalResponse(not_modified=True, etag=etag, payload=None)
        return ConditionalResponse(not_modified=False, etag=etag, payload=resp.json())

    # ── C4: Chunked Batch Verification (<=100 per call, keyed by object ID) ──

    def verify_batch(self, items: list[dict[str, Any]]) -> dict[tuple[str, str, int], dict[str, Any]]:
        """Verify installed revisions & cached releases in <=100 chunks, keyed strictly by object ID.

        Aborts and invalidates if the active enterprise identity changes mid-batch.
        Any requested item missing from Platform's response is explicitly marked ``unavailable``
        rather than silently assumed allowed.
        """
        if not items:
            return {}
        auth = self._auth()
        initial_identity = getattr(auth.get_valid_session(), "auth_identity", None)

        results_by_key: dict[tuple[str, str, int], dict[str, Any]] = {}
        for start in range(0, len(items), WORKER_ASSIST_VERIFY_BATCH_LIMIT):
            chunk = items[start : start + WORKER_ASSIST_VERIFY_BATCH_LIMIT]
            current_identity = getattr(auth.get_valid_session(), "auth_identity", None)
            if initial_identity is not None and current_identity != initial_identity:
                raise WorkerAssistApiError(
                    http_status=409,
                    code="VERIFY_IDENTITY_CHANGED",
                    message="批量核验期间企业身份发生变化，已作废本批核验结果，请重试",
                    retryable=True,
                )
            resp = self._send("POST", "/verify", json_body={"items": chunk})
            body = resp.json()
            returned = body.get("data") if isinstance(body, dict) else []
            if not isinstance(returned, list):
                returned = []

            chunk_map: dict[tuple[str, str, int], dict[str, Any]] = {}
            for row in returned:
                if not isinstance(row, dict):
                    continue
                row_key = _verify_item_key(row)
                if row_key in chunk_map:
                    # Ambiguous duplicate conclusion for same object -> fail closed.
                    chunk_map[row_key] = {
                        **row,
                        "result": "unavailable",
                        "reason_code": "VERIFY_AMBIGUOUS_RESULT",
                    }
                else:
                    chunk_map[row_key] = row

            for req_item in chunk:
                req_key = _verify_item_key(req_item)
                matched = chunk_map.get(req_key)
                if matched is None:
                    results_by_key[req_key] = {
                        "type": req_item.get("type"),
                        "id": str(req_item.get("id") or ""),
                        "revision_no": req_item.get("revision_no"),
                        "release_no": req_item.get("release_no"),
                        "result": "unavailable",
                        "reason_code": "VERIFY_ITEM_MISSING",
                    }
                else:
                    results_by_key[req_key] = matched

        return results_by_key
