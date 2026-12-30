"""Local proxy service for WorkPal's in-app My Usage & Quota Requests modal."""

from __future__ import annotations

import logging
from typing import Any, Callable
from uuid import UUID

import httpx

from jiuwenswarm.genesis_auth.config import prefer_ipv4_loopback
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService, get_genesis_auth_service

logger = logging.getLogger(__name__)

HttpClientFactory = Callable[[float], httpx.Client]


def _default_http_client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=False)


class GenesisUsageProxyService:
    """Forwards authenticated WorkPal usage queries and quota requests to Platform /api/model-gateway/v1/*."""

    def __init__(
        self,
        auth_service: GenesisAuthService | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        self._auth = auth_service if auth_service is not None else get_genesis_auth_service()
        self._http_factory = http_client_factory if http_client_factory is not None else _default_http_client

    def _request_gateway(
        self,
        method: str,
        subpath: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout_cap: float = 10.0,
    ) -> tuple[int, dict[str, Any]]:
        status = self._auth.get_status()
        if not status.get("authenticated"):
            return 401, {"error": {"code": "UNAUTHENTICATED", "message": "请先登录启元 AI 账号"}}
        cfg = self._auth.get_config()
        if not cfg.platform_base_url:
            return 503, {"error": {"code": "PLATFORM_NOT_CONFIGURED", "message": "尚未配置启元平台地址"}}

        try:
            session = self._auth.get_valid_session()
        except GenesisAuthError as exc:
            return exc.http_status or 401, {"error": exc.to_dict()}

        access_token = session.access_token
        base = prefer_ipv4_loopback(cfg.platform_base_url.rstrip("/"))
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        from jiuwenswarm.genesis_governance.model_bridge import managed_stream_headers

        managed, governance_headers, governance_error = managed_stream_headers()
        if managed and governance_error:
            return 403, {
                "error": {
                    "code": "GOVERNANCE_NOT_READY",
                    "message": "受管组织策略尚未就绪，暂无法查询企业用量明细",
                }
            }
        if governance_headers:
            headers.update(governance_headers)

        url = f"{base}/api/model-gateway/v1{subpath}"
        timeout = min(cfg.http_timeout_seconds, timeout_cap)
        try:
            with self._http_factory(timeout) as client:
                resp = client.request(method, url, headers=headers, params=params, json=json_body)
                if resp.status_code == 401:
                    try:
                        refreshed = self._auth.refresh_session(
                            force=True,
                            stale_access_token=access_token,
                            probe_platform=False,
                            expected_identity=session.auth_identity,
                        )
                        if refreshed.access_token and refreshed.access_token != access_token:
                            headers["Authorization"] = f"Bearer {refreshed.access_token}"
                            resp = client.request(method, url, headers=headers, params=params, json=json_body)
                    except GenesisAuthError as exc:
                        return exc.http_status or 401, {"error": exc.to_dict()}
                try:
                    data = resp.json()
                except Exception:  # noqa: BLE001
                    data = None
                if isinstance(data, dict):
                    return resp.status_code, data
                return resp.status_code, {
                    "error": {
                        "code": "GATEWAY_ERROR",
                        "message": f"平台服务返回异常响应（HTTP {resp.status_code}）",
                    }
                }
        except httpx.TimeoutException:
            return 504, {"error": {"code": "GATEWAY_TIMEOUT", "message": "查询用量超时，请稍后重试"}}
        except httpx.HTTPError:
            return 503, {"error": {"code": "GATEWAY_UNREACHABLE", "message": "暂时无法连接启元平台服务"}}
        except Exception as exc:  # noqa: BLE001
            logger.debug("GenesisUsageProxyService failed on %s %s: %s", method, subpath, exc)
            return 503, {"error": {"code": "GATEWAY_ERROR", "message": "查询用量时发生异常，请稍后重试"}}

    def query_usage(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if not isinstance(payload, dict):
            return 400, {"error": {"code": "invalid_request", "message": "无效的用量查询参数"}}
        return self._request_gateway("POST", "/usage/query", json_body=payload)

    def list_quota_requests(self, *, page: int = 1, page_size: int = 20) -> tuple[int, dict[str, Any]]:
        safe_page = max(1, min(100, int(page)))
        safe_size = max(1, min(50, int(page_size)))
        return self._request_gateway(
            "GET",
            "/quota/requests",
            params={"page": safe_page, "page_size": safe_size},
        )

    def submit_quota_request(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if not isinstance(payload, dict):
            return 400, {"error": {"code": "invalid_request", "message": "无效的临时额度申请参数"}}
        return self._request_gateway("POST", "/quota/requests", json_body=payload)

    def cancel_quota_request(self, request_id: str) -> tuple[int, dict[str, Any]]:
        try:
            normalized = str(UUID(str(request_id).strip()))
        except ValueError:
            return 400, {"error": {"code": "invalid_request", "message": "无效的申请 ID"}}
        return self._request_gateway("POST", f"/quota/requests/{normalized}/cancel")
