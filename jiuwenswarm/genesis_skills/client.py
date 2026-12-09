"""HTTP client and local catalog cache for Genesis Platform /api/worker-skills/v1/*."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from jiuwenswarm.genesis_auth.config import get_genesis_auth_dir, prefer_ipv4_loopback
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService, get_genesis_auth_service
from jiuwenswarm.genesis_skills.models import GenesisSkillError, GenesisSkillManifest

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 120.0
_ERROR_CACHE_TTL_SECONDS = 10.0
_MAX_BUNDLE_BYTES = 32 * 1024 * 1024
_CACHE_LOCK = threading.RLock()

HttpClientFactory = Callable[[float], httpx.Client]


def _default_http_client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=False)


def _cache_file_path() -> Path:
    return get_genesis_auth_dir() / "genesis_skills_cache.json"


def _read_disk_cache() -> dict[str, Any] | None:
    path = _cache_file_path()
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except Exception:
        return None


def _write_disk_cache(payload: dict[str, Any]) -> None:
    path = _cache_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix="genesis_skills_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def clear_genesis_skills_cache() -> None:
    """Remove cached organization skill catalog (called on logout or endpoint change)."""
    with _CACHE_LOCK:
        path = _cache_file_path()
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass


def _parse_problem_error(response: httpx.Response) -> tuple[str, str]:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            code = str(payload.get("code") or "").strip()
            detail = str(payload.get("detail") or payload.get("message") or "").strip()
            return code, detail[:300]
    except Exception:
        pass
    return "", f"HTTP {response.status_code}"


def _map_http_error(response: httpx.Response, *, action_label: str) -> GenesisSkillError:
    code, detail = _parse_problem_error(response)
    status = response.status_code
    if status == 401:
        return GenesisSkillError(
            "GATEWAY_UNAUTHORIZED",
            detail or "企业技能令牌未生效或已过期",
            hint="请重新登录启元 AI 后重试。",
            http_status=401,
        )
    if status == 403 and code == "SKILL_SCOPE_MISSING":
        return GenesisSkillError(
            "SKILL_SCOPE_MISSING",
            detail or "当前登录会话缺少企业技能权限",
            hint="请点击「重新登录」刷新授权，以获取企业技能访问权限。",
            http_status=403,
        )
    if status == 403:
        return GenesisSkillError(
            code or "ACCESS_DENIED",
            detail or f"当前账号无权{action_label}",
            hint="请联系组织管理员确认账号、组织或技能分发策略。",
            http_status=403,
        )
    if status == 404:
        return GenesisSkillError(
            code or "SKILL_NOT_FOUND",
            detail or "目标组织技能或版本不存在",
            hint="请刷新组织技能目录后重试。",
            http_status=404,
        )
    if status == 409:
        return GenesisSkillError(
            code or "SKILL_UNAVAILABLE",
            detail or "该技能版本当前不可分发",
            hint="请刷新目录并尝试安装最新生效版本。",
            http_status=409,
        )
    return GenesisSkillError(
        code or "PLATFORM_ERROR",
        detail or f"{action_label}失败（HTTP {status}）",
        hint="请稍后重试，或检查启元平台服务状态。",
        http_status=502 if status >= 500 else status,
    )


class GenesisSkillClient:
    """Authenticated client for Platform /api/worker-skills/v1/* endpoints."""

    def __init__(
        self,
        auth_service: GenesisAuthService | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        self._auth = auth_service if auth_service is not None else get_genesis_auth_service()
        self._http_factory = http_client_factory if http_client_factory is not None else _default_http_client

    def _require_platform_and_session(self) -> tuple[str, str, Any]:
        cfg = self._auth.get_config()
        if not cfg.platform_base_url:
            raise GenesisSkillError(
                "PLATFORM_NOT_CONFIGURED",
                "尚未配置启元平台地址",
                hint="请在账号配置中填写启元平台地址后重试。",
                http_status=400,
            )
        try:
            session = self._auth.get_valid_session()
        except GenesisAuthError as exc:
            raise GenesisSkillError(
                exc.code,
                exc.message,
                hint=exc.hint,
                http_status=exc.http_status,
            ) from exc
        base = prefer_ipv4_loopback(cfg.platform_base_url.rstrip("/"))
        return base, cfg.platform_base_url.rstrip("/"), session

    def _request_with_retry(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        accept: str = "application/json",
        timeout_seconds: float = 8.0,
        action_label: str = "访问组织技能",
    ) -> tuple[httpx.Response, str, Any]:
        base, configured_base, session = self._require_platform_and_session()
        access_token = session.access_token
        url = f"{base}{path}"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": accept,
        }
        try:
            with self._http_factory(timeout_seconds) as client:
                response = client.request(method, url, params=params, json=json_body, headers=headers)
                if response.status_code == 401:
                    try:
                        refreshed = self._auth.refresh_session(
                            force=True,
                            stale_access_token=access_token,
                            probe_platform=False,
                            expected_identity=session.auth_identity,
                        )
                        if refreshed.access_token and refreshed.access_token != access_token:
                            session = refreshed
                            headers["Authorization"] = f"Bearer {refreshed.access_token}"
                            response = client.request(method, url, params=params, json=json_body, headers=headers)
                    except GenesisAuthError as exc:
                        raise GenesisSkillError(
                            exc.code,
                            exc.message,
                            hint=exc.hint,
                            http_status=exc.http_status,
                        ) from exc
        except httpx.TimeoutException as exc:
            raise GenesisSkillError(
                "PLATFORM_TIMEOUT",
                f"{action_label}超时",
                hint="请检查网络连接或稍后重试。",
                http_status=504,
            ) from exc
        except httpx.HTTPError as exc:
            raise GenesisSkillError(
                "PLATFORM_UNREACHABLE",
                f"无法连接启元平台（{action_label}）",
                hint="请确认启元平台服务可访问且网络正常。",
                http_status=503,
            ) from exc

        if response.status_code == 401 and hasattr(self._auth, "report_platform_auth_issue"):
            self._auth.report_platform_auth_issue(
                expected_identity=session.auth_identity,
                message="企业技能网关令牌未生效或已过期（HTTP 401），请重新登录",
                source="skills",
            )
        elif response.status_code == 200 and hasattr(self._auth, "clear_platform_auth_issue"):
            self._auth.clear_platform_auth_issue(
                expected_identity=session.auth_identity,
                source="skills",
            )

        if response.status_code != 200:
            raise _map_http_error(response, action_label=action_label)
        return response, configured_base, session

    def get_catalog(
        self,
        *,
        keyword: str = "",
        category: str = "",
        force_refresh: bool = False,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        """Return cached or freshly fetched organization skills catalog."""
        status = self._auth.get_status()
        if not status.get("authenticated"):
            clear_genesis_skills_cache()
            return {
                "authenticated": False,
                "distribution_enabled": False,
                "org_id": "",
                "org_name": "",
                "items": [],
                "total": 0,
                "synced_at": None,
                "error": None,
            }

        session_summary = status.get("session") or {}
        user_info = session_summary.get("user") or {}
        user_sub = str(user_info.get("sub") or "")
        tenant_id = str(user_info.get("tenant_id") or "")
        tenant_name = str(user_info.get("tenant_name") or "")
        cfg = self._auth.get_config()
        use_cache = not force_refresh and not keyword.strip() and not category.strip() and page == 1 and page_size == 50

        if use_cache:
            with _CACHE_LOCK:
                cached = _read_disk_cache()
            ttl = _ERROR_CACHE_TTL_SECONDS if (cached and cached.get("error")) else _CACHE_TTL_SECONDS
            if (
                cached is not None
                and cached.get("user_sub") == user_sub
                and cached.get("platform_base_url") == cfg.platform_base_url.rstrip("/")
                and (time.time() - float(cached.get("synced_at") or 0.0)) < ttl
            ):
                return {
                    "authenticated": True,
                    "distribution_enabled": bool(cached.get("distribution_enabled", True)),
                    "org_id": str(cached.get("org_id") or tenant_id),
                    "org_name": str(cached.get("org_name") or tenant_name),
                    "items": cached.get("items") or [],
                    "total": int(cached.get("total") or 0),
                    "synced_at": cached.get("synced_at"),
                    "error": cached.get("error"),
                }

        params: dict[str, Any] = {
            "page": max(1, int(page)),
            "page_size": max(1, min(100, int(page_size))),
            "include_unsupported": "true",
        }
        if keyword.strip():
            params["keyword"] = keyword.strip()[:100]
        if category.strip():
            params["category"] = category.strip()[:32]

        now = time.time()
        try:
            response, configured_base, session = self._request_with_retry(
                "GET",
                "/api/worker-skills/v1/skills",
                params=params,
                timeout_seconds=min(cfg.http_timeout_seconds, 8.0),
                action_label="获取组织技能目录",
            )
            payload = response.json()
            if not isinstance(payload, dict):
                raise GenesisSkillError("INVALID_RESPONSE", "组织技能目录响应格式无效", http_status=502)
            result = {
                "authenticated": True,
                "distribution_enabled": bool(payload.get("distribution_enabled", True)),
                "org_id": str(payload.get("org_id") or session.user.tenant_id or tenant_id),
                "org_name": str(payload.get("org_name") or session.user.tenant_name or tenant_name),
                "items": payload.get("items") if isinstance(payload.get("items"), list) else [],
                "total": int(payload.get("total") or 0),
                "synced_at": now,
                "error": None,
            }
            user_sub = session.user.sub
        except GenesisSkillError as exc:
            configured_base = cfg.platform_base_url.rstrip("/")
            result = {
                "authenticated": exc.http_status != 401,
                "distribution_enabled": False,
                "org_id": tenant_id,
                "org_name": tenant_name,
                "items": [],
                "total": 0,
                "synced_at": now,
                "error": exc.to_dict(),
            }

        if use_cache:
            with _CACHE_LOCK:
                try:
                    _write_disk_cache(
                        {
                            **result,
                            "user_sub": user_sub,
                            "platform_base_url": configured_base,
                        }
                    )
                except Exception as exc:
                    logger.debug("Failed to write genesis_skills_cache.json: %s", exc)
        return result

    def get_skill_detail(self, resource_id: str) -> dict[str, Any]:
        """Fetch detailed metadata & SKILL.md preview for one organization skill."""
        cfg = self._auth.get_config()
        response, _, _ = self._request_with_retry(
            "GET",
            f"/api/worker-skills/v1/skills/{resource_id}",
            timeout_seconds=min(cfg.http_timeout_seconds, 8.0),
            action_label="获取组织技能详情",
        )
        payload = response.json()
        if not isinstance(payload, dict):
            raise GenesisSkillError("INVALID_RESPONSE", "组织技能详情响应格式无效", http_status=502)
        return payload

    def fetch_manifest(self, resource_id: str, version_id: str) -> tuple[GenesisSkillManifest, str, Any]:
        """Fetch S-2 fixed-version distribution manifest."""
        cfg = self._auth.get_config()
        response, configured_base, session = self._request_with_retry(
            "GET",
            f"/api/worker-skills/v1/skills/{resource_id}/versions/{version_id}/manifest",
            timeout_seconds=min(cfg.http_timeout_seconds, 10.0),
            action_label="获取技能分发清单",
        )
        parsed = GenesisSkillManifest.from_dict(response.json())
        if parsed is None:
            raise GenesisSkillError(
                "INVALID_MANIFEST",
                "技能分发清单格式无效或缺少必要校验字段",
                http_status=502,
            )
        return parsed, configured_base, session

    def download_bundle(
        self,
        resource_id: str,
        version_id: str,
        *,
        bundle_path: str = "",
        max_bytes: int = _MAX_BUNDLE_BYTES,
    ) -> tuple[bytes, str]:
        """Download S-2 fixed-version immutable ZIP bytes with strict size limit."""
        path = bundle_path.strip() if bundle_path.strip().startswith("/api/worker-skills/v1/") else (
            f"/api/worker-skills/v1/skills/{resource_id}/versions/{version_id}/bundle"
        )
        base, _, session = self._require_platform_and_session()
        access_token = session.access_token
        url = f"{base}{path}"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/zip",
        }
        timeout = max(self._auth.get_config().http_timeout_seconds, 30.0)

        def _stream_once(req_headers: dict[str, str]) -> tuple[int, bytes, str, httpx.Response]:
            with self._http_factory(timeout) as client:
                with client.stream("GET", url, headers=req_headers) as resp:
                    if resp.status_code != 200:
                        resp.read()
                        return resp.status_code, b"", "", resp
                    content_length = resp.headers.get("Content-Length")
                    if content_length and content_length.isdigit() and int(content_length) > max_bytes:
                        raise GenesisSkillError(
                            "SKILL_BUNDLE_TOO_LARGE",
                            "组织技能包超过允许的体积上限（32 MiB）",
                            http_status=413,
                        )
                    buf = bytearray()
                    for chunk in resp.iter_bytes():
                        if len(buf) + len(chunk) > max_bytes:
                            raise GenesisSkillError(
                                "SKILL_BUNDLE_TOO_LARGE",
                                "组织技能包超过允许的体积上限（32 MiB）",
                                http_status=413,
                            )
                        buf.extend(chunk)
                    header_sha = str(resp.headers.get("X-Content-SHA256") or "").strip().lower()
                    return 200, bytes(buf), header_sha, resp

        try:
            code, raw, header_sha, resp = _stream_once(headers)
            if code == 401:
                try:
                    refreshed = self._auth.refresh_session(
                        force=True,
                        stale_access_token=access_token,
                        probe_platform=False,
                        expected_identity=session.auth_identity,
                    )
                    if refreshed.access_token and refreshed.access_token != access_token:
                        headers["Authorization"] = f"Bearer {refreshed.access_token}"
                        code, raw, header_sha, resp = _stream_once(headers)
                except GenesisAuthError as exc:
                    raise GenesisSkillError(exc.code, exc.message, hint=exc.hint, http_status=exc.http_status) from exc
        except GenesisSkillError:
            raise
        except httpx.TimeoutException as exc:
            raise GenesisSkillError("PLATFORM_TIMEOUT", "下载组织技能包超时", http_status=504) from exc
        except httpx.HTTPError as exc:
            raise GenesisSkillError("PLATFORM_UNREACHABLE", "下载组织技能包失败，无法连接平台", http_status=503) from exc

        if code != 200:
            raise _map_http_error(resp, action_label="下载组织技能包")
        return raw, header_sha

    def verify_batch(
        self,
        items: list[dict[str, str]],
        *,
        timeout_seconds: float = 4.0,
    ) -> dict[str, Any]:
        """Call S-3 POST /api/worker-skills/v1/skills/verify for up to 50 items."""
        response, _, _ = self._request_with_retry(
            "POST",
            "/api/worker-skills/v1/skills/verify",
            json_body={"items": items},
            timeout_seconds=timeout_seconds,
            action_label="在线复核组织技能权限",
        )
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise GenesisSkillError("INVALID_RESPONSE", "组织技能复核响应格式无效", http_status=502)
        return payload


_CLIENT_LOCK = threading.Lock()
_DEFAULT_CLIENT: GenesisSkillClient | None = None


def get_genesis_skill_client() -> GenesisSkillClient:
    """Return process-wide singleton GenesisSkillClient."""
    global _DEFAULT_CLIENT
    with _CLIENT_LOCK:
        if _DEFAULT_CLIENT is None:
            _DEFAULT_CLIENT = GenesisSkillClient()
        return _DEFAULT_CLIENT
