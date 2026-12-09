"""Local persistence store for personal workbench apps, preferences, custom icons, and bookmarks."""

from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import threading
import uuid
from html import unescape
from pathlib import Path
from typing import Any

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import (
    DEFAULT_ICON_COLOR,
    MAX_DOCK_ITEMS,
    MAX_ICON_UPLOAD_BYTES,
    MAX_PERSONAL_APPS,
    WorkbenchApp,
    WorkbenchIcon,
    WorkbenchPreferences,
    normalize_http_url,
    normalize_icon_filename,
    utc_now_iso,
)

_ALLOWED_IMAGE_MIMES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
    "image/svg+xml": ".svg",
}
_EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".svg": "image/svg+xml",
}
_SVG_DANGEROUS_RE = re.compile(
    r"(<script\b|javascript:|on[a-z]+\s*=|<foreignObject\b|<iframe\b|<object\b|<embed\b)",
    re.IGNORECASE,
)
_BOOKMARK_A_RE = re.compile(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
_BOOKMARK_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix="workbench_", suffix=".tmp", dir=str(path.parent))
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


def _sanitize_svg_bytes(raw: bytes) -> bytes:
    """Reject SVG uploads containing scripts, event handlers, or embedded active content."""
    text = raw.decode("utf-8", errors="replace")
    if "<svg" not in text.lower():
        raise WorkbenchError(400, "INVALID_ICON", "无效的 SVG 图标文件")
    if _SVG_DANGEROUS_RE.search(text):
        raise WorkbenchError(400, "UNSAFE_SVG", "出于安全限制，SVG 图标不允许包含脚本或事件处理器")
    return raw


