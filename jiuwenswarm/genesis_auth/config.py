"""Configuration management for Genesis AI OIDC authentication."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from dataclasses import asdict, dataclass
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
DEFAULT_CLIENT_ID = "genesis-workpal-native"
_LEGACY_WORKPAL_CLIENT_ID = "genesis-worker-native"
ASSIST_SCOPE = "platform.assist.use"
DEFAULT_SCOPES = (
    "openid profile offline_access platform.models.invoke "
    "platform.skills.read platform.assist.use"
)
DEFAULT_HTTP_TIMEOUT_SECONDS = 10.0


def has_assist_scope(scopes: str | None) -> bool:
    """Return True if the space-delimited OAuth scope string includes platform.assist.use."""
    return ASSIST_SCOPE in str(scopes or "").split()

_CONFIG_LOCK = threading.Lock()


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
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise GenesisAuthError(
            code="INVALID_CONFIG",
            message=f"{field_label}格式无效",
            hint=f"请填写以 http:// 或 https:// 开头的有效地址（当前值：{trimmed}）。",
            http_status=400,
        )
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
    """Return path to persisted Genesis Auth settings JSON."""
    return get_genesis_auth_dir() / "genesis_config.json"


@dataclass
class GenesisAuthConfig:
    """Runtime configuration for Genesis AI OIDC authentication."""

    auth_issuer: str = DEFAULT_AUTH_ISSUER
    platform_base_url: str = DEFAULT_PLATFORM_BASE_URL
    assistant_web_url: str = DEFAULT_ASSISTANT_WEB_URL
    studio_web_url: str = DEFAULT_STUDIO_WEB_URL
    client_id: str = DEFAULT_CLIENT_ID
    scopes: str = DEFAULT_SCOPES
    redirect_uri: str = ""
    http_timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS

    def to_public_dict(self, effective_redirect_uri: str = "") -> dict[str, Any]:
        """Serialize configuration for frontend display."""
        return {
            "auth_issuer": self.auth_issuer,
            "platform_base_url": self.platform_base_url,
            "assistant_web_url": self.assistant_web_url,
            "studio_web_url": self.studio_web_url,
            "client_id": self.client_id,
            "scopes": self.scopes,
            "redirect_uri": self.redirect_uri,
            "effective_redirect_uri": effective_redirect_uri or self.redirect_uri,
        }


def normalize_client_id(client_id: str) -> str:
    """Resolve the renamed WorkPal client ID from saved or supplied configuration."""
    return DEFAULT_CLIENT_ID if client_id == _LEGACY_WORKPAL_CLIENT_ID else client_id


def _env_defaults() -> GenesisAuthConfig:
    """Build default config from environment variables."""
    timeout_raw = os.environ.get("GENESIS_AUTH_HTTP_TIMEOUT", "").strip()
    timeout = DEFAULT_HTTP_TIMEOUT_SECONDS
    if timeout_raw:
        try:
            parsed_timeout = float(timeout_raw)
            if 1.0 <= parsed_timeout <= 60.0:
                timeout = parsed_timeout
        except ValueError:
            pass
    return GenesisAuthConfig(
        auth_issuer=(os.environ.get("GENESIS_AUTH_ISSUER") or DEFAULT_AUTH_ISSUER).strip().rstrip("/"),
        platform_base_url=(
            os.environ.get("GENESIS_PLATFORM_BASE_URL") or DEFAULT_PLATFORM_BASE_URL
        ).strip().rstrip("/"),
        assistant_web_url=(
            os.environ.get("GENESIS_ASSISTANT_WEB_URL") or DEFAULT_ASSISTANT_WEB_URL
        ).strip().rstrip("/"),
        studio_web_url=(
            os.environ.get("GENESIS_STUDIO_WEB_URL") or DEFAULT_STUDIO_WEB_URL
        ).strip().rstrip("/"),
        client_id=normalize_client_id((os.environ.get("GENESIS_AUTH_CLIENT_ID") or DEFAULT_CLIENT_ID).strip()),
        scopes=(os.environ.get("GENESIS_AUTH_SCOPES") or DEFAULT_SCOPES).strip(),
        redirect_uri=(os.environ.get("GENESIS_AUTH_REDIRECT_URI") or "").strip(),
        http_timeout_seconds=timeout,
    )


def load_genesis_auth_config() -> GenesisAuthConfig:
    """Load Genesis Auth config merging env defaults with persisted overrides."""
    base = _env_defaults()
    path = get_genesis_config_path()
    with _CONFIG_LOCK:
        if not path.exists():
            return base
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Failed to parse genesis_config.json, falling back to defaults: %s", exc)
            return base
    if not isinstance(raw, dict):
        return base

    def _pick_str(key: str, fallback: str) -> str:
        val = raw.get(key)
        if isinstance(val, str):
            return val.strip()
        return fallback

    return GenesisAuthConfig(
        auth_issuer=_pick_str("auth_issuer", base.auth_issuer).rstrip("/") or base.auth_issuer,
        platform_base_url=_pick_str("platform_base_url", base.platform_base_url).rstrip("/"),
        assistant_web_url=_pick_str("assistant_web_url", base.assistant_web_url).rstrip("/"),
        studio_web_url=_pick_str("studio_web_url", base.studio_web_url).rstrip("/"),
        client_id=normalize_client_id(_pick_str("client_id", base.client_id) or base.client_id),
        scopes=_pick_str("scopes", base.scopes) or base.scopes,
        redirect_uri=_pick_str("redirect_uri", base.redirect_uri),
        http_timeout_seconds=base.http_timeout_seconds,
    )


def save_genesis_auth_config(updates: dict[str, Any]) -> GenesisAuthConfig:
    """Validate and persist updated Genesis Auth configuration."""
    current = load_genesis_auth_config()
    auth_issuer = normalize_http_url(
        str(updates.get("auth_issuer", current.auth_issuer)),
        "认证服务地址",
    )
    platform_base_url = normalize_http_url(
        str(updates.get("platform_base_url", current.platform_base_url)),
        "平台服务地址",
        allow_empty=True,
    )
    assistant_web_url = normalize_http_url(
        str(updates.get("assistant_web_url", current.assistant_web_url)),
        "启元 Assistant 地址",
        allow_empty=True,
    )
    studio_web_url = normalize_http_url(
        str(updates.get("studio_web_url", current.studio_web_url)),
        "启元 Studio 地址",
        allow_empty=True,
    )
    client_id = str(updates.get("client_id", current.client_id)).strip()
    if not client_id:
        raise GenesisAuthError(
            code="INVALID_CONFIG",
            message="Client ID 不能为空",
            hint=f"请填写在启元认证中心登记的 OIDC 客户端 ID（如 {DEFAULT_CLIENT_ID}）。",
            http_status=400,
        )
    scopes = " ".join(str(updates.get("scopes", current.scopes)).split())
    if "openid" not in scopes.split():
        raise GenesisAuthError(
            code="INVALID_CONFIG",
            message="Scopes 必须包含 openid",
            hint="建议保持默认范围：openid profile offline_access",
            http_status=400,
        )
    redirect_uri_raw = str(updates.get("redirect_uri", current.redirect_uri)).strip()
    redirect_uri = ""
    if redirect_uri_raw:
        redirect_uri = normalize_http_url(redirect_uri_raw, "自定义回调地址", allow_empty=True)

    updated = GenesisAuthConfig(
        auth_issuer=auth_issuer,
        platform_base_url=platform_base_url,
        assistant_web_url=assistant_web_url,
        studio_web_url=studio_web_url,
        client_id=normalize_client_id(client_id),
        scopes=scopes,
        redirect_uri=redirect_uri,
        http_timeout_seconds=current.http_timeout_seconds,
    )
    path = get_genesis_config_path()
    payload = json.dumps(asdict(updated), ensure_ascii=False, indent=2)
    with _CONFIG_LOCK:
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
    return updated
