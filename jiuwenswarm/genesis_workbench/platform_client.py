"""Genesis Platform client for organization workbench apps and L1 SSO session exchange."""

from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from jiuwenswarm.genesis_auth.config import (
    get_genesis_auth_dir,
    load_genesis_auth_config,
    prefer_ipv4_loopback,
)
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService, get_genesis_auth_service
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import WorkbenchApp, WorkbenchIcon, utc_now_iso

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 180.0
_REQUEST_TIMEOUT_SECONDS = 12.0
_CONNECT_TIMEOUT_SECONDS = 3.0
_CACHE_LOCK = threading.RLock()


def _effective_request_timeout_seconds() -> float:
    raw = os.environ.get("WORKBENCH_CATALOG_TIMEOUT_SECONDS")
    if raw:
        try:
            val = float(raw)
            if 2.0 <= val <= 30.0:
                return val
        except ValueError:
            pass
    return _REQUEST_TIMEOUT_SECONDS


class _InFlightCatalogCall:
    __slots__ = ("done", "result")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: dict[str, Any] | None = None


_IN_FLIGHT_REQUESTS: dict[str, _InFlightCatalogCall] = {}

HttpClientFactory = Callable[[float], httpx.Client]


def _default_http_client(timeout: float) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(timeout, connect=min(timeout, _CONNECT_TIMEOUT_SECONDS)),
        follow_redirects=False,
    )


def _cache_file_path() -> Path:
    return get_genesis_auth_dir() / "genesis_workbench_org_cache.json"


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
    fd, tmp_name = tempfile.mkstemp(prefix="genesis_wb_", suffix=".tmp", dir=str(path.parent))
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


_UNREACHABLE_BACKOFF_SECONDS = 20.0
_UNREACHABLE_BACKOFF: dict[str, float] = {}


def is_org_catalog_in_backoff() -> bool:
    """Return True when the platform org catalog recently timed out and is in backoff."""
    now_ts = time.time()
    with _CACHE_LOCK:
        return any((now_ts - ts) < _UNREACHABLE_BACKOFF_SECONDS for ts in _UNREACHABLE_BACKOFF.values())


def clear_workbench_org_cache() -> None:
    """Clear cached organization workbench apps (called on logout or org switch)."""
    with _CACHE_LOCK:
        _UNREACHABLE_BACKOFF.clear()
        path = _cache_file_path()
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass


def _build_configured_ecosystem_fallback(
    assistant_url: str,
    studio_url: str,
) -> list[WorkbenchApp]:
    """Synthesize Genesis ecosystem shortcuts from configured URLs when Platform lacks /workbench/apps."""
    apps: list[WorkbenchApp] = []
    if assistant_url:
        try:
            apps.append(
                WorkbenchApp.from_dict(
                    {
                        "app_id": "genesis-assistant",
                        "name": "启元 Assistant",
                        "short_name": "启元",
                        "description": "企业云端 AI 问答、知识检索与多轮 A2UI 审批协作",
                        "url": assistant_url,
                        "group": "启元生态",
                        "open_mode": "embedded",
                        "auth_mode": "oidc_sso",
                        "icon": {"type": "text", "value": "启元", "color": "#2563EB"},
                        "badge_text": "官方",
                        "default_recommended_favorite": True,
                        "sort_order": 1,
                    },
                    forced_source="org",
                ),
            )
        except WorkbenchError:
            pass
    if studio_url:
        try:
            apps.append(
                WorkbenchApp.from_dict(
                    {
                        "app_id": "genesis-studio",
                        "name": "启元 Studio",
                        "short_name": "ST",
                        "description": "企业智能体编排、技能发布与模型治理控制台",
                        "url": studio_url,
                        "group": "启元生态",
                        "open_mode": "embedded",
                        "auth_mode": "oidc_sso",
                        "icon": {"type": "text", "value": "ST", "color": "#4F46E5"},
                        "badge_text": "官方",
                        "sort_order": 2,
                    },
                    forced_source="org",
                ),
            )
        except WorkbenchError:
            pass
    return apps