class WorkbenchStore:
    """Thread-safe JSON + asset store rooted under <workspace_root>/workbench."""

    def __init__(self, base_dir: Path | None = None) -> None:
        self._base_dir = base_dir
        self._lock = threading.RLock()

    @property
    def root_dir(self) -> Path:
        root = self._base_dir if self._base_dir is not None else (get_workspace_root_dir() / "workbench")
        root.mkdir(parents=True, exist_ok=True)
        return root

    @property
    def personal_apps_path(self) -> Path:
        return self.root_dir / "personal_apps.json"

    @property
    def preferences_path(self) -> Path:
        return self.root_dir / "user_prefs.json"

    @property
    def icons_dir(self) -> Path:
        icons = self.root_dir / "icons"
        icons.mkdir(parents=True, exist_ok=True)
        return icons

    def list_personal_apps(self) -> list[WorkbenchApp]:
        """Load all locally saved personal applications."""
        with self._lock:
            return self._load_personal_apps_unlocked()

    def _load_personal_apps_unlocked(self) -> list[WorkbenchApp]:
        path = self.personal_apps_path
        if not path.exists():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        items = raw.get("apps") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            return []
        apps: list[WorkbenchApp] = []
        for entry in items:
            try:
                apps.append(WorkbenchApp.from_dict(entry, forced_source="personal"))
            except WorkbenchError:
                continue
        return apps

    def _save_personal_apps_unlocked(self, apps: list[WorkbenchApp]) -> None:
        _atomic_write_json(
            self.personal_apps_path,
            {
                "version": 1,
                "updated_at": utc_now_iso(),
                "apps": [app.to_dict() for app in apps],
            },
        )

    def create_personal_app(self, payload: dict[str, Any]) -> WorkbenchApp:
        """Create and persist a new personal workbench web app."""
        with self._lock:
            apps = self._load_personal_apps_unlocked()
            if len(apps) >= MAX_PERSONAL_APPS:
                raise WorkbenchError(
                    400,
                    "PERSONAL_APP_LIMIT",
                    f"个人应用数量已达上限（{MAX_PERSONAL_APPS} 个）",
                )
            app_id = f"personal-{uuid.uuid4().hex[:12]}"
            now = utc_now_iso()
            merged = dict(payload)
            merged["app_id"] = app_id
            merged["source"] = "personal"
            merged["created_at"] = now
            merged["updated_at"] = now
            app = WorkbenchApp.from_dict(merged, forced_source="personal")

            # Validate dock capacity BEFORE persisting personal_apps.json to avoid partial/ghost writes.
            want_fav = bool(payload.get("add_to_favorites"))
            want_dock = bool(payload.get("pin_to_dock"))
            prefs = self._load_preferences_unlocked() if (want_fav or want_dock) else None
            if prefs is not None and want_dock and app.app_id not in prefs.dock_ids:
                if len(prefs.dock_ids) >= MAX_DOCK_ITEMS:
                    raise WorkbenchError(
                        400,
                        "DOCK_LIMIT_EXCEEDED",
                        f"左侧常用最多固定 {MAX_DOCK_ITEMS} 个应用",
                        detail={"max_dock_items": MAX_DOCK_ITEMS},
                    )

            apps.append(app)
            self._save_personal_apps_unlocked(apps)

            if prefs is not None:
                if want_fav and app.app_id not in prefs.favorite_ids:
                    prefs.favorite_ids.append(app.app_id)
                if want_dock and app.app_id not in prefs.dock_ids:
                    prefs.dock_ids.append(app.app_id)
                prefs.updated_at = utc_now_iso()
                self._save_preferences_unlocked(prefs)
            return app

    def update_personal_app(self, app_id: str, payload: dict[str, Any]) -> WorkbenchApp:
        """Update an existing personal workbench application."""
        with self._lock:
            apps = self._load_personal_apps_unlocked()
            idx = next((i for i, item in enumerate(apps) if item.app_id == app_id), None)
            if idx is None:
                raise WorkbenchError(404, "APP_NOT_FOUND", "未找到对应的个人应用")
            existing = apps[idx].to_dict()
            merged = dict(existing)
            for key in (
                "name",
                "short_name",
                "description",
                "url",
                "group",
                "open_mode",
                "icon",
                "default_agent_id",
                "sort_order",
            ):
                if key in payload:
                    merged[key] = payload[key]
            merged["app_id"] = app_id
            merged["source"] = "personal"
            merged["created_at"] = existing["created_at"]
            merged["updated_at"] = utc_now_iso()
            updated = WorkbenchApp.from_dict(merged, forced_source="personal")
            apps[idx] = updated
            self._save_personal_apps_unlocked(apps)
            return updated

    def delete_personal_app(self, app_id: str) -> bool:
        """Delete a personal app and scrub dangling favorite/dock references."""
        with self._lock:
            apps = self._load_personal_apps_unlocked()
            remaining = [item for item in apps if item.app_id != app_id]
            if len(remaining) == len(apps):
                raise WorkbenchError(404, "APP_NOT_FOUND", "未找到对应的个人应用")
            self._save_personal_apps_unlocked(remaining)
            prefs = self._load_preferences_unlocked()
            changed = False
            if app_id in prefs.favorite_ids:
                prefs.favorite_ids = [item for item in prefs.favorite_ids if item != app_id]
                changed = True
            if app_id in prefs.dock_ids:
                prefs.dock_ids = [item for item in prefs.dock_ids if item != app_id]
                changed = True
            if changed:
                prefs.updated_at = utc_now_iso()
                self._save_preferences_unlocked(prefs)
            return True

    def get_preferences(self) -> WorkbenchPreferences:
        """Read current user preferences."""
        with self._lock:
            return self._load_preferences_unlocked()

    def _load_preferences_unlocked(self) -> WorkbenchPreferences:
        path = self.preferences_path
        if not path.exists():
            return WorkbenchPreferences()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return WorkbenchPreferences()
        return WorkbenchPreferences.from_dict(raw, strict_dock_limit=False)

    def _save_preferences_unlocked(self, prefs: WorkbenchPreferences) -> None:
        _atomic_write_json(self.preferences_path, prefs.to_dict())

    def update_preferences(self, payload: dict[str, Any]) -> WorkbenchPreferences:
        """Merge and persist user preferences, enforcing MAX_DOCK_ITEMS."""
        with self._lock:
            current = self._load_preferences_unlocked().to_dict()
            merged = dict(current)
            for key in ("favorite_ids", "dock_ids", "org_overrides"):
                if key in payload:
                    merged[key] = payload[key]
            merged["updated_at"] = utc_now_iso()
            prefs = WorkbenchPreferences.from_dict(merged, strict_dock_limit=True)
            self._save_preferences_unlocked(prefs)
            return prefs

    def save_uploaded_icon(self, data_base64: str, mime_type: str) -> dict[str, Any]:
        """Decode, validate, sanitize, and persist a custom app icon file."""
        clean_mime = (mime_type or "").split(";", 1)[0].strip().lower()
        ext = _ALLOWED_IMAGE_MIMES.get(clean_mime)
        if not ext:
            raise WorkbenchError(400, "UNSUPPORTED_ICON_TYPE", "仅支持 PNG、JPG、WebP、GIF、ICO 或 SVG 格式图标")
        encoded = (data_base64 or "").strip()
        if "," in encoded and encoded.lower().startswith("data:"):
            encoded = encoded.split(",", 1)[1]
        try:
            raw = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise WorkbenchError(400, "INVALID_ICON_DATA", "图标内容不是有效的 Base64 数据") from exc
        if not raw or len(raw) > MAX_ICON_UPLOAD_BYTES:
            raise WorkbenchError(400, "ICON_TOO_LARGE", "自定义图标体积不能超过 256KB")
        if ext == ".svg":
            raw = _sanitize_svg_bytes(raw)
        filename = f"icon-{uuid.uuid4().hex[:16]}{ext}"
        target = self.icons_dir / filename
        target.write_bytes(raw)
        return {
            "filename": filename,
            "mime_type": clean_mime,
            "size": len(raw),
            "url": f"/api/genesis/workbench/icons/{filename}",
        }

    def resolve_icon_file(self, filename: str) -> tuple[Path, str]:
        """Resolve a safe local icon file path and MIME type."""
        clean = normalize_icon_filename(filename)
        icons_root = self.icons_dir.resolve()
        candidate = (icons_root / clean).resolve()
        if candidate.parent != icons_root or not candidate.is_file():
            raise WorkbenchError(404, "ICON_NOT_FOUND", "图标文件不存在")
        mime = _EXT_TO_MIME.get(candidate.suffix.lower(), "application/octet-stream")
        return candidate, mime

    def import_bookmarks_html(self, html_content: str, *, default_group: str = "导入书签") -> dict[str, Any]:
        """Parse standard Chrome/Edge Netscape bookmarks HTML into personal apps (deduped by URL)."""
        text = (html_content or "").strip()
        if not text:
            raise WorkbenchError(400, "EMPTY_BOOKMARKS", "书签文件内容为空")
        if len(text.encode("utf-8")) > 4 * 1024 * 1024:
            raise WorkbenchError(413, "BOOKMARKS_TOO_LARGE", "书签文件不能超过 4MB")

        with self._lock:
            existing_apps = self._load_personal_apps_unlocked()
            existing_urls = {item.url.rstrip("/").lower() for item in existing_apps}
            imported: list[WorkbenchApp] = []
            skipped = 0

            for match in _BOOKMARK_A_RE.finditer(text):
                if len(existing_apps) + len(imported) >= MAX_PERSONAL_APPS:
                    skipped += 1
                    continue
                raw_href = unescape(match.group(1)).strip()
                raw_label = _BOOKMARK_TAG_STRIP_RE.sub("", unescape(match.group(2))).strip()
                try:
                    url = normalize_http_url(raw_href)
                except WorkbenchError:
                    skipped += 1
                    continue
                if url.rstrip("/").lower() in existing_urls:
                    skipped += 1
                    continue
                name = (raw_label or url)[:64]
                now = utc_now_iso()
                app = WorkbenchApp(
                    app_id=f"personal-{uuid.uuid4().hex[:12]}",
                    name=name,
                    short_name=name[:2],
                    description=url,
                    url=url,
                    group=default_group[:32] or "导入书签",
                    source="personal",
                    open_mode="embedded",
                    auth_mode="none",
                    icon=WorkbenchIcon(type="text", value=name[:2], color=DEFAULT_ICON_COLOR),
                    created_at=now,
                    updated_at=now,
                )
                existing_urls.add(url.rstrip("/").lower())
                imported.append(app)

            if imported:
                self._save_personal_apps_unlocked(existing_apps + imported)
            return {
                "imported_count": len(imported),
                "skipped_count": skipped,
                "apps": [app.to_dict() for app in imported],
            }


_DEFAULT_STORE: WorkbenchStore | None = None


def get_workbench_store() -> WorkbenchStore:
    """Return process-wide default WorkbenchStore instance."""
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = WorkbenchStore()
    return _DEFAULT_STORE
