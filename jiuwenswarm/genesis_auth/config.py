"""Configuration management for Genesis AI OIDC authentication.

Configuration resolves in four ordered layers (lowest to highest priority):
1. Code defaults (local development loopback endpoints).
2. Packaged read-only environment profile (`genesis-env.json` bundled at build time).
3. Deployment environment variables (`GENESIS_*`).
4. Local sparse user/developer overrides (`<root>/auth/genesis_config.json`), ignored
   when the environment is locked by deployment policy (`config_locked`).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.genesis_auth.errors import GenesisAuthError

logger = logging.getLogger(__name__)

DEFAULT_AUTH_ISSUER = "http://127.0.0.1:9100/genesis-auth"
DEFAULT_PLATFORM_BASE_URL = "http://127.0.0.1:8200"
DEFAULT_ASSISTANT_WEB_URL = "http://127.0.0.1:8101/genesis-assistant"
DEFAULT_STUDIO_WEB_URL = "http://127.0.0.1:8100/genesis-studio"
DEFAULT_ADMIN_WEB_URL = "http://127.0.0.1:8103/genesis-admin"
DEFAULT_PORTAL_WEB_URL = "http://127.0.0.1:8104/genesis-portal"
DEFAULT_CLIENT_ID = "genesis-workpal-native"
_LEGACY_WORKPAL_CLIENT_ID = "genesis-worker-native"
ASSIST_SCOPE = "platform.assist.use"
AUDIT_WRITE_SCOPE = "platform.workpal.audit.write"
DEFAULT_SCOPES = (
    "openid profile offline_access platform.models.invoke "
    "platform.skills.read platform.assist.use " + AUDIT_WRITE_SCOPE
)
DEFAULT_HTTP_TIMEOUT_SECONDS = 10.0

GENESIS_ENV_CONFIG_FILENAME = "genesis-env.json"
GENESIS_ENV_CONFIG_PATH_ENV = "GENESIS_ENV_CONFIG_PATH"

_EDITABLE_CONFIG_FIELDS: tuple[str, ...] = (
    "base_url",
    "auth_issuer",
    "platform_base_url",
    "assistant_web_url",
    "studio_web_url",
    "admin_web_url",
    "portal_web_url",
    "client_id",
    "scopes",
    "redirect_uri",
)

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}

_CONFIG_LOCK = threading.Lock()


def has_assist_scope(scopes: str | None) -> bool:
    """Return True if the space-delimited OAuth scope string includes platform.assist.use."""
    return ASSIST_SCOPE in str(scopes or "").split()


def _parse_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_VALUES:
            return True
        if normalized in _FALSE_VALUES:
            return False
    return None


def prefer_ipv4_loopback(url: str) -> str:
    """Rewrite localhost / ::1 to 127.0.0.1 for outbound server requests.

    On Windows, localhost often resolves to ::1 first while local services only
    bind 127.0.0.1/0.0.0.0, causing long TCP connect timeouts before IPv4 fallback.
    """
    trimmed = (url or "").strip()
    if not trimmed:
        return trimmed
    parsed = urlsplit(trimmed)
    if parsed.hostname not in {"localhost", "::1"}:
        return trimmed
    userinfo = ""
    if parsed.username is not None or parsed.password is not None:
        username = parsed.username or ""
        if parsed.password is not None:
            userinfo = f"{username}:{parsed.password}@"
        else:
            userinfo = f"{username}@"
    port = f":{parsed.port}" if parsed.port is not None else ""
    return urlunsplit(
        (parsed.scheme, f"{userinfo}127.0.0.1{port}", parsed.path, parsed.query, parsed.fragment),
    )


def normalize_http_url(url: str, field_label: str, *, allow_empty: bool = False) -> str:
    """Validate and normalize an HTTP(S) URL."""
    trimmed = (url or "").strip().rstrip("/")
    if not trimmed:
        if allow_empty:
            return ""
        raise GenesisAuthError(
            code="INVALID_CONFIG",
            message=f"{field_label}不能为空",
            hint=f"请填写有效的 http:// 或 https:// 地址作为{field_label}。",
            http_status=400,
        )
    parsed = urlsplit(trimmed)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise GenesisAuthError(
            code="INVALID_CONFIG",
            message=f"{field_label}格式无效",
            hint=f"请填写以 http:// 或 https:// 开头且不含内嵌凭据的有效地址（当前值：{trimmed}）。",
            http_status=400,
        )
    return trimmed


def _try_normalize_url(value: Any, *, allow_empty: bool = False) -> str | None:
    """Best-effort URL sanitizer for packaged/env configs; returns None if invalid."""
    if not isinstance(value, str):
        return None
    trimmed = value.strip().rstrip("/")
    if not trimmed:
        return "" if allow_empty else None
    parsed = urlsplit(trimmed)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None
    return trimmed


def get_genesis_auth_dir() -> Path:
    """Return system-state auth directory (<root>/auth/).

    Per repository rules, login state belongs to machine-scoped system state
    under <root>/auth/, never under <root>/profile/.
    """
    auth_dir = get_user_workspace_dir() / "auth"
    auth_dir.mkdir(parents=True, exist_ok=True)
    return auth_dir


def get_genesis_config_path() -> Path:
    """Return path to persisted Genesis Auth sparse overrides JSON."""
    return get_genesis_auth_dir() / "genesis_config.json"


def discover_packaged_env_path() -> Path | None:
    """Locate an optional read-only packaged environment profile (`genesis-env.json`)."""
    explicit = os.environ.get(GENESIS_ENV_CONFIG_PATH_ENV, "").strip()
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return candidate
        logger.warning("Configured %s does not exist: %s", GENESIS_ENV_CONFIG_PATH_ENV, explicit)
        return None

    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend(
            [
                exe_dir / GENESIS_ENV_CONFIG_FILENAME,
                exe_dir.parent / "app" / GENESIS_ENV_CONFIG_FILENAME,
                exe_dir.parent / GENESIS_ENV_CONFIG_FILENAME,
            ],
        )

    package_resources = Path(__file__).resolve().parents[1] / "resources" / GENESIS_ENV_CONFIG_FILENAME
    candidates.append(package_resources)

    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _load_packaged_env_raw() -> tuple[dict[str, Any], bool]:
    """Load and parse the optional packaged `genesis-env.json` file."""
    path = discover_packaged_env_path()
    if path is None:
        return {}, False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to parse packaged genesis-env.json, ignoring: %s", exc)
        return {}, False
    if not isinstance(raw, dict):
        logger.warning("Packaged genesis-env.json must be a JSON object, ignoring")
        return {}, False
    return raw, True


def _default_field_sources() -> dict[str, str]:
    return {key: "default" for key in _EDITABLE_CONFIG_FIELDS}


@dataclass
class GenesisAuthConfig:
    """Runtime configuration for Genesis AI OIDC authentication."""

    base_url: str = ""
    auth_issuer: str = DEFAULT_AUTH_ISSUER
    platform_base_url: str = DEFAULT_PLATFORM_BASE_URL
    assistant_web_url: str = DEFAULT_ASSISTANT_WEB_URL
    studio_web_url: str = DEFAULT_STUDIO_WEB_URL
    admin_web_url: str = DEFAULT_ADMIN_WEB_URL
    portal_web_url: str = DEFAULT_PORTAL_WEB_URL
    hub_base_url: str = ""
    client_id: str = DEFAULT_CLIENT_ID
    scopes: str = DEFAULT_SCOPES
    redirect_uri: str = ""
    http_timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS
    environment_name: str = ""
    deployment_mode: str = "standard"
    environment_fingerprint: str = ""
    config_locked: bool = False
    has_local_overrides: bool = False
    has_packaged_env: bool = False
    field_sources: dict[str, str] = field(default_factory=_default_field_sources)

    def to_public_dict(self, effective_redirect_uri: str = "") -> dict[str, Any]:
        """Serialize configuration for frontend display without leaking host paths."""
        sources = _default_field_sources()
        for key, value in self.field_sources.items():
            if key in sources and isinstance(value, str):
                sources[key] = value
        return {
            "base_url": self.base_url,
            "auth_issuer": self.auth_issuer,
            "platform_base_url": self.platform_base_url,
            "assistant_web_url": self.assistant_web_url,
            "studio_web_url": self.studio_web_url,
            "admin_web_url": self.admin_web_url,
            "portal_web_url": self.portal_web_url,
            "hub_base_url": self.hub_base_url,
            "client_id": self.client_id,
            "scopes": self.scopes,
            "redirect_uri": self.redirect_uri,
            "effective_redirect_uri": effective_redirect_uri or self.redirect_uri,
            "environment_name": self.environment_name,
            "deployment_mode": self.deployment_mode,
            "environment_fingerprint": self.environment_fingerprint,
            "config_locked": self.config_locked,
            "has_local_overrides": self.has_local_overrides,
            "has_packaged_env": self.has_packaged_env,
            "field_sources": sources,
        }


def normalize_client_id(client_id: str) -> str:
    """Resolve the renamed WorkPal client ID from saved or supplied configuration."""
    return DEFAULT_CLIENT_ID if client_id == _LEGACY_WORKPAL_CLIENT_ID else client_id


def _from_genesis_env(env: Any) -> GenesisAuthConfig:
    return GenesisAuthConfig(
        base_url=env.base_url,
        auth_issuer=env.endpoints.auth_issuer,
        platform_base_url=env.endpoints.platform_base_url,
        assistant_web_url=env.endpoints.assistant_web_url,
        studio_web_url=env.endpoints.studio_web_url,
        admin_web_url=env.endpoints.admin_web_url,
        portal_web_url=env.endpoints.portal_web_url,
        hub_base_url=env.endpoints.hub_base_url,
        client_id=env.client_id,
        scopes=env.scopes,
        redirect_uri=env.endpoints.redirect_uri,
        http_timeout_seconds=env.http_timeout_seconds,
        environment_name=env.environment_name,
        deployment_mode=env.deployment_mode,
        environment_fingerprint=env.environment_fingerprint,
        config_locked=env.config_locked,
        has_local_overrides=env.has_local_overrides,
        has_packaged_env=env.has_packaged_env,
        field_sources=dict(env.field_sources),
    )


def _invalidate_cross_env_caches() -> None:
    """Clear derived caches across Genesis modules after an environment switch."""
    from jiuwenswarm.genesis_env.bridge import apply_compat_env_to_process
    from jiuwenswarm.genesis_env.loader import reset_genesis_environment_cache

    reset_genesis_environment_cache()
    try:
        apply_compat_env_to_process()
    except Exception:  # noqa: BLE001
        logger.debug("Failed to re-apply compat env after environment switch", exc_info=True)
    for module_path, fn_name in (
        ("jiuwenswarm.genesis_models.catalog", "clear_genesis_models_cache"),
        ("jiuwenswarm.genesis_skills.client", "clear_genesis_skills_cache"),
        ("jiuwenswarm.genesis_workbench.platform_client", "clear_workbench_org_cache"),
    ):
        try:
            mod = __import__(module_path, fromlist=[fn_name])
            fn = getattr(mod, fn_name, None)
            if callable(fn):
                fn()
        except Exception:  # noqa: BLE001
            continue


def _resolve_base_config() -> GenesisAuthConfig:
    """Resolve layered defaults (excluding local overrides) via unified ``genesis_env``."""
    from jiuwenswarm.genesis_env.loader import resolve_genesis_environment

    env = resolve_genesis_environment(local_overrides={})
    env.require_valid()
    return _from_genesis_env(env)


def _read_local_overrides_unlocked(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to parse genesis_config.json, falling back to defaults: %s", exc)
        return {}
    if not isinstance(raw, dict):
        return {}
    return {key: val for key, val in raw.items() if key in _EDITABLE_CONFIG_FIELDS and isinstance(val, str)}


def _write_local_overrides_unlocked(path: Path, overrides: dict[str, str]) -> None:
    if not overrides:
        path.unlink(missing_ok=True)
        return
    payload = json.dumps(overrides, ensure_ascii=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="genesis_config_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _merge_config_with_overrides(base: GenesisAuthConfig, raw: dict[str, Any]) -> GenesisAuthConfig:
    if not raw:
        return base
    from jiuwenswarm.genesis_env.loader import resolve_genesis_environment

    env = resolve_genesis_environment(local_overrides=raw)
    env.require_valid()
    return _from_genesis_env(env)


def _assert_not_locked(base: GenesisAuthConfig) -> None:
    if base.config_locked:
        raise GenesisAuthError(
            code="CONFIG_LOCKED",
            message="当前环境配置已由管理员锁定，无法在客户端修改",
            hint="如需调整服务地址，请联系管理员或通过部署环境配置更新。",
            http_status=403,
            recoverable=False,
        )


def load_genesis_auth_config() -> GenesisAuthConfig:
    """Load Genesis Auth config merging defaults, packaged env, env vars, and sparse overrides."""
    base = _resolve_base_config()
    if base.config_locked:
        return base
    path = get_genesis_config_path()
    with _CONFIG_LOCK:
        raw = _read_local_overrides_unlocked(path)
    return _merge_config_with_overrides(base, raw)


def save_genesis_auth_config(updates: dict[str, Any]) -> GenesisAuthConfig:
    """Validate and sparsely persist updated Genesis Auth configuration overrides."""
    base = _resolve_base_config()
    _assert_not_locked(base)
    path = get_genesis_config_path()

    reset_raw = updates.get("reset_fields")
    reset_fields: set[str] = (
        {str(item).strip() for item in reset_raw if str(item).strip() in _EDITABLE_CONFIG_FIELDS}
        if isinstance(reset_raw, list)
        else set()
    )

    with _CONFIG_LOCK:
        existing_overrides = _read_local_overrides_unlocked(path)
        current = _merge_config_with_overrides(base, existing_overrides)

        def _effective_input(field_name: str) -> str:
            if field_name in reset_fields:
                return str(getattr(base, field_name))
            if field_name in updates and updates[field_name] is not None:
                return str(updates[field_name])
            return str(getattr(current, field_name))

        base_url_val = normalize_http_url(
            _effective_input("base_url"),
            "启元服务入口地址",
            allow_empty=True,
        )
        raw_auth_issuer = _effective_input("auth_issuer")
        if not raw_auth_issuer and base_url_val and "auth_issuer" not in updates:
            raw_auth_issuer = f"{base_url_val}/genesis-auth"
        validated: dict[str, str] = {
            "base_url": base_url_val,
            "auth_issuer": normalize_http_url(raw_auth_issuer, "认证服务地址"),
            "platform_base_url": normalize_http_url(
                _effective_input("platform_base_url"),
                "平台服务地址",
                allow_empty=True,
            ),
            "assistant_web_url": normalize_http_url(
                _effective_input("assistant_web_url"),
                "启元 Assistant 地址",
                allow_empty=True,
            ),
            "studio_web_url": normalize_http_url(
                _effective_input("studio_web_url"),
                "启元 Studio 地址",
                allow_empty=True,
            ),
            "admin_web_url": normalize_http_url(
                _effective_input("admin_web_url"),
                "启元 Admin 地址",
                allow_empty=True,
            ),
            "portal_web_url": normalize_http_url(
                _effective_input("portal_web_url"),
                "启元 Portal 门户地址",
                allow_empty=True,
            ),
        }

        client_id_raw = _effective_input("client_id").strip()
        if not client_id_raw:
            raise GenesisAuthError(
                code="INVALID_CONFIG",
                message="Client ID 不能为空",
                hint=f"请填写在启元认证中心登记的 OIDC 客户端 ID（如 {DEFAULT_CLIENT_ID}）。",
                http_status=400,
            )
        validated["client_id"] = normalize_client_id(client_id_raw)

        scopes_raw = " ".join(_effective_input("scopes").split())
        if "openid" not in scopes_raw.split():
            raise GenesisAuthError(
                code="INVALID_CONFIG",
                message="Scopes 必须包含 openid",
                hint="建议保持默认范围：openid profile offline_access",
                http_status=400,
            )
        validated["scopes"] = scopes_raw

        redirect_uri_raw = _effective_input("redirect_uri").strip()
        validated["redirect_uri"] = (
            normalize_http_url(redirect_uri_raw, "自定义回调地址", allow_empty=True)
            if redirect_uri_raw
            else ""
        )

        # Build sparse overrides: never pollute genesis_config.json with untouched default fields,
        # and automatically clear an override when reverted back to its base value.
        next_overrides: dict[str, str] = {
            key: val for key, val in existing_overrides.items() if key not in reset_fields
        }
        # When base_url changes to a new single-entry origin, clear stale local overrides on
        # derived endpoints that were not explicitly submitted in the same request so 1-field
        # switching immediately propagates to Auth, Platform, Hub, and Ecosystem URLs.
        if (
            "base_url" in updates
            and "base_url" not in reset_fields
            and validated["base_url"]
            and validated["base_url"] != current.base_url
        ):
            for derived_key in (
                "auth_issuer",
                "platform_base_url",
                "assistant_web_url",
                "studio_web_url",
                "admin_web_url",
                "portal_web_url",
            ):
                if derived_key not in updates:
                    next_overrides.pop(derived_key, None)
        for field_name in _EDITABLE_CONFIG_FIELDS:
            if field_name in reset_fields or field_name not in updates:
                continue
            new_val = validated[field_name]
            base_val = str(getattr(base, field_name))
            raw_submitted = str(updates[field_name]).strip() if updates[field_name] is not None else ""
            legacy_client_normalized = (
                field_name == "client_id" and raw_submitted == _LEGACY_WORKPAL_CLIENT_ID
            )
            if new_val != base_val or legacy_client_normalized:
                next_overrides[field_name] = new_val
            else:
                next_overrides.pop(field_name, None)

        prev_fingerprint = current.environment_fingerprint
        updated = _merge_config_with_overrides(base, next_overrides)
        _write_local_overrides_unlocked(path, next_overrides)
        if updated.environment_fingerprint != prev_fingerprint:
            _invalidate_cross_env_caches()
        else:
            from jiuwenswarm.genesis_env.loader import reset_genesis_environment_cache

            reset_genesis_environment_cache()
        return updated


def reset_genesis_auth_config() -> GenesisAuthConfig:
    """Clear all local configuration overrides and revert to packaged/env defaults."""
    base = _resolve_base_config()
    _assert_not_locked(base)
    path = get_genesis_config_path()
    with _CONFIG_LOCK:
        path.unlink(missing_ok=True)
    _invalidate_cross_env_caches()
    return base
