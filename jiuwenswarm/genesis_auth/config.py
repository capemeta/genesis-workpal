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
DEFAULT_CLIENT_ID = "genesis-workpal-native"
_LEGACY_WORKPAL_CLIENT_ID = "genesis-worker-native"
ASSIST_SCOPE = "platform.assist.use"
DEFAULT_SCOPES = (
    "openid profile offline_access platform.models.invoke "
    "platform.skills.read platform.assist.use"
)
DEFAULT_HTTP_TIMEOUT_SECONDS = 10.0

GENESIS_ENV_CONFIG_FILENAME = "genesis-env.json"
GENESIS_ENV_CONFIG_PATH_ENV = "GENESIS_ENV_CONFIG_PATH"

_EDITABLE_CONFIG_FIELDS: tuple[str, ...] = (
    "auth_issuer",
    "platform_base_url",
    "assistant_web_url",
    "studio_web_url",
    "admin_web_url",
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

    auth_issuer: str = DEFAULT_AUTH_ISSUER
    platform_base_url: str = DEFAULT_PLATFORM_BASE_URL
    assistant_web_url: str = DEFAULT_ASSISTANT_WEB_URL
    studio_web_url: str = DEFAULT_STUDIO_WEB_URL
    admin_web_url: str = DEFAULT_ADMIN_WEB_URL
    client_id: str = DEFAULT_CLIENT_ID
    scopes: str = DEFAULT_SCOPES
    redirect_uri: str = ""
    http_timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS
    environment_name: str = ""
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
            "auth_issuer": self.auth_issuer,
            "platform_base_url": self.platform_base_url,
            "assistant_web_url": self.assistant_web_url,
            "studio_web_url": self.studio_web_url,
            "admin_web_url": self.admin_web_url,
            "client_id": self.client_id,
            "scopes": self.scopes,
            "redirect_uri": self.redirect_uri,
            "effective_redirect_uri": effective_redirect_uri or self.redirect_uri,
            "environment_name": self.environment_name,
            "config_locked": self.config_locked,
            "has_local_overrides": self.has_local_overrides,
            "has_packaged_env": self.has_packaged_env,
            "field_sources": sources,
        }


def normalize_client_id(client_id: str) -> str:
    """Resolve the renamed WorkPal client ID from saved or supplied configuration."""
    return DEFAULT_CLIENT_ID if client_id == _LEGACY_WORKPAL_CLIENT_ID else client_id


