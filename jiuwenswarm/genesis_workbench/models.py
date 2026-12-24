"""Data models and strict contract validators for genesis_workbench."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from jiuwenswarm.genesis_workbench.errors import WorkbenchError

MAX_DOCK_ITEMS = 5
MAX_NAME_LEN = 64
MAX_SHORT_NAME_LEN = 6
MAX_DESC_LEN = 240
MAX_GROUP_LEN = 32
MAX_URL_LEN = 2048
MAX_PERSONAL_APPS = 200
MAX_ICON_UPLOAD_BYTES = 256 * 1024

VALID_ICON_TYPES = {"text", "glyph", "image", "favicon"}
VALID_OPEN_MODES = {"embedded", "external"}
VALID_AUTH_MODES = {"none", "oidc_sso", "gateway_ticket"}
VALID_SOURCES = {"org", "personal"}

DEFAULT_ICON_COLOR = "#2563EB"
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
_SCHEME_PREFIX_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_HOST_PORT_RE = re.compile(r"^[a-zA-Z0-9.-]+:\d+(?:/.*)?$")


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp."""
    return datetime.now(timezone.utc).isoformat()


def normalize_http_url(raw: str) -> str:
    """Validate and normalize an http(s) URL, rejecting dangerous schemes and embedded creds."""
    text = (raw or "").strip()
    if not text:
        raise WorkbenchError(400, "INVALID_URL", "应用网址不能为空")
    if len(text) > MAX_URL_LEN:
        raise WorkbenchError(400, "INVALID_URL", "应用网址长度超出限制")
    scheme_match = _SCHEME_PREFIX_RE.match(text)
    if scheme_match and not _HOST_PORT_RE.match(text):
        scheme_name = scheme_match.group(1).lower()
        if scheme_name not in {"http", "https"} or not text.lower().startswith(f"{scheme_name}://"):
            raise WorkbenchError(400, "INVALID_URL", "仅支持 http:// 或 https:// 协议的网址")
    elif "://" not in text:
        text = f"https://{text}"
    parsed = urlparse(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise WorkbenchError(400, "INVALID_URL", "仅支持 http:// 或 https:// 协议的网址")
    if not parsed.hostname or any(ch.isspace() for ch in parsed.hostname):
        raise WorkbenchError(400, "INVALID_URL", "应用网址缺少有效主机名")
    if parsed.username or parsed.password:
        raise WorkbenchError(400, "INVALID_URL", "应用网址不允许内嵌用户名或密码")
    return text


def normalize_color(raw: str | None) -> str:
    """Validate a 6-digit hex color or fall back to brand blue."""
    text = (raw or "").strip()
    if _HEX_COLOR_RE.match(text):
        return text.upper()
    return DEFAULT_ICON_COLOR


def normalize_icon_filename(raw: str) -> str:
    """Ensure uploaded icon filenames cannot traverse directories."""
    name = (raw or "").strip()
    if not _SAFE_FILENAME_RE.match(name) or ".." in name or "/" in name or "\\" in name:
        raise WorkbenchError(400, "INVALID_ICON", "图标文件名不合法")
    return name


@dataclass
class WorkbenchIcon:
    """Unified visual icon representation for both org and personal apps."""

    type: str = "text"  # text | glyph | image | favicon
    value: str = ""
    color: str = DEFAULT_ICON_COLOR

    @classmethod
    def from_dict(cls, data: Any, fallback_name: str = "") -> WorkbenchIcon:
        if not isinstance(data, dict):
            short = (fallback_name or "AP").strip()[:2] or "AP"
            return cls(type="text", value=short, color=DEFAULT_ICON_COLOR)
        icon_type = str(data.get("type") or "text").strip().lower()
        if icon_type not in VALID_ICON_TYPES:
            icon_type = "text"
        value = str(data.get("value") or "").strip()
        if icon_type == "text":
            value = (value or (fallback_name or "AP").strip()[:2] or "AP")[:MAX_SHORT_NAME_LEN]
        elif icon_type == "glyph":
            value = value[:8] or "🌐"
        elif icon_type == "image":
            if value:
                value = normalize_icon_filename(value)
        elif icon_type == "favicon":
            if value:
                parsed = urlparse(value)
                if (parsed.scheme or "").lower() not in {"http", "https"} or not parsed.hostname:
                    icon_type = "text"
                    value = (fallback_name or "AP").strip()[:2] or "AP"
        return cls(
            type=icon_type,
            value=value,
            color=normalize_color(data.get("color")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "value": self.value,
            "color": self.color,
        }


@dataclass
class WorkbenchApp:
    """Canonical representation of an organization or personal web system."""

    app_id: str
    name: str
    url: str
    source: str = "personal"  # org | personal
    short_name: str = ""
    description: str = ""
    group: str = "个人常用"
    open_mode: str = "embedded"  # embedded | external
    allow_user_open_mode_override: bool = True
    auth_mode: str = "none"  # none | oidc_sso | gateway_ticket
    sso_launch_url: str | None = None
    icon: WorkbenchIcon = field(default_factory=WorkbenchIcon)
    default_agent_id: str | None = None
    recommended_skill_slugs: list[str] = field(default_factory=list)
    recommended_kb_ids: list[str] = field(default_factory=list)
    badge_count: int | None = None
    badge_text: str | None = None
    default_recommended_favorite: bool = False
    default_recommended_dock: bool = False
    sort_order: int = 100
    app_instance_id: str | None = None
    app_key: str | None = None
    scenes: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, forced_source: str | None = None) -> WorkbenchApp:
        if not isinstance(data, dict):
            raise WorkbenchError(400, "INVALID_APP", "应用配置格式无效")
        app_id = str(data.get("app_id") or "").strip()
        if not app_id:
            raise WorkbenchError(400, "INVALID_APP", "应用 ID 不能为空")
        name = str(data.get("name") or "").strip()
        if not name:
            raise WorkbenchError(400, "INVALID_NAME", "应用名称不能为空")
        if len(name) > MAX_NAME_LEN:
            raise WorkbenchError(400, "INVALID_NAME", f"应用名称不能超过 {MAX_NAME_LEN} 个字符")
        url = normalize_http_url(str(data.get("url") or ""))
        source = forced_source or str(data.get("source") or "personal").strip().lower()
        if source not in VALID_SOURCES:
            source = "personal"
        short_name = str(data.get("short_name") or name[:2]).strip()[:MAX_SHORT_NAME_LEN] or name[:2]
        description = str(data.get("description") or "").strip()[:MAX_DESC_LEN]
        group = str(data.get("group") or ("企业系统" if source == "org" else "个人常用")).strip()[:MAX_GROUP_LEN]
        open_mode = str(data.get("open_mode") or "embedded").strip().lower()
        if open_mode not in VALID_OPEN_MODES:
            open_mode = "embedded"
        auth_mode = str(data.get("auth_mode") or "none").strip().lower()
        if auth_mode not in VALID_AUTH_MODES:
            auth_mode = "none"
        raw_sso_launch = data.get("sso_launch_url")
        sso_launch_url = normalize_http_url(str(raw_sso_launch)) if raw_sso_launch else None
        raw_agent = data.get("default_agent_id")
        default_agent_id = str(raw_agent).strip() if isinstance(raw_agent, str) and raw_agent.strip() else None

        icon_data = data.get("icon")
        if icon_data is None and data.get("icon_url"):
            icon_data = {
                "type": "favicon",
                "value": str(data.get("icon_url")),
                "color": data.get("icon_color") or DEFAULT_ICON_COLOR,
            }
        icon = WorkbenchIcon.from_dict(icon_data, fallback_name=short_name)

        skills = [
            str(item).strip()
            for item in (data.get("recommended_skill_slugs") or [])
            if isinstance(item, str) and item.strip()
        ]
        kbs = [
            str(item).strip()
            for item in (data.get("recommended_kb_ids") or [])
            if isinstance(item, str) and item.strip()
        ]
        raw_badge = data.get("badge_count")
        badge_count = int(raw_badge) if isinstance(raw_badge, int) and raw_badge >= 0 else None
        raw_badge_text = data.get("badge_text")
        badge_text = str(raw_badge_text).strip()[:16] if isinstance(raw_badge_text, str) and raw_badge_text.strip() else None
        raw_order = data.get("sort_order")
        sort_order = int(raw_order) if isinstance(raw_order, int) else 100
        raw_instance_id = data.get("app_instance_id")
        if isinstance(raw_instance_id, str) and raw_instance_id.strip():
            app_instance_id: str | None = raw_instance_id.strip()
        elif source == "personal":
            app_instance_id = f"local:{app_id}"
        else:
            app_instance_id = None
        raw_app_key = data.get("app_key")
        app_key = str(raw_app_key).strip() if isinstance(raw_app_key, str) and raw_app_key.strip() else None
        raw_scenes = data.get("scenes")
        scenes = [dict(s) for s in raw_scenes if isinstance(s, dict)] if isinstance(raw_scenes, list) else []

        return cls(
            app_id=app_id,
            name=name,
            url=url,
            source=source,
            short_name=short_name,
            description=description,
            group=group,
            open_mode=open_mode,
            allow_user_open_mode_override=bool(data.get("allow_user_open_mode_override", True)),
            auth_mode=auth_mode,
            sso_launch_url=sso_launch_url,
            icon=icon,
            default_agent_id=default_agent_id,
            recommended_skill_slugs=skills,
            recommended_kb_ids=kbs,
            badge_count=badge_count,
            badge_text=badge_text,
            default_recommended_favorite=bool(data.get("default_recommended_favorite", False)),
            default_recommended_dock=bool(data.get("default_recommended_dock", False)),
            sort_order=sort_order,
            app_instance_id=app_instance_id,
            app_key=app_key,
            scenes=scenes,
            created_at=str(data.get("created_at") or utc_now_iso()),
            updated_at=str(data.get("updated_at") or utc_now_iso()),
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "app_id": self.app_id,
            "name": self.name,
            "short_name": self.short_name,
            "description": self.description,
            "url": self.url,
            "group": self.group,
            "source": self.source,
            "open_mode": self.open_mode,
            "allow_user_open_mode_override": self.allow_user_open_mode_override,
            "auth_mode": self.auth_mode,
            "sso_launch_url": self.sso_launch_url,
            "icon": self.icon.to_dict(),
            "default_agent_id": self.default_agent_id,
            "recommended_skill_slugs": list(self.recommended_skill_slugs),
            "recommended_kb_ids": list(self.recommended_kb_ids),
            "badge_count": self.badge_count,
            "badge_text": self.badge_text,
            "default_recommended_favorite": self.default_recommended_favorite,
            "default_recommended_dock": self.default_recommended_dock,
            "sort_order": self.sort_order,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.app_instance_id is not None:
            payload["app_instance_id"] = self.app_instance_id
        if self.app_key is not None:
            payload["app_key"] = self.app_key
        if self.scenes:
            payload["scenes"] = [dict(scene) for scene in self.scenes]
        return payload


@dataclass
class AppUserOverride:
    """User-local overrides for an organization-managed application."""

    open_mode: str | None = None
    default_agent_id: str | None = None
    custom_icon: WorkbenchIcon | None = None
    hidden: bool = False

    @classmethod
    def from_dict(cls, data: Any) -> AppUserOverride:
        if not isinstance(data, dict):
            return cls()
        raw_mode = data.get("open_mode")
        open_mode = str(raw_mode).strip().lower() if isinstance(raw_mode, str) else None
        if open_mode not in VALID_OPEN_MODES:
            open_mode = None
        raw_agent = data.get("default_agent_id")
        default_agent_id = str(raw_agent).strip() if isinstance(raw_agent, str) and raw_agent.strip() else None
        raw_icon = data.get("custom_icon")
        custom_icon = WorkbenchIcon.from_dict(raw_icon) if isinstance(raw_icon, dict) else None
        return cls(
            open_mode=open_mode,
            default_agent_id=default_agent_id,
            custom_icon=custom_icon,
            hidden=bool(data.get("hidden", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "open_mode": self.open_mode,
            "default_agent_id": self.default_agent_id,
            "custom_icon": self.custom_icon.to_dict() if self.custom_icon else None,
            "hidden": self.hidden,
        }


@dataclass
class WorkbenchPreferences:
    """User layout and quick-launch preferences (favorites and left rail dock are decoupled)."""

    favorite_ids: list[str] = field(default_factory=list)
    dock_ids: list[str] = field(default_factory=list)
    org_overrides: dict[str, AppUserOverride] = field(default_factory=dict)
    updated_at: str = field(default_factory=utc_now_iso)

    @classmethod
    def from_dict(cls, data: Any, *, strict_dock_limit: bool = False) -> WorkbenchPreferences:
        if not isinstance(data, dict):
            return cls()
        fav_ids = _dedupe_str_list(data.get("favorite_ids"))
        dock_ids = _dedupe_str_list(data.get("dock_ids"))
        if strict_dock_limit and len(dock_ids) > MAX_DOCK_ITEMS:
            raise WorkbenchError(
                400,
                "DOCK_LIMIT_EXCEEDED",
                f"左侧常用最多固定 {MAX_DOCK_ITEMS} 个应用",
                detail={"max_dock_items": MAX_DOCK_ITEMS},
            )
        dock_ids = dock_ids[:MAX_DOCK_ITEMS]
        raw_overrides = data.get("org_overrides")
        overrides: dict[str, AppUserOverride] = {}
        if isinstance(raw_overrides, dict):
            for key, value in raw_overrides.items():
                app_id = str(key).strip()
                if app_id:
                    overrides[app_id] = AppUserOverride.from_dict(value)
        return cls(
            favorite_ids=fav_ids,
            dock_ids=dock_ids,
            org_overrides=overrides,
            updated_at=str(data.get("updated_at") or utc_now_iso()),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "favorite_ids": list(self.favorite_ids),
            "dock_ids": list(self.dock_ids),
            "org_overrides": {k: v.to_dict() for k, v in self.org_overrides.items()},
            "updated_at": self.updated_at,
        }


def _dedupe_str_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result