class WorkbenchPlatformClient:
    """Fetches organization-managed workbench apps and L1 SSO bootstrap URLs from Genesis Platform."""

    def __init__(
        self,
        *,
        auth_service: GenesisAuthService | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        self._auth = auth_service if auth_service is not None else get_genesis_auth_service()
        self._http_factory = http_client_factory if http_client_factory is not None else _default_http_client

    def get_org_apps(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Return organization workbench apps, org metadata, and sync health."""
        status = self._auth.get_status()
        authenticated = bool(status.get("authenticated"))
        session_info = status.get("session") if isinstance(status.get("session"), dict) else {}
        user_info = session_info.get("user") if isinstance(session_info.get("user"), dict) else {}
        config = load_genesis_auth_config()
        org_id = str(user_info.get("tenant_id") or session_info.get("org_id") or "").strip()
        org_name = str(user_info.get("tenant_name") or session_info.get("org_name") or "").strip() or "当前组织"
        subject = str(user_info.get("sub") or session_info.get("sub") or session_info.get("user_id") or "").strip()

        if not authenticated:
            clear_workbench_org_cache()
            return {
                "authenticated": False,
                "org_id": None,
                "org_name": None,
                "sync_source": "offline",
                "synced_at": None,
                "apps": [],
                "error": None,
            }

        platform_base = (config.platform_base_url or "").strip().rstrip("/")
        assistant_url = (getattr(config, "assistant_web_url", "") or getattr(config, "assistant_url", "") or "").strip()
        studio_url = (getattr(config, "studio_web_url", "") or getattr(config, "studio_url", "") or "").strip()
        fallback_apps = _build_configured_ecosystem_fallback(assistant_url, studio_url)

        if not platform_base:
            return {
                "authenticated": True,
                "org_id": org_id or None,
                "org_name": org_name,
                "sync_source": "configured_ecosystem",
                "synced_at": utc_now_iso(),
                "apps": [app.to_dict() for app in fallback_apps],
                "error": None,
            }

        cache_key = f"{platform_base}|{org_id}|{subject}"
        now_ts = time.time()
        stale_cached: dict[str, Any] | None = None
        in_unreachable_backoff = False
        waiter_flight: _InFlightCatalogCall | None = None
        leader_flight: _InFlightCatalogCall | None = None
        with _CACHE_LOCK:
            cached = _read_disk_cache()
            if cached and cached.get("cache_key") == cache_key:
                stale_cached = cached
                age_s = max(0.0, now_ts - float(cached.get("fetched_ts") or 0.0))
                if not force_refresh and age_s < _CACHE_TTL_SECONDS:
                    return {
                        "authenticated": True,
                        "org_id": cached.get("org_id") or org_id or None,
                        "org_name": cached.get("org_name") or org_name,
                        "sync_source": cached.get("sync_source") or "cache",
                        "cached_sync_source": str(cached.get("sync_source") or ""),
                        "cache_age_s": round(age_s, 3),
                        "synced_at": cached.get("synced_at"),
                        "apps": cached.get("apps") or [],
                        "error": None,
                    }
            last_fail_ts = _UNREACHABLE_BACKOFF.get(cache_key)
            if last_fail_ts is not None and (now_ts - last_fail_ts) < _UNREACHABLE_BACKOFF_SECONDS:
                in_unreachable_backoff = True
            elif cache_key in _IN_FLIGHT_REQUESTS:
                waiter_flight = _IN_FLIGHT_REQUESTS[cache_key]
            else:
                leader_flight = _InFlightCatalogCall()
                _IN_FLIGHT_REQUESTS[cache_key] = leader_flight

        if waiter_flight is not None:
            timeout_s = _effective_request_timeout_seconds()
            waiter_flight.done.wait(timeout=timeout_s + 2.0)
            if isinstance(waiter_flight.result, dict):
                return copy.deepcopy(waiter_flight.result)
            waiter_error = {
                "code": "PLATFORM_UNREACHABLE",
                "message": "暂时无法连接启元平台应用目录，已展示缓存或基础入口",
            }
            if stale_cached and isinstance(stale_cached.get("apps"), list) and stale_cached["apps"]:
                stale_age = round(max(0.0, time.time() - float(stale_cached.get("fetched_ts") or 0.0)), 3)
                return {
                    "authenticated": True,
                    "org_id": stale_cached.get("org_id") or org_id or None,
                    "org_name": stale_cached.get("org_name") or org_name,
                    "sync_source": "stale_cache",
                    "cached_sync_source": str(stale_cached.get("sync_source") or ""),
                    "cache_age_s": stale_age,
                    "synced_at": stale_cached.get("synced_at"),
                    "apps": copy.deepcopy(stale_cached["apps"]),
                    "error": waiter_error,
                }
            return {
                "authenticated": True,
                "org_id": org_id or None,
                "org_name": org_name,
                "sync_source": "configured_ecosystem",
                "synced_at": utc_now_iso(),
                "apps": [app.to_dict() for app in fallback_apps],
                "error": waiter_error,
            }

        if in_unreachable_backoff:
            backoff_error = {
                "code": "PLATFORM_UNREACHABLE",
                "message": "暂时无法连接启元平台应用目录，已展示缓存或基础入口",
            }
            if stale_cached and isinstance(stale_cached.get("apps"), list) and stale_cached["apps"]:
                stale_age = round(max(0.0, time.time() - float(stale_cached.get("fetched_ts") or 0.0)), 3)
                return {
                    "authenticated": True,
                    "org_id": stale_cached.get("org_id") or org_id or None,
                    "org_name": stale_cached.get("org_name") or org_name,
                    "sync_source": "stale_cache",
                    "cached_sync_source": str(stale_cached.get("sync_source") or ""),
                    "cache_age_s": stale_age,
                    "synced_at": stale_cached.get("synced_at"),
                    "apps": stale_cached["apps"],
                    "error": backoff_error,
                }
            return {
                "authenticated": True,
                "org_id": org_id or None,
                "org_name": org_name,
                "sync_source": "configured_ecosystem",
                "synced_at": utc_now_iso(),
                "apps": [app.to_dict() for app in fallback_apps],
                "error": backoff_error,
            }

        def _finish_flight(result: dict[str, Any]) -> dict[str, Any]:
            if leader_flight is not None:
                leader_flight.result = copy.deepcopy(result)
                with _CACHE_LOCK:
                    if _IN_FLIGHT_REQUESTS.get(cache_key) is leader_flight:
                        _IN_FLIGHT_REQUESTS.pop(cache_key, None)
                leader_flight.done.set()
            return result

        try:
            return _finish_flight(
                self._fetch_org_apps_from_platform(
                    platform_base=platform_base,
                    org_id=org_id,
                    org_name=org_name,
                    cache_key=cache_key,
                    now_ts=now_ts,
                    stale_cached=stale_cached,
                    fallback_apps=fallback_apps,
                    force_refresh=force_refresh,
                )
            )
        except Exception:
            if leader_flight is not None:
                with _CACHE_LOCK:
                    if _IN_FLIGHT_REQUESTS.get(cache_key) is leader_flight:
                        _IN_FLIGHT_REQUESTS.pop(cache_key, None)
                leader_flight.done.set()
            raise

    def _fetch_org_apps_from_platform(
        self,
        *,
        platform_base: str,
        org_id: str,
        org_name: str,
        cache_key: str,
        now_ts: float,
        stale_cached: dict[str, Any] | None,
        fallback_apps: list[WorkbenchApp],
        force_refresh: bool,
    ) -> dict[str, Any]:
        endpoint = prefer_ipv4_loopback(f"{platform_base}/api/v1/workbench/apps?surface=workpal")
        extra_headers: dict[str, str] = {"Accept": "application/json"}
        if org_id:
            extra_headers["X-Genesis-Org-Id"] = org_id

        remote_apps: list[WorkbenchApp] = []
        sync_source = "platform"
        sync_error: dict[str, str] | None = None
        remote_org_name = org_name
        cache_age_s: float | None = (
            max(0.0, now_ts - float(stale_cached["fetched_ts"]))
            if stale_cached and stale_cached.get("fetched_ts") is not None
            else None
        )
        timeout_seconds = _effective_request_timeout_seconds()
        req_t0 = time.monotonic()

        try:
            if hasattr(self._auth, "request_with_auth_retry"):
                resp, _ = self._auth.request_with_auth_retry(
                    "GET",
                    endpoint,
                    headers=extra_headers,
                    timeout_seconds=timeout_seconds,
                    http_client_factory=self._http_factory,
                    report_401_issue=True,
                    issue_source="workbench",
                )
            else:
                access_token = self._auth.get_valid_access_token()
                headers = {
                    **extra_headers,
                    "Authorization": f"Bearer {access_token}",
                }
                with self._http_factory(timeout_seconds) as client:
                    resp = client.get(endpoint, headers=headers)
        except GenesisAuthError as exc:
            if exc.code == "SESSION_EXPIRED" or exc.http_status == 401:
                clear_workbench_org_cache()
                return {
                    "authenticated": False,
                    "org_id": None,
                    "org_name": None,
                    "sync_source": "offline",
                    "synced_at": None,
                    "apps": [],
                    "error": {
                        "code": "SESSION_EXPIRED",
                        "message": "启元 AI 登录会话已失效，请重新登录",
                    },
                }
            logger.info("Genesis workbench skipped platform sync because token unavailable: %s", exc)
            return {
                "authenticated": True,
                "org_id": org_id or None,
                "org_name": org_name,
                "sync_source": "configured_ecosystem",
                "synced_at": utc_now_iso(),
                "apps": [app.to_dict() for app in fallback_apps],
                "error": {"code": "TOKEN_UNAVAILABLE", "message": "企业登录令牌暂不可用，已展示基础生态入口"},
            }
        except Exception as exc:
            elapsed_ms = max(0, int((time.monotonic() - req_t0) * 1000))
            logger.warning(
                "Failed to fetch Genesis workbench org apps: %s (ms=%d timeout=%.1fs force_refresh=%s cache_age_s=%s)",
                exc,
                elapsed_ms,
                timeout_seconds,
                force_refresh,
                f"{cache_age_s:.1f}" if cache_age_s is not None else "-",
            )
            with _CACHE_LOCK:
                _UNREACHABLE_BACKOFF[cache_key] = time.time()
            try:
                from jiuwenswarm.genesis_governance.gating import record_governance_health_error

                record_governance_health_error("workbench", "DEPENDENCY_DOWN")
            except Exception:  # noqa: BLE001
                pass
            resp = None
            sync_source = "configured_ecosystem"
            remote_apps = fallback_apps
            sync_error = {
                "code": "PLATFORM_UNREACHABLE",
                "message": "暂时无法连接启元平台应用目录，已展示缓存或基础入口",
            }

        if resp is not None:
            try:
                if resp.status_code == 200:
                    body = resp.json()
                    raw_apps = body.get("apps") if isinstance(body, dict) else None
                    if isinstance(body, dict) and isinstance(body.get("org_name"), str) and body["org_name"].strip():
                        remote_org_name = body["org_name"].strip()
                    if isinstance(raw_apps, list):
                        for item in raw_apps:
                            try:
                                remote_apps.append(WorkbenchApp.from_dict(item, forced_source="org"))
                            except WorkbenchError:
                                continue
                    # Treat HTTP 200 catalog from Platform as authoritative so admin disable / surface filtering takes effect.
                elif resp.status_code in {404, 405, 501}:
                    # Platform has not rolled out /api/v1/workbench/apps yet: graceful fallback without noisy failure.
                    sync_source = "configured_ecosystem"
                    remote_apps = fallback_apps
                elif resp.status_code == 401:
                    sync_source = "configured_ecosystem"
                    remote_apps = fallback_apps
                    sync_error = {
                        "code": "PLATFORM_HTTP_401",
                        "message": "启元平台应用目录鉴权未通过（HTTP 401），已降级展示基础入口，请尝试重新登录或核对平台受众配置",
                    }
                else:
                    sync_source = "configured_ecosystem"
                    remote_apps = fallback_apps
                    sync_error = {
                        "code": f"PLATFORM_HTTP_{resp.status_code}",
                        "message": f"启元平台应用目录暂不可用（HTTP {resp.status_code}），已降级展示基础入口",
                    }
            except Exception as exc:
                logger.warning("Failed to parse Genesis workbench org apps response: %s", exc)
                sync_source = "configured_ecosystem"
                remote_apps = fallback_apps
                sync_error = {
                    "code": "PLATFORM_INVALID_RESPONSE",
                    "message": "启元平台应用目录响应格式异常，已展示缓存或基础入口",
                }

        remote_apps.sort(key=lambda item: (item.sort_order, item.name))
        synced_at = utc_now_iso()
        serialized = [app.to_dict() for app in remote_apps]

        if sync_error is not None:
            # Do not overwrite healthy disk cache on transient errors; prefer stale cache if available.
            if stale_cached and isinstance(stale_cached.get("apps"), list) and stale_cached["apps"]:
                stale_age = round(max(0.0, time.time() - float(stale_cached.get("fetched_ts") or 0.0)), 3)
                return {
                    "authenticated": True,
                    "org_id": stale_cached.get("org_id") or org_id or None,
                    "org_name": stale_cached.get("org_name") or remote_org_name,
                    "sync_source": "stale_cache",
                    "cached_sync_source": str(stale_cached.get("sync_source") or ""),
                    "cache_age_s": stale_age,
                    "synced_at": stale_cached.get("synced_at"),
                    "apps": stale_cached["apps"],
                    "error": sync_error,
                }
            return {
                "authenticated": True,
                "org_id": org_id or None,
                "org_name": remote_org_name,
                "sync_source": sync_source,
                "synced_at": synced_at,
                "apps": serialized,
                "error": sync_error,
            }

        with _CACHE_LOCK:
            _UNREACHABLE_BACKOFF.pop(cache_key, None)
            _write_disk_cache(
                {
                    "cache_key": cache_key,
                    "fetched_ts": time.time(),
                    "org_id": org_id or None,
                    "org_name": remote_org_name,
                    "sync_source": sync_source,
                    "synced_at": synced_at,
                    "apps": serialized,
                },
            )

        return {
            "authenticated": True,
            "org_id": org_id or None,
            "org_name": remote_org_name,
            "sync_source": sync_source,
            "cached_sync_source": sync_source,
            "cache_age_s": 0.0,
            "synced_at": synced_at,
            "apps": serialized,
            "error": None,
        }

    def request_sso_bootstrap(
        self,
        *,
        app_id: str | None = None,
        fallback_url: str = "",
        surface: str = "workpal_embedded",
    ) -> dict[str, Any]:
        """Request a one-time L1 SSO launch/bootstrap URL (prefers Auth native web-sso-handoff)."""
        if hasattr(self._auth, "request_sso_launch") and app_id:
            try:
                return self._auth.request_sso_launch(
                    target_app=app_id,
                    fallback_url=fallback_url,
                    surface=surface,
                    http_client_factory=self._http_factory,
                )
            except GenesisAuthError as exc:
                return {
                    "supported": False,
                    "mode": "direct",
                    "reason": exc.code.lower(),
                    "reauth_required": exc.http_status == 401,
                    "launch_url": fallback_url,
                    "bootstrap_url": None,
                }

        status = self._auth.get_status()
        if not status.get("authenticated"):
            return {
                "supported": False,
                "mode": "direct",
                "reason": "not_authenticated",
                "reauth_required": False,
                "launch_url": fallback_url,
                "bootstrap_url": None,
            }

        config = load_genesis_auth_config()
        session_info = status.get("session") if isinstance(status.get("session"), dict) else {}
        user_info = session_info.get("user") if isinstance(session_info.get("user"), dict) else {}
        org_id = str(user_info.get("tenant_id") or session_info.get("org_id") or "").strip()
        platform_base = (config.platform_base_url or "").strip().rstrip("/")
        if not platform_base:
            return {
                "supported": False,
                "mode": "direct",
                "reason": "platform_not_configured",
                "reauth_required": False,
                "launch_url": fallback_url,
                "bootstrap_url": None,
            }

        try:
            access_token = self._auth.get_valid_access_token()
        except Exception:
            return {
                "supported": False,
                "mode": "direct",
                "reason": "token_unavailable",
                "reauth_required": False,
                "launch_url": fallback_url,
                "bootstrap_url": None,
            }

        endpoint = prefer_ipv4_loopback(f"{platform_base}/api/v1/auth/sso/exchange-code")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload: dict[str, Any] = {
            "target_partition": "workpal_desktop",
            "org_id": org_id or None,
        }
        if app_id:
            payload["app_id"] = app_id

        try:
            with self._http_factory(_REQUEST_TIMEOUT_SECONDS) as client:
                resp = client.post(endpoint, headers=headers, json=payload)
            if resp.status_code == 200:
                body = resp.json()
                bootstrap_url = body.get("bootstrap_url") if isinstance(body, dict) else None
                if isinstance(bootstrap_url, str) and bootstrap_url.startswith(("http://", "https://")):
                    return {
                        "supported": True,
                        "mode": "bootstrap_only",
                        "launch_url": fallback_url or bootstrap_url,
                        "bootstrap_url": bootstrap_url,
                        "expires_in": int(body.get("expires_in") or 30),
                        "reauth_required": False,
                    }
            if resp.status_code in {404, 405, 501}:
                return {
                    "supported": False,
                    "mode": "direct",
                    "reason": "endpoint_not_enabled",
                    "reauth_required": False,
                    "launch_url": fallback_url,
                    "bootstrap_url": None,
                }
            return {
                "supported": False,
                "mode": "direct",
                "reason": f"http_{resp.status_code}",
                "reauth_required": False,
                "launch_url": fallback_url,
                "bootstrap_url": None,
            }
        except Exception as exc:
            logger.info("L1 SSO bootstrap exchange unavailable: %s", exc)
            return {
                "supported": False,
                "mode": "direct",
                "reason": "network_error",
                "reauth_required": False,
                "launch_url": fallback_url,
                "bootstrap_url": None,
            }


_DEFAULT_CLIENT: WorkbenchPlatformClient | None = None


def get_workbench_platform_client() -> WorkbenchPlatformClient:
    """Return process-wide default WorkbenchPlatformClient."""
    global _DEFAULT_CLIENT
    if _DEFAULT_CLIENT is None:
        _DEFAULT_CLIENT = WorkbenchPlatformClient()
    return _DEFAULT_CLIENT