def _resolve_base_config() -> GenesisAuthConfig:
    """Resolve layered defaults: code defaults -> packaged env -> environment variables."""
    sources = _default_field_sources()
    values: dict[str, str] = {
        "auth_issuer": DEFAULT_AUTH_ISSUER,
        "platform_base_url": DEFAULT_PLATFORM_BASE_URL,
        "assistant_web_url": DEFAULT_ASSISTANT_WEB_URL,
        "studio_web_url": DEFAULT_STUDIO_WEB_URL,
        "admin_web_url": DEFAULT_ADMIN_WEB_URL,
        "client_id": DEFAULT_CLIENT_ID,
        "scopes": DEFAULT_SCOPES,
        "redirect_uri": "",
    }
    timeout = DEFAULT_HTTP_TIMEOUT_SECONDS
    environment_name = ""
    config_locked = False

    # Layer 1: Packaged read-only environment profile (genesis-env.json).
    packaged, has_packaged_env = _load_packaged_env_raw()
    if has_packaged_env:
        if isinstance(packaged.get("environment_name"), str):
            environment_name = packaged["environment_name"].strip()

        packaged_lock = _parse_optional_bool(packaged.get("config_locked"))
        if packaged_lock is not None:
            config_locked = packaged_lock

        if "http_timeout_seconds" in packaged:
            try:
                parsed_timeout = float(packaged["http_timeout_seconds"])
                if 1.0 <= parsed_timeout <= 60.0:
                    timeout = parsed_timeout
            except (TypeError, ValueError):
                pass

        for url_key, allow_empty in (
            ("auth_issuer", False),
            ("platform_base_url", True),
            ("assistant_web_url", True),
            ("studio_web_url", True),
            ("admin_web_url", True),
            ("redirect_uri", True),
        ):
            if url_key in packaged:
                cleaned = _try_normalize_url(packaged[url_key], allow_empty=allow_empty)
                if cleaned is not None:
                    values[url_key] = cleaned
                    sources[url_key] = "packaged"
                else:
                    logger.warning("Ignoring invalid URL for '%s' in packaged genesis-env.json", url_key)

        if isinstance(packaged.get("client_id"), str) and packaged["client_id"].strip():
            values["client_id"] = normalize_client_id(packaged["client_id"].strip())
            sources["client_id"] = "packaged"

        if isinstance(packaged.get("scopes"), str):
            cleaned_scopes = " ".join(packaged["scopes"].split())
            if "openid" in cleaned_scopes.split():
                values["scopes"] = cleaned_scopes
                sources["scopes"] = "packaged"

    # Layer 2: Deployment environment variables (GENESIS_*).
    env_name_raw = os.environ.get("GENESIS_ENV_NAME", "").strip()
    if env_name_raw:
        environment_name = env_name_raw

    env_lock = _parse_optional_bool(os.environ.get("GENESIS_AUTH_CONFIG_LOCKED"))
    if env_lock is not None:
        config_locked = env_lock

    timeout_raw = os.environ.get("GENESIS_AUTH_HTTP_TIMEOUT", "").strip()
    if timeout_raw:
        try:
            parsed_timeout = float(timeout_raw)
            if 1.0 <= parsed_timeout <= 60.0:
                timeout = parsed_timeout
        except ValueError:
            pass

    for env_var, field_name, allow_empty in (
        ("GENESIS_AUTH_ISSUER", "auth_issuer", False),
        ("GENESIS_PLATFORM_BASE_URL", "platform_base_url", True),
        ("GENESIS_ASSISTANT_WEB_URL", "assistant_web_url", True),
        ("GENESIS_STUDIO_WEB_URL", "studio_web_url", True),
        ("GENESIS_ADMIN_WEB_URL", "admin_web_url", True),
        ("GENESIS_AUTH_REDIRECT_URI", "redirect_uri", True),
    ):
        raw_val = os.environ.get(env_var, "").strip()
        if raw_val:
            cleaned = _try_normalize_url(raw_val, allow_empty=allow_empty)
            if cleaned is not None:
                values[field_name] = cleaned
                sources[field_name] = "env"
            else:
                logger.warning("Ignoring invalid URL in environment variable %s", env_var)

    env_client_id = os.environ.get("GENESIS_AUTH_CLIENT_ID", "").strip()
    if env_client_id:
        values["client_id"] = normalize_client_id(env_client_id)
        sources["client_id"] = "env"

    env_scopes = " ".join(os.environ.get("GENESIS_AUTH_SCOPES", "").split())
    if env_scopes and "openid" in env_scopes.split():
        values["scopes"] = env_scopes
        sources["scopes"] = "env"

    return GenesisAuthConfig(
        auth_issuer=values["auth_issuer"],
        platform_base_url=values["platform_base_url"],
        assistant_web_url=values["assistant_web_url"],
        studio_web_url=values["studio_web_url"],
        admin_web_url=values["admin_web_url"],
        client_id=values["client_id"],
        scopes=values["scopes"],
        redirect_uri=values["redirect_uri"],
        http_timeout_seconds=timeout,
        environment_name=environment_name,
        config_locked=config_locked,
        has_local_overrides=False,
        has_packaged_env=has_packaged_env,
        field_sources=sources,
    )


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

    sources = dict(base.field_sources)
    values: dict[str, str] = {
        "auth_issuer": base.auth_issuer,
        "platform_base_url": base.platform_base_url,
        "assistant_web_url": base.assistant_web_url,
        "studio_web_url": base.studio_web_url,
        "admin_web_url": base.admin_web_url,
        "client_id": base.client_id,
        "scopes": base.scopes,
        "redirect_uri": base.redirect_uri,
    }
    applied_override = False

    for url_key, allow_empty in (
        ("auth_issuer", False),
        ("platform_base_url", True),
        ("assistant_web_url", True),
        ("studio_web_url", True),
        ("admin_web_url", True),
        ("redirect_uri", True),
    ):
        if url_key in raw and isinstance(raw[url_key], str):
            cleaned = _try_normalize_url(raw[url_key], allow_empty=allow_empty)
            if cleaned is not None:
                values[url_key] = cleaned
                sources[url_key] = "override"
                applied_override = True

    if "client_id" in raw and isinstance(raw["client_id"], str):
        cleaned_client = raw["client_id"].strip()
        if cleaned_client:
            values["client_id"] = normalize_client_id(cleaned_client)
            sources["client_id"] = "override"
            applied_override = True

    if "scopes" in raw and isinstance(raw["scopes"], str):
        cleaned_scopes = " ".join(raw["scopes"].split())
        if cleaned_scopes and "openid" in cleaned_scopes.split():
            values["scopes"] = cleaned_scopes
            sources["scopes"] = "override"
            applied_override = True

    return GenesisAuthConfig(
        auth_issuer=values["auth_issuer"],
        platform_base_url=values["platform_base_url"],
        assistant_web_url=values["assistant_web_url"],
        studio_web_url=values["studio_web_url"],
        admin_web_url=values["admin_web_url"],
        client_id=values["client_id"],
        scopes=values["scopes"],
        redirect_uri=values["redirect_uri"],
        http_timeout_seconds=base.http_timeout_seconds,
        environment_name=base.environment_name,
        config_locked=base.config_locked,
        has_local_overrides=applied_override,
        has_packaged_env=base.has_packaged_env,
        field_sources=sources,
    )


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

        validated: dict[str, str] = {
            "auth_issuer": normalize_http_url(_effective_input("auth_issuer"), "认证服务地址"),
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

        _write_local_overrides_unlocked(path, next_overrides)
        return _merge_config_with_overrides(base, next_overrides)


def reset_genesis_auth_config() -> GenesisAuthConfig:
    """Clear all local configuration overrides and revert to packaged/env defaults."""
    base = _resolve_base_config()
    _assert_not_locked(base)
    path = get_genesis_config_path()
    with _CONFIG_LOCK:
        path.unlink(missing_ok=True)
    return base
