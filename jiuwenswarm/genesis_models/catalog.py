"""Enterprise model catalog and quota synchronization from Genesis Platform."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlparse

import httpx

from jiuwenswarm.genesis_auth.config import GenesisAuthConfig, get_genesis_auth_dir, prefer_ipv4_loopback
from jiuwenswarm.genesis_auth.errors import (
    GenesisAuthError,
    make_auth_timeout_error,
    make_auth_unreachable_error,
)
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService, get_genesis_auth_service
from jiuwenswarm.genesis_models.proxy_state import get_local_proxy_config

logger = logging.getLogger(__name__)

GENESIS_PLATFORM_MODEL_SOURCE = "genesis-platform"
# Do NOT use ":" in model_id — JiuwenSwarm encodes selections as "model:<id>" / "model_group:<id>[:<route_id>]"
# and parses them with split(":", 2).
GENESIS_MODEL_ID_PREFIX = "genesis_"
ModelEgressZone = Literal["local", "intranet", "external", "unknown"]
VALID_MODEL_EGRESS_ZONES: frozenset[str] = frozenset({"local", "intranet", "external", "unknown"})
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_CACHE_TTL_SECONDS = 120.0
_ERROR_CACHE_TTL_SECONDS = 10.0
_CACHE_LOCK = threading.RLock()

HttpClientFactory = Callable[[float], httpx.Client]


def _default_http_client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=False)


def _cache_file_path() -> Path:
    return get_genesis_auth_dir() / "genesis_models_cache.json"


def _matches_catalog_identity(
    cached: dict[str, Any],
    session: dict[str, Any],
    config: GenesisAuthConfig,
) -> bool:
    user = session.get("user") or {}
    return bool(
        user.get("sub")
        and cached.get("user_sub") == user["sub"]
        and cached.get("tenant_id") == str(user.get("tenant_id") or "")
        and cached.get("issuer") == session.get("issuer") == config.auth_issuer
        and cached.get("platform_base_url") == config.platform_base_url
    )


@dataclass
class GenesisEnterpriseModel:
    """Normalized enterprise model metadata returned by Platform /api/model-gateway/v1/models."""

    id: str
    display_name: str
    provider_code: str = ""
    provider_name: str = ""
    resource_scope: str = "tenant"
    is_default: bool = False
    supports_stream: bool = True
    supports_tools: bool = True
    context_window: int | None = None
    created: int = 0
    owned_by: str = "enterprise"
    egress_zone: str = "intranet"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GenesisEnterpriseModel | None:
        model_id = str(data.get("id") or "").strip()
        if not model_id:
            return None
        ctx = data.get("context_window")
        context_window = int(ctx) if isinstance(ctx, int) and ctx > 0 else None
        raw_scope = str(data.get("resource_scope") or "").strip().lower()
        owned_by = str(data.get("owned_by") or "enterprise").strip().lower() or "enterprise"
        if raw_scope in {"tenant", "user"}:
            resource_scope = raw_scope
        else:
            resource_scope = "user" if owned_by == "user" else "tenant"
        raw_zone = str(data.get("egress_zone") or "").strip().lower()
        egress_zone = raw_zone if raw_zone in {"local", "intranet", "external"} else "intranet"
        return cls(
            id=model_id,
            display_name=str(data.get("display_name") or model_id).strip(),
            provider_code=str(data.get("provider_code") or "").strip(),
            provider_name=str(data.get("provider_name") or "").strip(),
            resource_scope=resource_scope,
            is_default=bool(data.get("is_default", False)),
            supports_stream=bool(data.get("supports_stream", True)),
            supports_tools=bool(data.get("supports_tools", True)),
            context_window=context_window,
            created=int(data.get("created") or 0),
            owned_by=owned_by,
            egress_zone=egress_zone,
        )


def classify_model_egress_zone(entry: Any) -> ModelEgressZone:
    """Derive a zero-trust data egress zone for a runtime model config entry."""
    if not isinstance(entry, dict):
        return "unknown"
    meta = entry.get("genesis_meta")
    meta = meta if isinstance(meta, dict) else {}
    explicit = str(entry.get("egress_zone") or meta.get("egress_zone") or "").strip().lower()
    if explicit in {"local", "intranet", "external"}:
        return explicit  # type: ignore[return-value]
    if is_genesis_model_entry(entry):
        return "intranet"
    client_cfg = entry.get("model_client_config")
    client_cfg = client_cfg if isinstance(client_cfg, dict) else {}
    api_base = str(client_cfg.get("api_base") or entry.get("api_base") or "").strip()
    if not api_base:
        return "unknown"
    parsed = urlparse(api_base)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return "unknown"
    if host in _LOOPBACK_HOSTS:
        return "local"
    return "external"


def is_genesis_model_entry(entry: Any) -> bool:
    """Return True if a WorkPal model config entry comes from Genesis Platform."""
    if not isinstance(entry, dict):
        return False
    return entry.get("source") == GENESIS_PLATFORM_MODEL_SOURCE


def build_genesis_model_entry(
    model: GenesisEnterpriseModel,
    *,
    proxy_base_url: str,
    local_proxy_key: str,
    tenant_name: str = "",
) -> dict[str, Any]:
    """Convert a GenesisEnterpriseModel into a read-only WorkPal runtime model entry.

    Entries are overlaid at runtime by get_available_models() and never persisted
    to config.yaml. Actual inference requests go through the local loopback proxy
    which injects the fresh OIDC Bearer access_token on every request.
    """
    # model_config_obj maps to openjiuwen ModelRequestConfig (request-level parameters only).
    # Never place client connection keys (model_provider / api_base / api_key) here because
    # ModelRequestConfig has extra='allow' and forwards unknown keys to OpenAI AsyncCompletions.create().
    model_config_obj: dict[str, Any] = {}
    if model.context_window is not None:
        model_config_obj["context_window"] = model.context_window

    return {
        "model_id": f"{GENESIS_MODEL_ID_PREFIX}{model.id}",
        "alias": model.display_name,
        "is_default": False,
        "source": GENESIS_PLATFORM_MODEL_SOURCE,
        "egress_zone": model.egress_zone,
        "read_only": True,
        "is_free": False,
        "genesis_meta": {
            "gateway_model_id": model.id,
            "provider_code": model.provider_code,
            "provider_name": model.provider_name,
            "resource_scope": model.resource_scope,
            "egress_zone": model.egress_zone,
            "is_org_default": model.is_default and model.resource_scope == "tenant",
            "is_personal_default": model.is_default and model.resource_scope == "user",
            "supports_stream": model.supports_stream,
            "supports_tools": model.supports_tools,
            "context_window": model.context_window,
            "tenant_name": tenant_name,
        },
        "model_client_config": {
            "client_provider": "OpenAI",
            "model_name": model.id,
            "api_base": proxy_base_url,
            "api_key": local_proxy_key,
            "verify_ssl": False,
            "vendor_key": "genesis-platform",
        },
        "model_config_obj": model_config_obj,
    }


def _read_disk_cache() -> dict[str, Any] | None:
    path = _cache_file_path()
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except Exception as exc:
        logger.debug("Failed to read genesis_models_cache.json: %s", exc)
        return None


def _write_disk_cache(payload: dict[str, Any]) -> None:
    path = _cache_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix="genesis_models_", suffix=".tmp", dir=str(path.parent))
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


def clear_genesis_models_cache() -> None:
    """Clear cached enterprise models and quota (called on logout or endpoint change)."""
    with _CACHE_LOCK:
        path = _cache_file_path()
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass


class GenesisModelCatalogService:
    """Synchronizes enterprise models & quota from Genesis Platform for WorkPal."""

    def __init__(
        self,
        auth_service: GenesisAuthService | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        self._auth = auth_service if auth_service is not None else get_genesis_auth_service()
        self._http_factory = http_client_factory if http_client_factory is not None else _default_http_client

    def get_catalog(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Return cached or freshly fetched enterprise models and monthly quota."""
        status = self._auth.get_status()
        if not status.get("authenticated"):
            clear_genesis_models_cache()
            return {
                "authenticated": False,
                "gateway_ready": False,
                "tenant_name": "",
                "models": [],
                "quota": None,
                "synced_at": None,
                "error": None,
            }

        session_summary = status.get("session") or {}
        user_info = session_summary.get("user") or {}
        tenant_name = str(user_info.get("tenant_name") or "")
        cfg = self._auth.get_config()

        if not force_refresh:
            with _CACHE_LOCK:
                cached = _read_disk_cache()
            ttl = _ERROR_CACHE_TTL_SECONDS if (cached and cached.get("error")) else _CACHE_TTL_SECONDS
            if (
                cached is not None
                and _matches_catalog_identity(cached, session_summary, cfg)
                and (time.time() - float(cached.get("synced_at") or 0.0)) < ttl
            ):
                return {
                    "authenticated": True,
                    "gateway_ready": bool(cached.get("gateway_ready", False)),
                    "tenant_name": str(cached.get("tenant_name") or tenant_name),
                    "models": cached.get("models") or [],
                    "quota": cached.get("quota"),
                    "synced_at": cached.get("synced_at"),
                    "error": cached.get("error"),
                }

        return self._fetch_and_cache(tenant_name=tenant_name)

    def _fetch_and_cache(self, *, tenant_name: str) -> dict[str, Any]:
        cfg = self._auth.get_config()
        if not cfg.platform_base_url:
            return {
                "authenticated": True,
                "gateway_ready": False,
                "tenant_name": tenant_name,
                "models": [],
                "quota": None,
                "synced_at": time.time(),
                "error": {
                    "code": "PLATFORM_NOT_CONFIGURED",
                    "message": "尚未配置启元平台地址",
                    "hint": "请在服务配置中填写启元平台地址后重试。",
                    "recoverable": True,
                },
            }

        try:
            session = self._auth.get_valid_session()
        except GenesisAuthError as exc:
            return {
                "authenticated": exc.http_status != 401,
                "gateway_ready": False,
                "tenant_name": tenant_name,
                "models": [],
                "quota": None,
                "synced_at": time.time(),
                "error": exc.to_dict(),
            }

        access_token = session.access_token
        tenant_name = session.user.tenant_name
        base = prefer_ipv4_loopback(cfg.platform_base_url.rstrip("/"))
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        timeout = min(cfg.http_timeout_seconds, 8.0)
        models: list[dict[str, Any]] = []
        quota: dict[str, Any] | None = None
        gateway_ready = False
        err_dict: dict[str, Any] | None = None

        try:
            with self._http_factory(timeout) as client:
                models_resp = client.get(f"{base}/api/model-gateway/v1/models", headers=headers)
                if models_resp.status_code == 401:
                    # Attempt a single forced token rotation in case the token expired or was rotated externally.
                    try:
                        refreshed = self._auth.refresh_session(
                            force=True,
                            stale_access_token=access_token,
                            probe_platform=False,
                            expected_identity=session.auth_identity,
                        )
                        if refreshed.access_token and refreshed.access_token != access_token:
                            access_token = refreshed.access_token
                            headers["Authorization"] = f"Bearer {access_token}"
                            models_resp = client.get(f"{base}/api/model-gateway/v1/models", headers=headers)
                    except GenesisAuthError as exc:
                        if exc.http_status != 401:
                            err_dict = exc.to_dict()
                if models_resp.status_code == 200:
                    if hasattr(self._auth, "clear_platform_auth_issue"):
                        self._auth.clear_platform_auth_issue(
                            expected_identity=session.auth_identity,
                            source="models",
                        )
                    payload = models_resp.json()
                    raw_items = payload.get("data") if isinstance(payload, dict) else []
                    if isinstance(raw_items, list):
                        for item in raw_items:
                            if isinstance(item, dict):
                                parsed = GenesisEnterpriseModel.from_dict(item)
                                if parsed is not None:
                                    models.append(parsed.to_dict())
                    gateway_ready = True
                    # Quota fetch is optional and must not break model list display.
                    try:
                        quota_resp = client.get(f"{base}/api/model-gateway/v1/quota", headers=headers)
                        if quota_resp.status_code == 200:
                            q_data = quota_resp.json()
                            if isinstance(q_data, dict):
                                quota = q_data
                    except Exception as exc:
                        logger.debug("Optional quota fetch skipped: %s", exc)
                elif models_resp.status_code == 401:
                    if hasattr(self._auth, "report_platform_auth_issue"):
                        self._auth.report_platform_auth_issue(
                            expected_identity=session.auth_identity,
                            message="企业模型网关令牌未生效或已过期（HTTP 401），请重新登录",
                            source="models",
                        )
                    err_dict = err_dict or {
                        "code": "GATEWAY_UNAUTHORIZED",
                        "message": "企业模型网关令牌未生效或已过期",
                        "hint": "请重新登录启元 AI，并确认认证中心已为客户端授予 genesis-model-gateway 受众与 platform.models.invoke 权限。",
                        "recoverable": True,
                    }
                elif models_resp.status_code == 403:
                    err_dict = {
                        "code": "GATEWAY_FORBIDDEN",
                        "message": "当前账号暂无企业模型访问权限",
                        "hint": "请联系组织管理员确认账号与租户状态，或为客户端开通企业模型权限。",
                        "recoverable": True,
                    }
                else:
                    err_dict = {
                        "code": "GATEWAY_ERROR",
                        "message": f"获取企业模型列表失败（HTTP {models_resp.status_code}）",
                        "hint": "请稍后点击刷新重试，或检查启元平台服务日志。",
                        "recoverable": True,
                    }
        except httpx.TimeoutException as exc:
            err_dict = make_auth_timeout_error(cfg.platform_base_url, str(exc)).to_dict()
        except httpx.HTTPError as exc:
            err_dict = make_auth_unreachable_error(cfg.platform_base_url, str(exc)).to_dict()
        except Exception as exc:
            err_dict = {
                "code": "GATEWAY_ERROR",
                "message": "同步企业模型列表时发生异常",
                "hint": "请稍后重试。",
                "detail": str(exc)[:200],
                "recoverable": True,
            }

        now = time.time()
        result = {
            "authenticated": True,
            "gateway_ready": gateway_ready,
            "tenant_name": tenant_name,
            "models": models,
            "quota": quota,
            "synced_at": now,
            "error": err_dict,
        }
        cache_record = {
            **result,
            "user_sub": session.user.sub,
            "tenant_id": session.user.tenant_id,
            "issuer": session.issuer,
            "platform_base_url": cfg.platform_base_url,
        }
        with _CACHE_LOCK:
            try:
                _write_disk_cache(cache_record)
            except Exception as exc:
                logger.debug("Failed to write genesis_models_cache.json: %s", exc)
        return result

    def list_runtime_entries(self, *, allow_network: bool = True) -> list[dict[str, Any]]:
        """Build read-only WorkPal model entries for get_available_models()."""
        status = self._auth.get_status(migrate_legacy=allow_network)
        if not status.get("authenticated"):
            return []
        session_summary = status.get("session") or {}
        user_info = session_summary.get("user") or {}
        tenant_name = str(user_info.get("tenant_name") or "")

        catalog: dict[str, Any] | None = None
        if allow_network:
            catalog = self.get_catalog(force_refresh=False)
        else:
            with _CACHE_LOCK:
                cached = _read_disk_cache()
            if cached is not None and _matches_catalog_identity(cached, session_summary, self._auth.get_config()):
                catalog = cached

        if not catalog or not catalog.get("models"):
            return []

        proxy_base_url, local_proxy_key = get_local_proxy_config()
        entries: list[dict[str, Any]] = []
        for raw in catalog.get("models") or []:
            if not isinstance(raw, dict):
                continue
            model = GenesisEnterpriseModel.from_dict(raw)
            if model is None:
                continue
            entries.append(
                build_genesis_model_entry(
                    model,
                    proxy_base_url=proxy_base_url,
                    local_proxy_key=local_proxy_key,
                    tenant_name=tenant_name,
                ),
            )
        return entries


_CATALOG_LOCK = threading.Lock()
_DEFAULT_CATALOG: GenesisModelCatalogService | None = None


def get_genesis_model_catalog_service() -> GenesisModelCatalogService:
    """Return process-wide singleton GenesisModelCatalogService."""
    global _DEFAULT_CATALOG
    with _CATALOG_LOCK:
        if _DEFAULT_CATALOG is None:
            _DEFAULT_CATALOG = GenesisModelCatalogService()
        return _DEFAULT_CATALOG


def list_genesis_model_entries(*, allow_network: bool = True) -> list[dict[str, Any]]:
    """Convenience helper for common/config.py and models_handlers.py."""
    try:
        return get_genesis_model_catalog_service().list_runtime_entries(allow_network=allow_network)
    except Exception as exc:
        logger.debug("Skipping Genesis enterprise models: %s", exc)
        return []
