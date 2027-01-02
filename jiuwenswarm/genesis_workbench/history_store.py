"""Persistent session history, file asset retention, and @-mention tab resolution for Genesis Workbench."""

from __future__ import annotations

import base64
from contextlib import contextmanager
from hashlib import sha256
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from uuid import uuid4
from typing import Any, Callable, Iterator
from urllib.parse import quote, unquote, urlencode

import portalocker

from jiuwenswarm.common.config_persistence import atomic_write
from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service
from jiuwenswarm.genesis_library.storage import get_library_root
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.file_parser import (
    get_default_downloads_dirs,
    is_forbidden_download_suffix,
)
from jiuwenswarm.genesis_workbench.session_storage import check_storage_growth, session_storage_summary

logger = logging.getLogger(__name__)

MAX_SESSIONS_PER_APP = 5
DEFAULT_SESSIONS_PAGE_SIZE = 20
MAX_SESSIONS_PAGE_SIZE = 100
MAX_DELIVERABLES_PER_SESSION_PREVIEW = 4
MAX_MESSAGES_PER_SESSION = 80
MAX_MESSAGES_PAGE_LIMIT = 200
MAX_PATCH_OPERATIONS_PER_REQUEST = 8
MAX_UPLOAD_FILE_BYTES = 8 * 1024 * 1024
MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024
MAX_REFERENCED_TABS = 4

MESSAGES_JSONL_FILENAME = "messages.jsonl"
LEGACY_MESSAGES_JSON_FILENAME = "messages.json"
COMPACT_LINE_THRESHOLD = 500
COMPACT_BYTE_THRESHOLD = 2 * 1024 * 1024
_TRANSIENT_MESSAGE_FIELDS = frozenset({
    "collectionView",
    "recovered_dataset_id",
    "taskPlan",
    "verifiedInput",
    "verificationCandidate",
    "fillPlanGuard",
    "clarification",
})

_VALID_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")
_SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9\u4e00-\u9fff._-]+")
_DATA_IMAGE_RE = re.compile(
    r"^data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)
_ALLOWED_FILE_CATEGORIES = frozenset({"uploads", "screenshots"})
_IMAGE_EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

_HISTORY_LOCK = threading.RLock()


def resolve_active_owner_key() -> str:
    """Resolve the current workbench owner key aligned with runtime_bridge."""
    status = get_genesis_auth_service().get_status(migrate_legacy=False)
    if not status.get("authenticated"):
        return "local-personal"
    session = status.get("session") or {}
    user = session.get("user") or {}
    subject = user.get("sub") or user.get("user_id")
    if not subject:
        raise WorkbenchError(401, "WORKBENCH_IDENTITY_UNAVAILABLE", "无法确认当前工作台身份")
    identity = json.dumps([session.get("issuer"), user.get("tenant_id"), subject], separators=(",", ":"))
    return sha256(identity.encode("utf-8")).hexdigest()


def assert_active_owner(owner: str) -> None:
    if not owner or resolve_active_owner_key() != owner:
        raise WorkbenchError(409, "WORKBENCH_PERMISSION_CHANGED", "Owner changed")


def _sessions_root(base_dir: Path | None = None) -> Path:
    root = (base_dir if base_dir is not None else (get_workspace_root_dir() / "workbench_sessions")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def validate_session_id(raw: str) -> str:
    """Validate wb_session_id format and block path traversal."""
    cleaned = str(raw or "").strip()
    if not cleaned or ".." in cleaned or not _VALID_SESSION_ID_RE.fullmatch(cleaned):
        raise WorkbenchError(400, "INVALID_SESSION_ID", "工作台会话标识无效")
    return cleaned

def _session_lock_path(root: Path, session_id: str, purpose: str) -> Path:
    directory = root / ".leases"
    directory.mkdir(exist_ok=True)
    return directory / f"{validate_session_id(session_id)}.{purpose}.lock"


@contextmanager
def claim_session_activity(wb_session_id: str, *, base_dir: Path | None = None) -> Iterator[None]:
    """Exclude an active runtime turn from destructive history operations across processes."""
    path = _session_lock_path(_sessions_root(base_dir), wb_session_id, "turn")
    lock = portalocker.Lock(str(path), mode="a", timeout=0, fail_when_locked=True)
    try:
        lock.acquire()
    except portalocker.exceptions.LockException as exc:
        raise WorkbenchError(409, "WORKBENCH_TURN_BUSY", "当前会话正在执行，请先等待回合结束。") from exc
    try:
        yield
    finally:
        lock.release()


@contextmanager
def claim_desktop(root: Path | None = None) -> Iterator[None]:
    """Keep one active Workbench executor per desktop workspace, across server processes."""
    base = _sessions_root(root)
    directory = base / ".leases"
    directory.mkdir(exist_ok=True)
    # On Windows the kernel can release byte-range locks just after process termination.
    # Only retry the OS lock. Never remove a lease file or bypass a live owner.
    lock = portalocker.Lock(
        str(directory / "desktop.lock"), mode="a", timeout=0.1 if os.name == "nt" else 0,
        check_interval=0.01, fail_when_locked=os.name != "nt",
    )
    try:
        lock.acquire()
    except portalocker.exceptions.LockException as exc:
        raise WorkbenchError(409, "WORKBENCH_DESKTOP_BUSY", "Another assistant is active",
                             detail={"detail_key": "workbenchStorage.busy"}) from exc
    try:
        yield
    finally:
        lock.release()


@contextmanager
def claim_execution(session_id: str, *, base_dir: Path | None = None) -> Iterator[None]:
    """Preserve session-level duplicate lookup before acquiring the shared execution slot."""
    with claim_session_activity(session_id, base_dir=base_dir), claim_desktop(base_dir):
        yield


def _sanitize_stored_filename(raw_name: str, fallback: str = "file") -> str:
    leaf = Path(str(raw_name or "").strip()).name
    if not leaf:
        leaf = fallback
    stem = _SAFE_FILENAME_RE.sub("_", Path(leaf).stem).strip("._")[:64] or fallback
    suffix = re.sub(r"[^a-zA-Z0-9.]", "", Path(leaf).suffix.lower())[:16]
    return f"{stem}{suffix}"


def _resolve_session_dir(
    wb_session_id: str,
    *,
    base_dir: Path | None = None,
    create: bool = False,
) -> Path:
    session_id = validate_session_id(wb_session_id)
    root = _sessions_root(base_dir)
    directory = root / session_id
    if directory.parent != root:
        raise WorkbenchError(403, "INVALID_SESSION_PATH", "会话路径无效")
    if create:
        if (root / ".leases" / f"{session_id}.binding.deleted").exists():
            raise WorkbenchError(404, "WORKBENCH_SESSION_NOT_FOUND", "此工作台会话已删除")
        directory.mkdir(parents=True, exist_ok=True)
    if directory.exists() and directory.resolve() != directory:
        raise WorkbenchError(403, "INVALID_SESSION_PATH", "会话路径无效")
    return directory


_BINDING_V2_STR_FIELDS: tuple[str, ...] = (
    "app_instance_id",
    "environment",
    "scene_key",
    "binding_source",
    "binding_id",
)
_VALID_BINDING_SOURCES: frozenset[str] = frozenset({"official", "shared", "personal"})


def _read_binding(session_dir: Path) -> dict[str, Any] | None:
    binding_path = session_dir / "binding.json"
    try:
        if not binding_path.exists() or binding_path.resolve(strict=True) != binding_path:
            return None
        parsed = json.loads(binding_path.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            return None
        owner = str(parsed.get("owner") or "").strip()
        app_id = str(parsed.get("app_id") or "").strip()
        if not owner or not app_id:
            return None
        binding: dict[str, Any] = {"owner": owner, "app_id": app_id}
        if "session_instance_id" in parsed:
            fields = ("session_instance_id", "context_tab_id", "agent_id", "mode", "policy_digest")
            if any(not isinstance(parsed.get(key), str) or not parsed[key] for key in fields):
                return None
            binding.update({key: parsed[key] for key in fields})
        if parsed.get("schema_version") == 2:
            binding["schema_version"] = 2
        for key in _BINDING_V2_STR_FIELDS:
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                if key == "binding_source" and val.strip() not in _VALID_BINDING_SOURCES:
                    return None
                binding[key] = val.strip()
        assistant_ref = parsed.get("assistant_ref")
        if isinstance(assistant_ref, dict) and assistant_ref.get("package_key"):
            binding["assistant_ref"] = {
                "package_key": str(assistant_ref["package_key"]),
                "revision_no": int(assistant_ref.get("revision_no") or 0),
                "content_digest": str(assistant_ref.get("content_digest") or ""),
            }
        return binding
    except (OSError, ValueError, TypeError, RuntimeError):
        return None


def _binding_identity_summary(binding: dict[str, Any]) -> dict[str, Any]:
    """Extract read-only execution identity metadata for historical session display (P6-10)."""
    return {
        "schema_version": int(binding.get("schema_version") or 1),
        "binding_source": str(binding.get("binding_source") or "personal"),
        "binding_id": str(binding.get("binding_id") or binding.get("agent_id") or ""),
        "app_instance_id": binding.get("app_instance_id"),
        "environment": binding.get("environment"),
        "scene_key": binding.get("scene_key"),
        "assistant_ref": binding.get("assistant_ref"),
        "read_only_history": True,
    }


def ensure_session_binding(
    session_dir: Path,
    *,
    app_id: str,
    owner_key: str,
    runtime_binding: dict[str, Any] | None = None,
) -> None:
    clean_app = str(app_id or "").strip()
    if not clean_app:
        raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 不能为空")
    binding_path = session_dir / "binding.json"
    expected: dict[str, Any] = {"app_id": clean_app, "owner": owner_key}
    lock_path = _session_lock_path(session_dir.parent, session_dir.name, "binding")
    try:
        with portalocker.Lock(str(lock_path), mode="a", timeout=0, fail_when_locked=True):
            if lock_path.with_suffix(".deleted").exists():
                raise WorkbenchError(404, "WORKBENCH_SESSION_NOT_FOUND", "此工作台会话已删除")
            if binding_path.exists():
                current = _read_binding(session_dir)
                if current is None or any(current.get(key) != value for key, value in expected.items()):
                    raise WorkbenchError(403, "WORKBENCH_SESSION_FORBIDDEN", "该工作台会话属于其他账号或应用")
                if runtime_binding is None:
                    return
                if current.get("session_instance_id"):
                    if any(current.get(key) != value for key, value in runtime_binding.items()):
                        raise WorkbenchError(409, "WORKBENCH_SESSION_TARGET_CHANGED", "会话绑定已变化，请新建对话")
                    v2_keys = (*_BINDING_V2_STR_FIELDS, "assistant_ref")
                    if current.get("schema_version") == 2 or any(k in runtime_binding for k in v2_keys):
                        for key in v2_keys:
                            if current.get(key) != runtime_binding.get(key):
                                raise WorkbenchError(409, "WORKBENCH_SESSION_TARGET_CHANGED", "会话绑定已变化，请新建对话")
                    return
            has_history = any(
                (session_dir / name).exists()
                for name in ("turns.jsonl", "work/datasets", LEGACY_MESSAGES_JSON_FILENAME, MESSAGES_JSONL_FILENAME)
            )
            if (runtime_binding is not None or not binding_path.exists()) and has_history:
                raise WorkbenchError(409, "WORKBENCH_LEGACY_SESSION", "历史会话可供查询，请新建对话后执行")
            if runtime_binding is not None:
                has_v2 = any(k in runtime_binding for k in (*_BINDING_V2_STR_FIELDS, "assistant_ref"))
                expected.update(runtime_binding, session_instance_id=f"wbi_{uuid4().hex}")
                if has_v2:
                    expected["schema_version"] = 2
            atomic_write(binding_path, json.dumps(expected, ensure_ascii=False).encode("utf-8"))
    except portalocker.exceptions.LockException as exc:
        raise WorkbenchError(409, "WORKBENCH_TURN_BUSY", "当前会话正在初始化，请稍后重试。") from exc


def _require_owned_session_dir(
    wb_session_id: str,
    *,
    owner_key: str,
    base_dir: Path | None = None,
) -> tuple[Path, dict[str, str]]:
    session_dir = _resolve_session_dir(wb_session_id, base_dir=base_dir, create=False)
    binding = _read_binding(session_dir)
    if binding is None or binding["owner"] != owner_key:
        raise WorkbenchError(404, "WORKBENCH_SESSION_NOT_FOUND", "找不到当前账号的工作台会话记录")
    return session_dir, binding


def bind_runtime_session(
    session_id: str, owner: str, app_id: str, context: dict[str, Any],
) -> dict[str, Any]:
    """Bind one empty draft to an immutable execution instance."""
    with claim_session_activity(session_id):
        directory = _resolve_session_dir(session_id, create=True)
        ensure_session_binding(directory, app_id=app_id, owner_key=owner, runtime_binding=context)
        return _require_owned_session_dir(session_id, owner_key=owner)[1]


def read_runtime_session(
    session_id: str, owner: str, instance_id: str, *, base_dir: Path | None = None,
) -> tuple[Path, dict[str, str]]:
    directory, binding = _require_owned_session_dir(session_id, owner_key=owner, base_dir=base_dir)
    if not instance_id or binding.get("session_instance_id") != instance_id:
        raise WorkbenchError(409, "WORKBENCH_SESSION_INSTANCE_CHANGED", "会话执行实例已变化")
    return directory, binding


def read_owned_binding(session_id: str, owner: str) -> dict[str, str]:
    """Resolve metadata for a session owned by the current subject."""
    return _require_owned_session_dir(session_id, owner_key=owner)[1]


def _tombstone_session(session_dir: Path) -> None:
    binding = _read_binding(session_dir)
    if binding and binding.get("session_instance_id"):
        path = _session_lock_path(session_dir.parent, session_dir.name, "binding").with_suffix(".deleted")
        payload = json.dumps(
            {"deleted": True, "owner": str(binding.get("owner") or "")},
            ensure_ascii=False,
        ).encode("utf-8")
        atomic_write(path, payload)


@contextmanager
def _claim_session_assets(session_id: str, base_dir: Path | None) -> Iterator[None]:
    lock_path = _session_lock_path(_sessions_root(base_dir), session_id, "assets")
    lock = portalocker.Lock(str(lock_path), mode="a", timeout=2)
    try:
        lock.acquire()
    except portalocker.exceptions.LockException as exc:
        raise WorkbenchError(409, "WORKBENCH_SESSION_BUSY", "工作台会话文件正在更新") from exc
    try:
        yield
    finally:
        lock.release()


def build_session_file_url(wb_session_id: str, category: str, filename: str) -> str:
    """Build the controlled HTTP URL for a persisted session upload or screenshot."""
    return (
        f"/api/genesis/workbench/sessions/{quote(wb_session_id, safe='')}"
        f"/files/{quote(category, safe='')}/{quote(filename, safe='')}"
    )


def session_upload_filename(attachment_id: str, filename: str) -> str:
    """Return the stored filename for a session attachment receipt."""
    clean_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(attachment_id or "").strip())[:32] or "att"
    return f"{clean_id}_{_sanitize_stored_filename(filename, fallback='upload')}"


def save_session_upload(
    *,
    wb_session_id: str,
    app_id: str,
    attachment_id: str,
    filename: str,
    raw_bytes: bytes,
    owner_key: str | None = None,
    base_dir: Path | None = None,
    session_instance_id: str | None = None,
) -> dict[str, str]:
    """Persist an uploaded attachment into <session_dir>/uploads/ for history retention."""
    if len(raw_bytes) > MAX_UPLOAD_FILE_BYTES:
        raise WorkbenchError(413, "FILE_TOO_LARGE", "单个附件大小超出限制")
    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    stored_name = session_upload_filename(attachment_id, filename)
    with _HISTORY_LOCK, _claim_session_assets(wb_session_id, base_dir):
        session_dir = _resolve_session_dir(wb_session_id, base_dir=base_dir, create=not session_instance_id)
        _check_session_write(session_dir, app_id, owner, session_instance_id)
        uploads_dir = session_dir / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        target = uploads_dir / stored_name
        if target.resolve() != target or target.parent.resolve() != uploads_dir:
            raise WorkbenchError(403, "INVALID_FILE_PATH", "附件存储路径无效")
        check_storage_growth(session_dir, len(raw_bytes) - (target.stat().st_size if target.is_file() else 0))
        atomic_write(target, raw_bytes)
    return {
        "stored_name": stored_name,
        "local_path": str(target.resolve()),
        "download_url": build_session_file_url(wb_session_id, "uploads", stored_name),
    }


def _externalize_screenshots(
    messages: list[dict[str, Any]],
    *,
    wb_session_id: str,
    session_dir: Path,
) -> tuple[list[dict[str, Any]], int]:
    """Extract inline base64 screenshots to PNG/JPEG/WebP files under <session_dir>/screenshots/."""
    screenshots_dir = session_dir / "screenshots"
    total_screenshots = 0
    remaining = None
    sanitized_messages: list[dict[str, Any]] = []

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        cloned = dict(msg)
        raw_shots = cloned.get("screenshots")
        if isinstance(raw_shots, list) and raw_shots:
            next_shots: list[dict[str, Any]] = []
            for shot in raw_shots[:12]:
                if not isinstance(shot, dict):
                    continue
                shot_copy = dict(shot)
                data_url = str(shot_copy.get("dataUrl") or "").strip()
                match = _DATA_IMAGE_RE.match(data_url)
                if match:
                    # A failed write must never move a large inline image into messages.jsonl.
                    shot_copy.pop("dataUrl", None)
                    fmt = match.group(1).lower()
                    ext = ".jpg" if fmt in {"jpeg", "jpg"} else f".{fmt}"
                    b64_payload = re.sub(r"\s+", "", match.group(2))
                    try:
                        raw = base64.b64decode(b64_payload, validate=True)
                    except Exception:
                        raw = b""
                    if raw and len(raw) <= MAX_SCREENSHOT_BYTES:
                        digest = sha256(raw).hexdigest()[:16]
                        stored_name = f"shot_{digest}{ext}"
                        screenshots_dir.mkdir(parents=True, exist_ok=True)
                        target = screenshots_dir / stored_name
                        if target.resolve() != target:
                            continue
                        if not target.exists():
                            if remaining is None:
                                try:
                                    from .storage_manager import check_growth

                                    summary = session_storage_summary(session_dir)
                                    remaining = min(summary["limit_bytes"] - summary["total_bytes"], check_growth(session_dir))
                                except (WorkbenchError, OSError, ValueError):
                                    # Resource conflicts can withhold media, never the terminal message.
                                    remaining = 0
                            if len(raw) > remaining:
                                continue
                            atomic_write(target, raw)
                            remaining -= len(raw)
                        shot_copy["dataUrl"] = build_session_file_url(
                            wb_session_id,
                            "screenshots",
                            stored_name,
                        )
                        shot_copy["stored_path"] = str(target.resolve())
                elif data_url.lower().startswith("data:"):
                    continue
                if shot_copy.get("dataUrl"):
                    next_shots.append(shot_copy)
                    total_screenshots += 1
            cloned["screenshots"] = next_shots
        sanitized_messages.append(cloned)
    return sanitized_messages, total_screenshots


def _derive_session_title(messages: list[dict[str, Any]], fallback_title: str = "") -> str:
    explicit = str(fallback_title or "").strip()
    if explicit:
        return explicit[:60]
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "user" and not msg.get("continuedFromSessionId"):
            recipe_run = msg.get("observedRecipeRun")
            if isinstance(recipe_run, dict):
                rname = re.sub(r"\s+", " ", str(recipe_run.get("name") or "").strip())
                if rname:
                    return rname[:48] + ("…" if len(rname) > 48 else "")
            content = re.sub(r"\s+", " ", str(msg.get("content") or "").strip())
            if content:
                return content[:48] + ("…" if len(content) > 48 else "")
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "user":
            content = re.sub(r"\s+", " ", str(msg.get("content") or "").strip())
            if content:
                return content[:48] + ("…" if len(content) > 48 else "")
    for msg in messages:
        if isinstance(msg, dict):
            content = re.sub(r"\s+", " ", str(msg.get("content") or "").strip())
            if content:
                return content[:48] + ("…" if len(content) > 48 else "")
    return "工作台协同记录"


def _count_session_assets(messages: list[dict[str, Any]]) -> tuple[int, int]:
    """Return (attachment_count, artifact_count) across this session's own messages."""
    attachments = 0
    artifacts = 0
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("continuedFromSessionId"):
            continue
        atts = msg.get("attachments")
        if isinstance(atts, list):
            attachments += len(atts)
        arts = msg.get("artifacts")
        if isinstance(arts, list):
            artifacts += len(arts)
        if isinstance(msg.get("excelArtifact"), dict):
            artifacts += 1
    return attachments, artifacts


def _safe_relative_download_url(raw: Any) -> str:
    url = str(raw or "").strip()
    if url.startswith("/api/genesis/workbench/") or url.startswith("/api/genesis/automation/"):
        return url[:1024]
    return ""


def _extract_session_deliverables(
    messages: list[dict[str, Any]],
    *,
    max_items: int | None = None,
) -> list[dict[str, Any]]:
    """Extract safe deliverable and attachment summaries without exposing host absolute paths."""
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for msg in reversed(messages):
        if not isinstance(msg, dict) or msg.get("continuedFromSessionId"):
            continue
        turn_id = str(msg.get("runtimeTurnId") or "").strip()[:120]
        msg_ts = int(msg.get("createdAt") or 0)

        def _append(filename: Any, kind: str, size_bytes: Any = None, download_url: Any = None) -> None:
            name = Path(str(filename or "").strip()).name[:160]
            if not name:
                return
            key = (kind, name)
            if key in seen:
                return
            seen.add(key)
            entry: dict[str, Any] = {"filename": name, "kind": kind}
            if isinstance(size_bytes, int) and size_bytes >= 0:
                entry["size_bytes"] = size_bytes
            safe_url = _safe_relative_download_url(download_url)
            if safe_url:
                entry["download_url"] = safe_url
            if turn_id:
                entry["turn_id"] = turn_id
            if msg_ts > 0:
                entry["created_at"] = msg_ts
            items.append(entry)

        excel_art = msg.get("excelArtifact")
        if isinstance(excel_art, dict):
            _append(
                excel_art.get("filename"),
                "artifact",
                excel_art.get("size_bytes"),
                excel_art.get("download_url"),
            )
        arts = msg.get("artifacts")
        if isinstance(arts, list):
            for art in arts:
                if isinstance(art, dict):
                    _append(
                        art.get("filename"),
                        "artifact",
                        art.get("size_bytes"),
                        art.get("download_url"),
                    )
        atts = msg.get("attachments")
        if isinstance(atts, list):
            for att in atts:
                if isinstance(att, dict):
                    _append(
                        att.get("filename"),
                        "attachment",
                        att.get("size_bytes"),
                        att.get("download_url"),
                    )
        if max_items is not None and len(items) >= max_items:
            break
    return items[:max_items] if max_items is not None else items


def _count_session_screenshots(messages: list[dict[str, Any]]) -> int:
    """Count persisted screenshot entries across session messages."""
    total = 0
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        shots = msg.get("screenshots")
        if not isinstance(shots, list):
            continue
        for shot in shots:
            if isinstance(shot, dict) and shot.get("dataUrl"):
                total += 1
    return total


def _strip_transient_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Remove transient UI/confirmation fields that must never be persisted to disk."""
    stored = {k: v for k, v in data.items() if k not in _TRANSIENT_MESSAGE_FIELDS}
    if isinstance(stored.get("collections"), list):
        stored["collections"] = [
            {key: value for key, value in item.items() if key not in {"recovered_dataset_id", "collectionView"}}
            for item in stored["collections"] if isinstance(item, dict)
        ]
    return stored


def _is_safe_session_file(path: Path) -> bool:
    """Verify path is a regular non-symlink file inside its directory."""
    try:
        return path.is_file() and path.resolve(strict=True) == path
    except (OSError, RuntimeError):
        return False


def _has_session_messages_file(session_dir: Path) -> bool:
    """Check whether either messages.jsonl or legacy messages.json exists in session_dir."""
    return _is_safe_session_file(session_dir / MESSAGES_JSONL_FILENAME) or _is_safe_session_file(
        session_dir / LEGACY_MESSAGES_JSON_FILENAME
    )


def _unlink_legacy_messages_json(session_dir: Path) -> None:
    """Remove legacy messages.json after atomic upgrade to messages.jsonl."""
    legacy_path = session_dir / LEGACY_MESSAGES_JSON_FILENAME
    if not legacy_path.exists():
        return
    for attempt in range(3):
        try:
            legacy_path.unlink()
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt < 2:
                time.sleep(0.02)
            else:
                logger.warning("Failed to unlink legacy messages.json in %s", session_dir.name)


def _load_folded_messages(
    session_dir: Path,
    *,
    strict: bool = False,
) -> tuple[list[tuple[int, bool, dict[str, Any]]], int, int, str]:
    """Read and fold session messages with Dual-Read (messages.jsonl preferred, legacy messages.json fallback).

    Returns:
        Tuple of (ordered_items, last_seq, line_count, source) where each item is
        (creation_seq, authoritative, message_dict) and source is 'jsonl' | 'legacy_json' | 'none'.
    """
    jsonl_path = session_dir / MESSAGES_JSONL_FILENAME
    if jsonl_path.exists():
        if not _is_safe_session_file(jsonl_path):
            if strict:
                raise WorkbenchError(500, "CORRUPTED_SESSION_HISTORY", "读取历史聊天记录失败")
            return [], 0, 0, "none"
        try:
            raw_text = jsonl_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            if strict:
                raise WorkbenchError(500, "CORRUPTED_SESSION_HISTORY", "读取历史聊天记录失败") from exc
            return [], 0, 0, "none"

        ordered: dict[str, tuple[int, bool, dict[str, Any]]] = {}
        last_seq = 0
        line_count = 0
        non_empty_lines = 0
        parsed_valid_lines = 0
        for raw_line in raw_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            non_empty_lines += 1
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            op = rec.get("op")
            raw_seq = rec.get("seq")
            rec_seq = int(raw_seq) if isinstance(raw_seq, int) and raw_seq > 0 else (last_seq + 1)
            if op == "msg":
                msg = rec.get("message")
                if not isinstance(msg, dict):
                    continue
                msg_id = str(msg.get("id") or rec.get("msg_id") or f"seq-{rec_seq}").strip()
                if not msg_id:
                    continue
                parsed_valid_lines += 1
                line_count += 1
                last_seq = max(last_seq, rec_seq)
                clean_msg = _strip_transient_fields(dict(msg))
                is_auth = bool(rec.get("authoritative"))
                if msg_id in ordered:
                    orig_seq, orig_auth, _ = ordered[msg_id]
                    ordered[msg_id] = (orig_seq, orig_auth or is_auth, clean_msg)
                else:
                    ordered[msg_id] = (rec_seq, is_auth, clean_msg)
            elif op == "patch":
                msg_id = str(rec.get("msg_id") or "").strip()
                fields = rec.get("fields")
                if not msg_id or not isinstance(fields, dict):
                    continue
                parsed_valid_lines += 1
                line_count += 1
                last_seq = max(last_seq, rec_seq)
                if msg_id in ordered:
                    orig_seq, orig_auth, existing = ordered[msg_id]
                    merged = dict(existing)
                    for key, val in fields.items():
                        if key in _TRANSIENT_MESSAGE_FIELDS or key in {"id", "role"}:
                            continue
                        merged[key] = val
                    ordered[msg_id] = (orig_seq, orig_auth, merged)
        if strict and non_empty_lines > 0 and parsed_valid_lines == 0:
            raise WorkbenchError(500, "CORRUPTED_SESSION_HISTORY", "读取历史聊天记录失败")
        return list(ordered.values()), last_seq, line_count, "jsonl"

    legacy_path = session_dir / LEGACY_MESSAGES_JSON_FILENAME
    if legacy_path.exists():
        if not _is_safe_session_file(legacy_path):
            if strict:
                raise WorkbenchError(500, "CORRUPTED_SESSION_HISTORY", "读取历史聊天记录失败")
            return [], 0, 0, "none"
        try:
            raw_messages = json.loads(legacy_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RuntimeError) as exc:
            if strict:
                raise WorkbenchError(500, "CORRUPTED_SESSION_HISTORY", "读取历史聊天记录失败") from exc
            return [], 0, 0, "none"
        if not isinstance(raw_messages, list):
            if strict:
                raise WorkbenchError(500, "CORRUPTED_SESSION_HISTORY", "读取历史聊天记录失败")
            return [], 0, 0, "none"
        items: list[tuple[int, bool, dict[str, Any]]] = []
        for idx, msg in enumerate(raw_messages, start=1):
            if isinstance(msg, dict):
                items.append((idx, False, _strip_transient_fields(dict(msg))))
        return items, len(items), len(items), "legacy_json"

    return [], 0, 0, "none"


def _serialize_jsonl_lines(records: list[dict[str, Any]]) -> bytes:
    if not records:
        return b""
    return (
        "\n".join(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) for rec in records) + "\n"
    ).encode("utf-8")


def _ensure_jsonl_migrated_locked(
    session_dir: Path,
    now_ms: int,
) -> tuple[list[tuple[int, bool, dict[str, Any]]], int, int]:
    """Ensure session uses messages.jsonl, performing atomic Lazy Upgrade from messages.json if needed."""
    jsonl_path = session_dir / MESSAGES_JSONL_FILENAME
    legacy_path = session_dir / LEGACY_MESSAGES_JSON_FILENAME
    has_existing_store = jsonl_path.exists() or legacy_path.exists()
    items, last_seq, line_count, source = _load_folded_messages(session_dir, strict=has_existing_store)
    if source == "jsonl":
        _unlink_legacy_messages_json(session_dir)
        return items, last_seq, line_count
    if source == "legacy_json":
        records = [
            {
                "op": "msg",
                "seq": seq,
                "ts": int(msg.get("createdAt") or now_ms),
                "authoritative": auth,
                "message": msg,
            }
            for seq, auth, msg in items
        ]
        atomic_write(jsonl_path, _serialize_jsonl_lines(records))
        _unlink_legacy_messages_json(session_dir)
        return items, last_seq, len(records)
    return [], 0, 0


def _append_jsonl_records_locked(session_dir: Path, records: list[dict[str, Any]]) -> None:
    """Append newline-terminated JSONL records durably to messages.jsonl."""
    if not records:
        return
    jsonl_path = session_dir / MESSAGES_JSONL_FILENAME
    if jsonl_path.exists() and not _is_safe_session_file(jsonl_path):
        raise WorkbenchError(403, "INVALID_SESSION_PATH", "会话路径无效")
    payload = _serialize_jsonl_lines(records)
    with jsonl_path.open("ab") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())


def _maybe_compact_jsonl_locked(
    session_dir: Path,
    folded_items: list[tuple[int, bool, dict[str, Any]]],
    line_count: int,
    now_ms: int,
) -> None:
    """Lazily compact messages.jsonl when redundant patch/overwrite lines exceed soft thresholds."""
    if line_count <= len(folded_items):
        return
    jsonl_path = session_dir / MESSAGES_JSONL_FILENAME
    try:
        file_size = jsonl_path.stat().st_size if jsonl_path.is_file() else 0
    except OSError:
        return
    if line_count <= COMPACT_LINE_THRESHOLD and file_size <= COMPACT_BYTE_THRESHOLD:
        return
    compacted_records = [
        {
            "op": "msg",
            "seq": seq,
            "ts": int(msg.get("createdAt") or now_ms),
            "authoritative": auth,
            "message": msg,
        }
        for seq, auth, msg in folded_items
    ]
    atomic_write(jsonl_path, _serialize_jsonl_lines(compacted_records))


def _build_session_meta(
    *,
    session_id: str,
    clean_app_id: str,
    app_name: str,
    agent_id: str,
    agent_name: str,
    title: str,
    referenced_apps: list[dict[str, Any]] | None,
    messages: list[dict[str, Any]],
    previous_meta: dict[str, Any],
    now_ms: int,
) -> dict[str, Any]:
    """Build consistent session_meta.json from the full folded message list."""
    attachment_count, artifact_count = _count_session_assets(messages)
    screenshot_count = _count_session_screenshots(messages)
    deliverable_previews = _extract_session_deliverables(
        messages,
        max_items=MAX_DELIVERABLES_PER_SESSION_PREVIEW,
    )

    prev_refs = _normalize_referenced_apps(previous_meta.get("referenced_apps"))
    next_refs = _normalize_referenced_apps(referenced_apps)
    merged_refs_map = {item["app_id"]: item for item in prev_refs}
    for item in next_refs:
        merged_refs_map[item["app_id"]] = item
    merged_refs = list(merged_refs_map.values())[:MAX_REFERENCED_TABS]

    first_msg_ts = int(messages[0].get("createdAt") or now_ms) if messages else now_ms
    created_at = int(previous_meta.get("created_at") or first_msg_ts)
    prev_title_custom = bool(previous_meta.get("title_custom"))
    prev_pinned = bool(previous_meta.get("pinned"))
    prev_pinned_at = previous_meta.get("pinned_at") if prev_pinned else None
    explicit_title = str(title or "").strip()
    if explicit_title:
        resolved_title = explicit_title[:120]
        title_custom = True
    elif prev_title_custom and str(previous_meta.get("title") or "").strip():
        resolved_title = str(previous_meta.get("title") or "").strip()[:120]
        title_custom = True
    else:
        resolved_title = _derive_session_title(
            messages,
            fallback_title=str(previous_meta.get("title") or ""),
        )
        title_custom = False

    return {
        "wb_session_id": session_id,
        "app_id": clean_app_id,
        "app_name": str(app_name or previous_meta.get("app_name") or clean_app_id).strip()[:120],
        "agent_id": str(agent_id or previous_meta.get("agent_id") or "default-general").strip()[:80],
        "agent_name": str(agent_name or previous_meta.get("agent_name") or "").strip()[:120],
        "title": resolved_title,
        "title_custom": title_custom,
        "pinned": prev_pinned,
        "pinned_at": int(prev_pinned_at) if isinstance(prev_pinned_at, int) else None,
        "message_count": len(messages),
        "attachment_count": attachment_count,
        "artifact_count": artifact_count,
        "screenshot_count": screenshot_count,
        "deliverable_previews": deliverable_previews,
        "referenced_apps": merged_refs,
        "created_at": created_at,
        "updated_at": now_ms,
    }


def _read_session_deliverables(session_dir: Path, meta: dict[str, Any], *, max_items: int | None = None) -> list[dict[str, Any]]:
    cached = meta.get("deliverable_previews")
    if isinstance(cached, list):
        valid = [item for item in cached if isinstance(item, dict) and item.get("filename")]
        expected_total = int(meta.get("artifact_count") or 0) + int(meta.get("attachment_count") or 0)
        cache_is_bounded_preview = max_items is not None and max_items <= MAX_DELIVERABLES_PER_SESSION_PREVIEW
        cache_is_complete = (
            len(valid) < MAX_DELIVERABLES_PER_SESSION_PREVIEW and len(valid) >= expected_total
        )
        if (cache_is_bounded_preview or cache_is_complete) and (valid or expected_total == 0):
            return valid[:max_items] if max_items is not None else valid
    items, _, _, source = _load_folded_messages(session_dir, strict=False)
    if source == "none":
        return []
    raw_messages = [msg for _, _, msg in items]
    return _extract_session_deliverables(raw_messages, max_items=max_items)


def _normalize_referenced_apps(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for item in raw[:MAX_REFERENCED_TABS]:
        if not isinstance(item, dict):
            continue
        app_id = str(item.get("app_id") or item.get("appId") or "").strip()[:120]
        title = str(item.get("title") or app_id).strip()[:80]
        if not app_id or app_id in seen:
            continue
        seen.add(app_id)
        result.append({"app_id": app_id, "title": title or app_id})
    return result


def _read_session_meta(session_dir: Path) -> dict[str, Any] | None:
    meta_path = session_dir / "session_meta.json"
    try:
        if not meta_path.exists() or meta_path.resolve(strict=True) != meta_path:
            return None
        parsed = json.loads(meta_path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError, TypeError, RuntimeError):
        return None


def save_session_snapshot(
    *,
    wb_session_id: str,
    app_id: str,
    app_name: str,
    messages: list[dict[str, Any]],
    agent_id: str = "default-general",
    agent_name: str = "",
    title: str = "",
    referenced_apps: list[dict[str, Any]] | None = None,
    owner_key: str | None = None,
    base_dir: Path | None = None,
    session_instance_id: str | None = None,
) -> dict[str, Any]:
    """Persist full session messages into canonical messages.jsonl without truncating early history."""
    session_id = validate_session_id(wb_session_id)
    clean_app_id = str(app_id or "").strip()
    if not clean_app_id:
        raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 不能为空")
    if not isinstance(messages, list):
        raise WorkbenchError(400, "INVALID_MESSAGES", "消息列表格式无效")
    bounded_messages = [
        _strip_transient_fields(m)
        for m in messages if isinstance(m, dict)
    ]
    if not bounded_messages:
        raise WorkbenchError(400, "EMPTY_SESSION", "空会话无需持久化")

    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    now_ms = int(time.time() * 1000)

    with _HISTORY_LOCK, _claim_session_assets(session_id, base_dir):
        session_dir = _resolve_session_dir(session_id, base_dir=base_dir, create=not session_instance_id)
        _check_session_write(session_dir, clean_app_id, owner, session_instance_id)
        previous_meta = _read_session_meta(session_dir) or {}
        sanitized_messages, _ = _externalize_screenshots(
            bounded_messages,
            wb_session_id=session_id,
            session_dir=session_dir,
        )
        # Preserve any earlier paginated messages already on disk that are not part of the snapshot window.
        existing_items, _, _, _ = _load_folded_messages(session_dir, strict=False)
        incoming_ids = {
            str(m.get("id") or "").strip() for m in sanitized_messages if str(m.get("id") or "").strip()
        }
        preserved_prefix: list[tuple[int, bool, dict[str, Any]]] = []
        existing_meta_by_id: dict[str, tuple[int, bool]] = {}
        max_seq = 0
        for seq, auth, existing_msg in existing_items:
            max_seq = max(max_seq, seq)
            eid = str(existing_msg.get("id") or "").strip()
            if eid:
                existing_meta_by_id[eid] = (seq, auth)
                if eid not in incoming_ids and not incoming_ids.isdisjoint(
                    {str(x.get("id") or "").strip() for _, _, x in existing_items}
                ):
                    # Keep older messages that precede the first incoming message in chronological order.
                    preserved_prefix.append((seq, auth, existing_msg))

        # Only keep prefix messages strictly before the earliest incoming known seq (pagination safety).
        incoming_known_seqs = [
            existing_meta_by_id[mid][0] for mid in incoming_ids if mid in existing_meta_by_id
        ]
        cutoff_seq = min(incoming_known_seqs) if incoming_known_seqs else 0
        # Always keep seq strictly monotonic across preserved prefix + incoming snapshot messages
        # so before_seq pagination remains invariant even when forked history divider messages precede Turn 1.
        final_entries: list[tuple[bool, dict[str, Any]]] = []
        if cutoff_seq > 0:
            for seq, auth, existing_msg in preserved_prefix:
                if seq < cutoff_seq:
                    final_entries.append((auth, existing_msg))

        for idx, msg in enumerate(sanitized_messages, start=1):
            mid = str(msg.get("id") or "").strip()
            auth = existing_meta_by_id[mid][1] if mid in existing_meta_by_id else False
            final_entries.append((auth, msg))

        final_records: list[dict[str, Any]] = []
        final_messages: list[dict[str, Any]] = []
        for seq_no, (auth, msg) in enumerate(final_entries, start=1):
            rec_id = str(msg.get("id") or "").strip() or f"m-{now_ms}-{seq_no}"
            final_records.append({
                "op": "msg",
                "seq": seq_no,
                "msg_id": rec_id,
                "ts": int(msg.get("createdAt") or now_ms),
                "authoritative": auth,
                "message": msg,
            })
            final_messages.append(msg)

        meta = _build_session_meta(
            session_id=session_id,
            clean_app_id=clean_app_id,
            app_name=app_name,
            agent_id=agent_id,
            agent_name=agent_name,
            title=title,
            referenced_apps=referenced_apps,
            messages=final_messages,
            previous_meta=previous_meta,
            now_ms=now_ms,
        )

        atomic_write(
            session_dir / MESSAGES_JSONL_FILENAME,
            _serialize_jsonl_lines(final_records),
        )
        _unlink_legacy_messages_json(session_dir)
        atomic_write(
            session_dir / "session_meta.json",
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    return {"session": meta, "messages": sanitized_messages}


def append_turn_anchor_message(
    *,
    wb_session_id: str,
    app_id: str,
    message: dict[str, Any],
    app_name: str = "",
    agent_id: str = "",
    agent_name: str = "",
    referenced_apps: list[dict[str, Any]] | None = None,
    owner_key: str | None = None,
    base_dir: Path | None = None,
    session_instance_id: str | None = None,
) -> dict[str, Any]:
    """Append a backend-authoritative user/assistant anchor record into messages.jsonl."""
    session_id = validate_session_id(wb_session_id)
    clean_app_id = str(app_id or "").strip()
    if not clean_app_id:
        raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 不能为空")
    if not isinstance(message, dict):
        raise WorkbenchError(400, "INVALID_MESSAGE", "消息格式无效")
    msg_id = str(message.get("id") or "").strip()[:120]
    role = str(message.get("role") or "").strip()
    if not msg_id or role not in {"user", "assistant"}:
        raise WorkbenchError(400, "INVALID_MESSAGE", "消息缺少有效标识或角色")

    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    now_ms = int(time.time() * 1000)

    with _HISTORY_LOCK, _claim_session_assets(session_id, base_dir):
        session_dir = _resolve_session_dir(session_id, base_dir=base_dir, create=not session_instance_id)
        _check_session_write(session_dir, clean_app_id, owner, session_instance_id)
        previous_meta = _read_session_meta(session_dir) or {}
        folded_items, last_seq, line_count = _ensure_jsonl_migrated_locked(session_dir, now_ms)

        clean_msg = _strip_transient_fields({**message, "id": msg_id, "role": role})
        sanitized_list, _ = _externalize_screenshots(
            [clean_msg],
            wb_session_id=session_id,
            session_dir=session_dir,
        )
        final_msg = sanitized_list[0] if sanitized_list else clean_msg

        existing_ids = {str(m.get("id") or "").strip(): idx for idx, (_, _, m) in enumerate(folded_items)}
        if msg_id in existing_ids:
            # Idempotent anchor: do not overwrite an already persisted/enriched message with the same id.
            all_messages = [m for _, _, m in folded_items]
            meta = _build_session_meta(
                session_id=session_id,
                clean_app_id=clean_app_id,
                app_name=app_name,
                agent_id=agent_id,
                agent_name=agent_name,
                title="",
                referenced_apps=referenced_apps,
                messages=all_messages,
                previous_meta=previous_meta,
                now_ms=now_ms,
            )
            atomic_write(
                session_dir / "session_meta.json",
                json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
            )
            return {"session": meta, "message": folded_items[existing_ids[msg_id]][2], "deduped": True}

        next_seq = last_seq + 1
        record = {
            "op": "msg",
            "seq": next_seq,
            "ts": int(final_msg.get("createdAt") or now_ms),
            "authoritative": True,
            "message": final_msg,
        }
        _append_jsonl_records_locked(session_dir, [record])
        folded_items.append((next_seq, True, final_msg))
        line_count += 1
        _maybe_compact_jsonl_locked(session_dir, folded_items, line_count, now_ms)

        all_messages = [m for _, _, m in folded_items]
        meta = _build_session_meta(
            session_id=session_id,
            clean_app_id=clean_app_id,
            app_name=app_name,
            agent_id=agent_id,
            agent_name=agent_name,
            title="",
            referenced_apps=referenced_apps,
            messages=all_messages,
            previous_meta=previous_meta,
            now_ms=now_ms,
        )
        atomic_write(
            session_dir / "session_meta.json",
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    return {"session": meta, "message": final_msg, "deduped": False}


def patch_session_message(
    *,
    wb_session_id: str,
    app_id: str,
    operations: list[dict[str, Any]],
    app_name: str = "",
    agent_id: str = "",
    agent_name: str = "",
    title: str = "",
    referenced_apps: list[dict[str, Any]] | None = None,
    owner_key: str | None = None,
    base_dir: Path | None = None,
    session_instance_id: str | None = None,
) -> dict[str, Any]:
    """Apply incremental single-message append (op='msg') or field patch (op='patch') to messages.jsonl."""
    session_id = validate_session_id(wb_session_id)
    clean_app_id = str(app_id or "").strip()
    if not clean_app_id:
        raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 不能为空")
    if not isinstance(operations, list) or not operations:
        raise WorkbenchError(400, "INVALID_MESSAGE_PATCH", "增量消息操作列表不能为空")
    if len(operations) > MAX_PATCH_OPERATIONS_PER_REQUEST:
        raise WorkbenchError(
            400,
            "INVALID_MESSAGE_PATCH",
            f"单次增量操作不能超过 {MAX_PATCH_OPERATIONS_PER_REQUEST} 条",
        )

    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    now_ms = int(time.time() * 1000)

    with _HISTORY_LOCK, _claim_session_assets(session_id, base_dir):
        session_dir = _resolve_session_dir(session_id, base_dir=base_dir, create=not session_instance_id)
        _check_session_write(session_dir, clean_app_id, owner, session_instance_id)
        previous_meta = _read_session_meta(session_dir) or {}
        folded_items, last_seq, line_count = _ensure_jsonl_migrated_locked(session_dir, now_ms)

        ordered_map: dict[str, tuple[int, bool, dict[str, Any]]] = {
            str(m.get("id") or "").strip(): (seq, auth, dict(m))
            for seq, auth, m in folded_items
            if str(m.get("id") or "").strip()
        }
        next_seq = last_seq
        new_records: list[dict[str, Any]] = []
        touched_ids: list[str] = []

        for raw_op in operations:
            if not isinstance(raw_op, dict):
                raise WorkbenchError(400, "INVALID_MESSAGE_PATCH", "增量操作项格式无效")
            op_kind = str(raw_op.get("op") or "").strip()
            if op_kind == "msg":
                raw_msg = raw_op.get("message")
                if not isinstance(raw_msg, dict):
                    raise WorkbenchError(400, "INVALID_MESSAGE_PATCH", "msg 操作缺少 message 对象")
                msg_id = str(raw_msg.get("id") or "").strip()[:120]
                role = str(raw_msg.get("role") or "").strip()
                if not msg_id or role not in {"user", "assistant"}:
                    raise WorkbenchError(400, "INVALID_MESSAGE_PATCH", "消息缺少有效 id 或 role")
                clean_msg = _strip_transient_fields({**raw_msg, "id": msg_id, "role": role})
                sanitized_list, _ = _externalize_screenshots(
                    [clean_msg],
                    wb_session_id=session_id,
                    session_dir=session_dir,
                )
                final_msg = sanitized_list[0] if sanitized_list else clean_msg
                next_seq += 1
                new_records.append({
                    "op": "msg",
                    "seq": next_seq,
                    "ts": int(final_msg.get("createdAt") or now_ms),
                    "authoritative": False,
                    "message": final_msg,
                })
                if msg_id in ordered_map:
                    orig_seq, orig_auth, _ = ordered_map[msg_id]
                    ordered_map[msg_id] = (orig_seq, orig_auth, final_msg)
                else:
                    ordered_map[msg_id] = (next_seq, False, final_msg)
                if msg_id not in touched_ids:
                    touched_ids.append(msg_id)
            elif op_kind == "patch":
                msg_id = str(raw_op.get("msg_id") or "").strip()[:120]
                raw_fields = raw_op.get("fields")
                if not msg_id or not isinstance(raw_fields, dict):
                    raise WorkbenchError(400, "INVALID_MESSAGE_PATCH", "patch 操作缺少有效的 msg_id 或 fields")
                if msg_id not in ordered_map:
                    raise WorkbenchError(404, "WORKBENCH_MESSAGE_NOT_FOUND", "找不到对应的工作台消息")
                orig_seq, orig_auth, target_msg = ordered_map[msg_id]
                if "id" in raw_fields and str(raw_fields["id"]) != msg_id:
                    raise WorkbenchError(400, "INVALID_MESSAGE_PATCH", "不允许通过 patch 修改消息 id")
                if "role" in raw_fields and str(raw_fields["role"]) != str(target_msg.get("role") or ""):
                    raise WorkbenchError(400, "INVALID_MESSAGE_PATCH", "不允许通过 patch 修改消息 role")
                clean_fields = {
                    k: v
                    for k, v in _strip_transient_fields(raw_fields).items()
                    if k not in {"id", "role"}
                }
                if "screenshots" in clean_fields:
                    sanitized_patch, _ = _externalize_screenshots(
                        [clean_fields],
                        wb_session_id=session_id,
                        session_dir=session_dir,
                    )
                    clean_fields = sanitized_patch[0] if sanitized_patch else clean_fields
                if not clean_fields:
                    continue
                next_seq += 1
                new_records.append({
                    "op": "patch",
                    "seq": next_seq,
                    "ts": now_ms,
                    "msg_id": msg_id,
                    "fields": clean_fields,
                })
                merged = dict(target_msg)
                merged.update(clean_fields)
                ordered_map[msg_id] = (orig_seq, orig_auth, merged)
                if msg_id not in touched_ids:
                    touched_ids.append(msg_id)
            else:
                raise WorkbenchError(400, "INVALID_MESSAGE_PATCH", f"不支持的增量操作类型: {op_kind}")

        updated_folded = list(ordered_map.values())
        if new_records:
            _append_jsonl_records_locked(session_dir, new_records)
            line_count += len(new_records)
            _maybe_compact_jsonl_locked(session_dir, updated_folded, line_count, now_ms)

        all_messages = [m for _, _, m in updated_folded]
        meta = _build_session_meta(
            session_id=session_id,
            clean_app_id=clean_app_id,
            app_name=app_name,
            agent_id=agent_id,
            agent_name=agent_name,
            title=title,
            referenced_apps=referenced_apps,
            messages=all_messages,
            previous_meta=previous_meta,
            now_ms=now_ms,
        )
        atomic_write(
            session_dir / "session_meta.json",
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    return {
        "session": meta,
        "applied": len(new_records),
        "updated_messages": [ordered_map[mid][2] for mid in touched_ids if mid in ordered_map],
    }


def _enrich_session_summary(child: Path, meta: dict[str, Any], binding: dict[str, Any]) -> dict[str, Any]:
    enriched_meta = dict(meta)
    enriched_meta["pinned"] = bool(enriched_meta.get("pinned"))
    enriched_meta["pinned_at"] = (
        int(enriched_meta["pinned_at"])
        if enriched_meta["pinned"] and isinstance(enriched_meta.get("pinned_at"), int)
        else None
    )
    enriched_meta["title_custom"] = bool(enriched_meta.get("title_custom"))
    enriched_meta["deliverable_previews"] = _read_session_deliverables(
        child,
        enriched_meta,
        max_items=MAX_DELIVERABLES_PER_SESSION_PREVIEW,
    )
    enriched_meta["binding_identity"] = _binding_identity_summary(binding)
    return enriched_meta


def _matches_session_filters(
    item: dict[str, Any],
    *,
    query_lower: str,
    binding_source: str | None,
    has_files: bool,
) -> bool:
    if binding_source:
        actual_source = str((item.get("binding_identity") or {}).get("binding_source") or "personal")
        if actual_source != binding_source:
            return False
    if has_files:
        total_files = (
            int(item.get("attachment_count") or 0)
            + int(item.get("artifact_count") or 0)
            + int(item.get("screenshot_count") or 0)
        )
        if total_files <= 0:
            return False
    if query_lower:
        deliverable_names = " ".join(
            str(entry.get("filename") or "")
            for entry in (item.get("deliverable_previews") or [])
            if isinstance(entry, dict)
        )
        haystack = " ".join(
            [
                str(item.get("title") or ""),
                str(item.get("agent_name") or ""),
                str(item.get("app_name") or ""),
                deliverable_names,
            ]
        ).lower()
        if query_lower not in haystack:
            return False
    return True


def _session_sort_key(item: dict[str, Any]) -> tuple[int, int, int, str]:
    pinned = 1 if item.get("pinned") else 0
    pinned_at = int(item.get("pinned_at") or 0) if pinned else 0
    return (
        pinned,
        pinned_at,
        int(item.get("updated_at") or 0),
        str(item.get("wb_session_id") or ""),
    )


def update_session_meta(
    wb_session_id: str,
    *,
    title: str | None = None,
    pinned: bool | None = None,
    owner_key: str | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Update user-editable metadata (title, pinned) without altering updated_at or binding evidence."""
    session_id = validate_session_id(wb_session_id)
    if title is None and pinned is None:
        raise WorkbenchError(400, "INVALID_SESSION_UPDATE", "请提供需要更新的标题或置顶状态")

    clean_title: str | None = None
    if title is not None:
        if not isinstance(title, str):
            raise WorkbenchError(400, "INVALID_SESSION_TITLE", "会话标题必须为字符串")
        clean_title = re.sub(r"\s+", " ", title).strip()
        if not clean_title or len(clean_title) > 120:
            raise WorkbenchError(400, "INVALID_SESSION_TITLE", "会话标题长度需在 1 至 120 个字符之间")

    if pinned is not None and type(pinned) is not bool:
        raise WorkbenchError(400, "INVALID_SESSION_PIN", "置顶状态必须为布尔值")

    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    with _HISTORY_LOCK, _claim_session_assets(session_id, base_dir):
        session_dir, binding = _require_owned_session_dir(session_id, owner_key=owner, base_dir=base_dir)
        meta = _read_session_meta(session_dir)
        if meta is None or not _has_session_messages_file(session_dir):
            raise WorkbenchError(404, "WORKBENCH_SESSION_NOT_FOUND", "找不到对应的工作台历史记录")
        updated_meta = dict(meta)
        if clean_title is not None:
            updated_meta["title"] = clean_title
            updated_meta["title_custom"] = True
        if pinned is not None:
            updated_meta["pinned"] = pinned
            updated_meta["pinned_at"] = int(time.time() * 1000) if pinned else None
        atomic_write(
            session_dir / "session_meta.json",
            json.dumps(updated_meta, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        return _enrich_session_summary(session_dir, updated_meta, binding)


def list_app_sessions_page(
    app_id: str,
    *,
    owner_key: str | None = None,
    limit: int = DEFAULT_SESSIONS_PAGE_SIZE,
    offset: int = 0,
    query: str = "",
    binding_source: str | None = None,
    has_files: bool = False,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """List paginated persisted sessions for (owner, app_id) with search, filtering, and storage summary."""
    clean_app_id = str(app_id or "").strip()
    if not clean_app_id:
        raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 不能为空")
    clean_source = str(binding_source or "").strip().lower() or None
    if clean_source is not None and clean_source not in _VALID_BINDING_SOURCES:
        raise WorkbenchError(400, "INVALID_BINDING_SOURCE", "历史来源筛选参数无效")

    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    bounded_limit = max(1, min(int(limit or DEFAULT_SESSIONS_PAGE_SIZE), MAX_SESSIONS_PAGE_SIZE))
    bounded_offset = max(0, int(offset or 0))
    query_lower = str(query or "").strip().lower()

    root = _sessions_root(base_dir)
    all_app_dirs: list[Path] = []
    matched: list[dict[str, Any]] = []
    try:
        children = list(root.iterdir())
    except OSError:
        children = []
    for child in children:
        if not child.is_dir() or child.name.startswith("."):
            continue
        binding = _read_binding(child)
        if binding is None or binding["owner"] != owner or binding["app_id"] != clean_app_id:
            continue
        meta = _read_session_meta(child)
        if meta is None or not _has_session_messages_file(child):
            continue
        all_app_dirs.append(child)
        enriched = _enrich_session_summary(child, meta, binding)
        if _matches_session_filters(
            enriched,
            query_lower=query_lower,
            binding_source=clean_source,
            has_files=bool(has_files),
        ):
            matched.append(enriched)

    matched.sort(key=_session_sort_key, reverse=True)
    total = len(matched)
    page_items = matched[bounded_offset : bounded_offset + bounded_limit]
    next_offset = bounded_offset + len(page_items)
    has_more = next_offset < total

    app_total_bytes = 0
    retention_days: int | None = None
    try:
        from .session_storage import _inventory
        from .storage_manager import _policy

        for directory in all_app_dirs:
            try:
                app_total_bytes += int(_inventory(directory).get("total_bytes") or 0)
            except (OSError, WorkbenchError):
                continue
        retention_days = _policy(root, owner).get("retention_days")
    except Exception:
        pass

    return {
        "app_id": clean_app_id,
        "sessions": page_items,
        "total": total,
        "has_more": has_more,
        "next_offset": next_offset,
        "max_sessions": MAX_SESSIONS_PAGE_SIZE,
        "storage_summary": {
            "app_total_bytes": app_total_bytes,
            "retention_days": retention_days,
        },
    }


def list_app_sessions(
    app_id: str,
    *,
    owner_key: str | None = None,
    limit: int = DEFAULT_SESSIONS_PAGE_SIZE,
    offset: int = 0,
    query: str = "",
    binding_source: str | None = None,
    has_files: bool = False,
    base_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """List paginated persisted sessions for (owner, app_id)."""
    return list_app_sessions_page(
        app_id,
        owner_key=owner_key,
        limit=limit,
        offset=offset,
        query=query,
        binding_source=binding_source,
        has_files=has_files,
        base_dir=base_dir,
    )["sessions"]


def _build_verified_history_artifact_url(session_id: str, turn_id: str, artifact_ref: str) -> str:
    if not session_id or not turn_id or not artifact_ref:
        return ""
    qs = urlencode(
        {
            "wb_session_id": session_id,
            "turn_id": turn_id,
            "artifact_ref": artifact_ref,
        }
    )
    return f"/api/genesis/workbench/runtime/history-artifact?{qs}"


def _build_automation_download_url_if_allowed(
    resolved_path: Path,
    *,
    session_dir: Path,
) -> str:
    """Build /api/genesis/automation/download-artifact URL when the path is served by that endpoint."""
    try:
        from jiuwenswarm.genesis_automation.excel_exporter import (
            _ALLOWED_ARCHIVE_SUFFIXES,
            _runs_root,
        )

        if resolved_path.suffix.lower() not in _ALLOWED_ARCHIVE_SUFFIXES:
            return ""
        resolved_session = session_dir.resolve()
        in_session = resolved_path == resolved_session or resolved_session in resolved_path.parents
        in_runs = False
        if not in_session:
            runs_root = _runs_root(None).resolve()
            in_runs = resolved_path == runs_root or runs_root in resolved_path.parents
        if not (in_session or in_runs):
            return ""
        return f"/api/genesis/automation/download-artifact?{urlencode({'file_path': str(resolved_path)})}"
    except Exception:
        return ""


def _resolve_upload_url_to_local_path(session_dir: Path, download_url: str, wb_session_id: str) -> str:
    """Map /api/genesis/workbench/sessions/<sid>/files/uploads/<name> back to its local path when present."""
    prefix = f"/api/genesis/workbench/sessions/{wb_session_id}/files/uploads/"
    if not download_url.startswith(prefix):
        return ""
    rest = download_url[len(prefix) :].split("?", 1)[0].split("#", 1)[0]
    clean_name = Path(unquote(rest).strip()).name
    if not clean_name or ".." in clean_name:
        return ""
    uploads_dir = (session_dir / "uploads").resolve()
    candidate = (uploads_dir / clean_name).resolve()
    if candidate.parent == uploads_dir and candidate.is_file():
        return str(candidate)
    return ""


def _extract_session_deliverables_for_gallery(
    session_dir: Path,
    meta: dict[str, Any],
    *,
    owner_key: str,
    app_id: str,
) -> list[dict[str, Any]]:
    """Extract deliverable entries with live preview URLs and verified local file paths for the gallery."""
    items_folded, _, _, source = _load_folded_messages(session_dir, strict=False)
    if source == "none":
        return _read_session_deliverables(session_dir, meta, max_items=None)
    raw_messages = [msg for _, _, msg in items_folded]

    wb_session_id = str(meta.get("wb_session_id") or session_dir.name)
    annotated = _annotate_message_file_availability(raw_messages, session_dir=session_dir)
    annotated = _annotate_history_evidence(
        annotated,
        session_dir,
        owner_key=owner_key,
        app_id=app_id or None,
    )
    allowed_roots = _allowed_asset_roots(session_dir)

    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    for msg in reversed(annotated):
        if not isinstance(msg, dict) or msg.get("continuedFromSessionId"):
            continue
        turn_id = str(msg.get("runtimeTurnId") or "").strip()[:120]
        msg_ts = int(msg.get("createdAt") or 0)

        def _append_artifact(art: dict[str, Any]) -> None:
            name = Path(str(art.get("filename") or "").strip()).name[:160]
            if not name:
                return
            key = ("artifact", name)
            if key in seen:
                return
            seen.add(key)

            raw_fp = str(art.get("file_path") or "").strip()
            history_ref = str(art.get("historyArtifactRef") or "").strip()
            receipt_sid = str(art.get("receiptSessionId") or wb_session_id).strip()
            integrity = str(art.get("historyIntegrity") or "")
            explicit_missing = art.get("file_exists") is False or integrity == "changed"

            resolved_local_path = ""
            file_exists: bool | None = None
            requires_receipt = False
            if explicit_missing:
                file_exists = False
            elif raw_fp:
                if _is_existing_allowed_file(raw_fp, allowed_roots):
                    resolved_obj = Path(raw_fp).expanduser().resolve()
                    try:
                        rel_in_session = resolved_obj.relative_to(session_dir.resolve())
                        requires_receipt = requires_delivery_receipt(rel_in_session)
                    except ValueError:
                        requires_receipt = False
                    if requires_receipt and not history_ref:
                        # Controlled report without a valid publication receipt (e.g. outdated source policy)
                        # must NOT bypass verified history-artifact checks via automation download-artifact.
                        file_exists = False
                    else:
                        resolved_local_path = str(resolved_obj)
                        file_exists = True
                else:
                    file_exists = False

            download_url = ""
            if not explicit_missing and file_exists is not False:
                if history_ref and turn_id:
                    download_url = _build_verified_history_artifact_url(receipt_sid, turn_id, history_ref)
                if not download_url and not requires_receipt:
                    download_url = _safe_relative_download_url(art.get("download_url"))
                if not download_url and not requires_receipt and resolved_local_path:
                    download_url = _build_automation_download_url_if_allowed(
                        Path(resolved_local_path),
                        session_dir=session_dir,
                    )

            entry: dict[str, Any] = {"filename": name, "kind": "artifact"}
            size_bytes = art.get("size_bytes")
            if isinstance(size_bytes, int) and size_bytes >= 0:
                entry["size_bytes"] = size_bytes
            if download_url:
                entry["download_url"] = download_url
            if resolved_local_path:
                entry["file_path"] = resolved_local_path
            if file_exists is not None:
                entry["file_exists"] = file_exists
            if turn_id:
                entry["turn_id"] = turn_id
            if msg_ts > 0:
                entry["created_at"] = msg_ts
            items.append(entry)

        def _append_attachment(att: dict[str, Any]) -> None:
            name = Path(str(att.get("filename") or "").strip()).name[:160]
            if not name:
                return
            key = ("attachment", name)
            if key in seen:
                return
            seen.add(key)

            download_url = _safe_relative_download_url(att.get("download_url"))
            raw_local = str(att.get("local_path") or "").strip()
            if not raw_local and download_url:
                raw_local = _resolve_upload_url_to_local_path(session_dir, download_url, wb_session_id)

            resolved_local_path = ""
            file_exists: bool | None = None
            if raw_local:
                if _is_existing_allowed_file(raw_local, allowed_roots):
                    resolved_local_path = str(Path(raw_local).expanduser().resolve())
                    file_exists = True
                else:
                    file_exists = False
            elif download_url:
                file_exists = True

            entry: dict[str, Any] = {"filename": name, "kind": "attachment"}
            size_bytes = att.get("size_bytes")
            if isinstance(size_bytes, int) and size_bytes >= 0:
                entry["size_bytes"] = size_bytes
            if download_url:
                entry["download_url"] = download_url
            if resolved_local_path:
                entry["file_path"] = resolved_local_path
            if file_exists is not None:
                entry["file_exists"] = file_exists
            if turn_id:
                entry["turn_id"] = turn_id
            if msg_ts > 0:
                entry["created_at"] = msg_ts
            items.append(entry)

        excel_art = msg.get("excelArtifact")
        if isinstance(excel_art, dict):
            _append_artifact(excel_art)
        arts = msg.get("artifacts")
        if isinstance(arts, list):
            for art in arts:
                if isinstance(art, dict):
                    _append_artifact(art)
        atts = msg.get("attachments")
        if isinstance(atts, list):
            for att in atts:
                if isinstance(att, dict):
                    _append_attachment(att)

    return items


def list_app_deliverables(
    app_id: str,
    *,
    owner_key: str | None = None,
    limit: int = 50,
    offset: int = 0,
    query: str = "",
    binding_source: str | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Aggregate deliverable files and attachments across all owned sessions for an app."""
    clean_app_id = str(app_id or "").strip()
    if not clean_app_id:
        raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 不能为空")
    clean_source = str(binding_source or "").strip().lower() or None
    if clean_source is not None and clean_source not in _VALID_BINDING_SOURCES:
        raise WorkbenchError(400, "INVALID_BINDING_SOURCE", "历史来源筛选参数无效")

    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    bounded_limit = max(1, min(int(limit or 50), MAX_SESSIONS_PAGE_SIZE))
    bounded_offset = max(0, int(offset or 0))
    query_lower = str(query or "").strip().lower()

    root = _sessions_root(base_dir)
    deliverables: list[dict[str, Any]] = []
    try:
        children = list(root.iterdir())
    except OSError:
        children = []
    for child in children:
        if not child.is_dir() or child.name.startswith("."):
            continue
        binding = _read_binding(child)
        if binding is None or binding["owner"] != owner or binding["app_id"] != clean_app_id:
            continue
        meta = _read_session_meta(child)
        if meta is None or not _has_session_messages_file(child):
            continue
        identity = _binding_identity_summary(binding)
        source_val = str(identity.get("binding_source") or "personal")
        if clean_source and source_val != clean_source:
            continue
        entries = _extract_session_deliverables_for_gallery(
            child,
            meta,
            owner_key=owner,
            app_id=clean_app_id,
        )
        for entry in entries:
            item: dict[str, Any] = {
                "wb_session_id": str(meta.get("wb_session_id") or child.name),
                "session_title": str(meta.get("title") or ""),
                "agent_name": str(meta.get("agent_name") or ""),
                "binding_source": source_val,
                "pinned": bool(meta.get("pinned")),
                "filename": str(entry.get("filename") or ""),
                "kind": str(entry.get("kind") or "artifact"),
                "size_bytes": entry.get("size_bytes"),
                "download_url": entry.get("download_url") or "",
                "file_path": entry.get("file_path") or "",
                "turn_id": entry.get("turn_id") or "",
                "updated_at": int(entry.get("created_at") or meta.get("updated_at") or 0),
            }
            if "file_exists" in entry:
                item["file_exists"] = bool(entry["file_exists"])
            if query_lower:
                hay = f"{item['filename']} {item['session_title']} {item['agent_name']}".lower()
                if query_lower not in hay:
                    continue
            deliverables.append(item)

    deliverables.sort(
        key=lambda d: (int(d.get("updated_at") or 0), str(d.get("wb_session_id") or ""), str(d.get("filename") or "")),
        reverse=True,
    )
    total = len(deliverables)
    page_items = deliverables[bounded_offset : bounded_offset + bounded_limit]
    next_offset = bounded_offset + len(page_items)
    return {
        "app_id": clean_app_id,
        "deliverables": page_items,
        "total": total,
        "has_more": next_offset < total,
        "next_offset": next_offset,
    }


def _allowed_asset_roots(session_dir: Path) -> list[Path]:
    """Return trusted local directories allowed for persisted file existence checks."""
    roots: list[Path] = []
    candidates = [session_dir, get_workspace_root_dir()]
    try:
        candidates.append(get_library_root())
    except Exception:
        pass
    try:
        candidates.extend(get_default_downloads_dirs())
    except Exception:
        pass
    for cand in candidates:
        try:
            resolved = cand.resolve()
            if resolved not in roots:
                roots.append(resolved)
        except OSError:
            continue
    return roots


def _is_existing_allowed_file(raw_path: str, allowed_roots: list[Path]) -> bool:
    """Verify file existence strictly inside trusted roots to prevent arbitrary path probing."""
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return False
    try:
        candidate = Path(cleaned).expanduser()
        resolved = candidate.resolve(strict=True)
        if not resolved.is_file():
            return False
        return any(resolved == root or root in resolved.parents for root in allowed_roots)
    except (OSError, ValueError, RuntimeError):
        return False


def _annotate_message_file_availability(
    messages: list[dict[str, Any]],
    *,
    session_dir: Path,
) -> list[dict[str, Any]]:
    """Annotate persisted messages with current disk availability of referenced local files."""
    allowed_roots = _allowed_asset_roots(session_dir)
    stat_cache: dict[str, tuple[bool, int | None]] = {}

    def _check_file(raw_path: str) -> tuple[bool, int | None]:
        cached = stat_cache.get(raw_path)
        if cached is not None:
            return cached
        exists = _is_existing_allowed_file(raw_path, allowed_roots)
        size: int | None = None
        if exists:
            try:
                size = int(Path(raw_path).stat().st_size)
            except OSError:
                size = None
        result = (exists, size)
        stat_cache[raw_path] = result
        return result

    annotated: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        cloned = dict(msg)
        atts = cloned.get("attachments")
        if isinstance(atts, list):
            next_atts = []
            for att in atts:
                if not isinstance(att, dict):
                    continue
                att_copy = dict(att)
                local_path = str(att_copy.get("local_path") or "").strip()
                if local_path:
                    exists, size = _check_file(local_path)
                    att_copy["file_exists"] = exists
                    if exists and not att_copy.get("size_bytes") and size is not None:
                        att_copy["size_bytes"] = size
                next_atts.append(att_copy)
            cloned["attachments"] = next_atts

        arts = cloned.get("artifacts")
        if isinstance(arts, list):
            next_arts = []
            for art in arts:
                if not isinstance(art, dict):
                    continue
                art_copy = dict(art)
                fp = str(art_copy.get("file_path") or "").strip()
                if fp:
                    exists, size = _check_file(fp)
                    art_copy["file_exists"] = exists
                    if exists and not art_copy.get("size_bytes") and size is not None:
                        art_copy["size_bytes"] = size
                next_arts.append(art_copy)
            cloned["artifacts"] = next_arts

        excel_art = cloned.get("excelArtifact")
        if isinstance(excel_art, dict):
            excel_copy = dict(excel_art)
            fp = str(excel_copy.get("file_path") or "").strip()
            if fp:
                exists, size = _check_file(fp)
                excel_copy["file_exists"] = exists
                if exists and not excel_copy.get("size_bytes") and size is not None:
                    excel_copy["size_bytes"] = size
            cloned["excelArtifact"] = excel_copy

        annotated.append(cloned)
    return annotated


def _check_session_write(directory: Path, app_id: str, owner: str, instance_id: str | None) -> None:
    binding = _read_binding(directory)
    if instance_id or (binding and binding.get("session_instance_id")):
        _, binding = read_runtime_session(directory.name, owner, instance_id or "", base_dir=directory.parent)
        if binding["app_id"] != app_id:
            raise WorkbenchError(409, "WORKBENCH_SESSION_TARGET_CHANGED", "会话绑定已变化")
    else:
        ensure_session_binding(directory, app_id=app_id, owner_key=owner)


def requires_delivery_receipt(relative: Path) -> bool:
    """Recognize checked report paths and intermediate data owned by the runtime."""
    parts = relative.parts
    return (parts[:1] == ("outputs",) or parts[:2] == ("work", "datasets")) or (
        len(parts) == 4
        and parts[0] == "artifacts"
        and re.fullmatch(r"run_[a-f0-9]{10}", parts[1]) is not None
        and ((parts[2] == "artifacts" and relative.suffix.lower() == ".xlsx")
             or parts[2:] == ("data", "raw_records.json"))
    )


def snapshot_artifact_evidence(session_dir: Path, artifacts: list[dict[str, Any]]) -> dict[str, str]:
    """Record bounded content digests for local delivery files owned by this session."""
    evidence = {}
    for artifact in artifacts[:24]:
        path = Path(str(artifact.get("file_path") or ""))
        try:
            relative = path.relative_to(session_dir)
            if path.resolve() != path or not path.is_file() or not 0 < path.stat().st_size <= 16 * 1024 * 1024:
                continue
            with path.open("rb") as file:
                data = file.read(16 * 1024 * 1024 + 1)
            if 0 < len(data) <= 16 * 1024 * 1024:
                digest = sha256(data).hexdigest()
                if artifact.get("delivery_sha256", digest) == digest:
                    evidence[relative.as_posix()] = digest
        except (ValueError, OSError, RuntimeError):
            continue
    return evidence


def _valid_publication(event: dict[str, Any]) -> bool:
    sources = event.get("delivery_sources")
    return (
        event.get("event") == "artifact.published" and event.get("source_policy_version") == 2
        and isinstance(sources, dict) and all(
            app and isinstance(origins, list) and origins
            and all(isinstance(origin, str) and origin for origin in origins)
            for app, origins in sources.items()
        )
    )


def _load_turn_journal_evidence(
    session_dir: Path,
) -> tuple[dict[str, dict[str, Any]], set[tuple[str, str]], dict[str, dict[str, str]]]:
    terminal_events: dict[str, dict[str, Any]] = {}
    outdated_sources: set[tuple[str, str]] = set()
    published_files: dict[str, dict[str, str]] = {}
    try:
        with (session_dir / "turns.jsonl").open(encoding="utf-8") as journal:
            for line in journal:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and isinstance(event.get("turn_id"), str):
                    turn_id = event["turn_id"]
                    if event.get("event") == "artifact.published":
                        digests = event.get("artifact_digests")
                        if isinstance(digests, dict):
                            for ref, digest in digests.items():
                                if _valid_publication(event):
                                    outdated_sources.discard((turn_id, ref))
                                    published_files.setdefault(turn_id, {})[ref] = digest
                                else:
                                    outdated_sources.add((turn_id, ref))
                    else:
                        terminal_events[turn_id] = event
    except OSError:
        pass
    return terminal_events, outdated_sources, published_files


def _sanitize_history_recipe_candidate(
    raw: Any,
    expected_app_id: str | None,
) -> dict[str, Any] | None:
    """Validate and sanitize a persisted recipeCandidate for historical preview reuse.

    Only preserves desensitized structural blueprint fields (never business rows or tokens),
    and strictly enforces same-app ownership against the session's bound app_id.
    """
    if not isinstance(raw, dict):
        return None
    cand_app_id = str(raw.get("app_id") or "").strip()
    if not cand_app_id:
        return None
    if expected_app_id and cand_app_id != expected_app_id:
        return None
    suggested_name = str(raw.get("suggested_name") or raw.get("name") or "").strip()[:60]
    if not suggested_name:
        return None
    from .observed_recipes import SaveObservedRecipeRequest

    allowed_req_keys = {
        "app_id", "app_name", "original_prompt", "menu_path", "nav_fingerprint",
        "target_url_path", "target_route_template", "api_url_path", "items_path",
        "page_param", "full_scope", "scope_mode", "fixed_scope_filters", "version",
        "metrics", "deliverables", "field_labels", "exclusions",
        "replace_recipe_id", "expected_digest", "ai_callable", "ai_description",
    }
    req_payload: dict[str, Any] = {"name": suggested_name}
    for key in allowed_req_keys:
        if key in raw and raw[key] is not None:
            req_payload[key] = raw[key]
    try:
        validated = SaveObservedRecipeRequest.model_validate(req_payload)
    except Exception:
        return None
    dumped = validated.model_dump(mode="json", exclude_none=True)
    dumped.pop("name", None)
    raw_labels = raw.get("metric_labels")
    metric_labels = (
        [str(item).strip()[:80] for item in raw_labels if isinstance(item, str) and item.strip()][:10]
        if isinstance(raw_labels, list)
        else []
    )
    return {
        "suggested_name": validated.name,
        **dumped,
        "metric_labels": metric_labels,
    }


def _annotate_history_evidence(
    messages: list[dict[str, Any]],
    session_dir: Path,
    *,
    owner_key: str | None = None,
    app_id: str | None = None,
) -> list[dict[str, Any]]:
    # Browser-provided completion, coverage and file flags are presentation data.
    terminal_events, outdated_sources, published_files = _load_turn_journal_evidence(session_dir)
    source_evidence_cache: dict[
        str,
        tuple[Path, dict[str, dict[str, Any]], set[tuple[str, str]], dict[str, dict[str, str]]] | None,
    ] = {}

    def _resolve_source_evidence(
        source_session_id: str,
    ) -> tuple[Path, dict[str, dict[str, Any]], set[tuple[str, str]], dict[str, dict[str, str]]] | None:
        if not owner_key or not source_session_id or source_session_id == session_dir.name:
            return None
        if source_session_id in source_evidence_cache:
            return source_evidence_cache[source_session_id]
        try:
            src_dir, _ = _require_owned_session_dir(
                source_session_id,
                owner_key=owner_key,
                base_dir=session_dir.parent,
            )
        except WorkbenchError:
            source_evidence_cache[source_session_id] = None
            return None
        loaded = (src_dir, *_load_turn_journal_evidence(src_dir))
        source_evidence_cache[source_session_id] = loaded
        return loaded

    for message in messages:
        if message.get("role") != "assistant":
            continue
        turn_id = message.get("runtimeTurnId")
        continued_from = str(message.get("continuedFromSessionId") or "").strip()
        evidence_dir = session_dir
        msg_terminals = terminal_events
        msg_outdated = outdated_sources
        msg_published = published_files
        if continued_from and continued_from != session_dir.name:
            resolved_src = _resolve_source_evidence(continued_from)
            if resolved_src is not None:
                evidence_dir, msg_terminals, msg_outdated, msg_published = resolved_src
            else:
                msg_terminals, msg_outdated, msg_published = {}, set(), {}
        terminal = msg_terminals.get(turn_id, {}) if isinstance(turn_id, str) else {}
        recorded = terminal.get("event")
        message.pop("verification", None)
        message.pop("collectionView", None)
        message.pop("recovered_dataset_id", None)
        message.pop("verificationCandidate", None)
        message.pop("taskPlan", None)
        message.pop("verifiedInput", None)
        raw_recipe_candidate = message.pop("recipeCandidate", None)
        if recorded == "turn.done" and not continued_from:
            safe_candidate = _sanitize_history_recipe_candidate(raw_recipe_candidate, app_id)
            if safe_candidate is not None:
                message["recipeCandidate"] = safe_candidate
        message["historyVerification"] = "unknown"
        message["historyExecution"] = {
            "turn.done": "ended", "turn.incomplete": "incomplete", "turn.blocked": "blocked",
            "turn.error": "failed", "turn.cancelled": "cancelled", "turn.disconnected": "disconnected",
        }.get(recorded, "unknown")
        message["turnOutcome"] = {
            "turn.error": "failed", "turn.cancelled": "cancelled", "turn.blocked": "blocked",
        }.get(recorded, "incomplete")
        message["canCompileSkill"] = False
        collections = message.get("collections")
        if isinstance(collections, list):
            message["collections"] = _strip_transient_fields({"collections": collections})["collections"]
            for item in message["collections"]:
                if isinstance(item, dict) and isinstance(item.get("coverage"), dict):
                    if item["coverage"].get("status") == "complete":
                        item["coverage"].update(status="unknown", reason="HISTORICAL_COLLECTION")
        for key in ("charts", "chart", "pageTrend", "analysisCharts"):
            charts = message.get(key)
            for chart in charts if isinstance(charts, list) else [charts]:
                if isinstance(chart, dict) and isinstance(chart.get("chart"), dict):
                    chart = chart["chart"]
                if isinstance(chart, dict) and isinstance(chart.get("coverage"), dict):
                    if chart["coverage"].get("status") == "complete":
                        chart["coverage"]["status"] = "unknown"
        saved_evidence = dict(msg_published.get(turn_id, {})) if isinstance(turn_id, str) else {}
        terminal_evidence = terminal.get("artifact_digests")
        if isinstance(terminal_evidence, dict):
            saved_evidence = {**terminal_evidence, **saved_evidence}
        artifacts = message.get("artifacts")
        files = [a for a in artifacts if isinstance(a, dict)] if isinstance(artifacts, list) else []
        if isinstance(message.get("excelArtifact"), dict):
            files.append(message["excelArtifact"])
        current_evidence = snapshot_artifact_evidence(evidence_dir, files) if saved_evidence else {}
        for artifact in files:
            artifact["historyIntegrity"] = "unknown"
            artifact.pop("historyArtifactRef", None)
            try:
                relative = Path(str(artifact.get("file_path") or "")).relative_to(evidence_dir).as_posix()
            except ValueError:
                continue
            if requires_delivery_receipt(Path(relative)) and relative not in msg_published.get(turn_id, {}):
                artifact["file_exists"] = False
                continue
            if (turn_id, relative) in msg_outdated:
                continue
            if relative in saved_evidence:
                unchanged = saved_evidence[relative] == current_evidence.get(relative)
                artifact["historyIntegrity"] = "unchanged" if unchanged else "changed"
                if not unchanged:
                    artifact["file_exists"] = False
                else:
                    artifact["historyArtifactRef"] = relative
    return messages


def read_verified_history_artifact(
    session_id: str, owner: str, turn_id: str, artifact_ref: str,
    *, validate_sources: Callable[[dict[str, list[str]]], None] | None = None,
) -> tuple[bytes, str]:
    """Recheck the saved digest and return those same bytes for historical download."""
    directory, _ = _require_owned_session_dir(session_id, owner_key=owner)
    relative = Path(artifact_ref)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts or len(artifact_ref) > 512:
        raise WorkbenchError(404, "FILE_NOT_FOUND", "未找到可核验的历史文件")
    path = directory / relative
    expected = None
    sources = {}
    legacy_source_policy = requires_delivery_receipt(relative)
    published_digest = None
    try:
        with (directory / "turns.jsonl").open(encoding="utf-8") as journal:
            for line in journal:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("turn_id") == turn_id:
                    digests = event.get("artifact_digests")
                    if isinstance(digests, dict) and isinstance(digests.get(relative.as_posix()), str):
                        expected = digests[relative.as_posix()]
                        if event.get("event") == "artifact.published":
                            sources = event.get("delivery_sources", {})
                            legacy_source_policy = not _valid_publication(event)
                            published_digest = expected
        if published_digest is not None and published_digest != expected:
            raise WorkbenchError(409, "WORKBENCH_ARTIFACT_CHANGED", "历史文件凭据不一致")
        if legacy_source_policy:
            raise WorkbenchError(409, "WORKBENCH_REPORT_REVALIDATION_REQUIRED", "旧报表的来源权限记录不完整，请从原数据集重新生成")
        if not isinstance(expected, str) or path.resolve() != path or not path.is_file():
            raise WorkbenchError(404, "FILE_NOT_FOUND", "未找到可核验的历史文件")
        with path.open("rb") as file:
            data = file.read(16 * 1024 * 1024 + 1)
    except (OSError, RuntimeError) as exc:
        raise WorkbenchError(404, "FILE_NOT_FOUND", "未找到可核验的历史文件") from exc
    if not 0 < len(data) <= 16 * 1024 * 1024 or sha256(data).hexdigest() != expected:
        raise WorkbenchError(409, "WORKBENCH_ARTIFACT_CHANGED", "历史文件内容已变化")
    if validate_sources is not None and sources:
        validate_sources(sources)
    return data, path.name


def get_session_detail(
    wb_session_id: str,
    *,
    owner_key: str | None = None,
    base_dir: Path | None = None,
    limit: int | None = None,
    before_seq: int | None = None,
) -> dict[str, Any]:
    """Load persisted session metadata and paginated folded messages for an owned session."""
    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    effective_limit = (
        MAX_MESSAGES_PER_SESSION
        if limit is None
        else max(1, min(int(limit), MAX_MESSAGES_PAGE_LIMIT))
    )
    with _HISTORY_LOCK:
        session_dir, binding = _require_owned_session_dir(wb_session_id, owner_key=owner, base_dir=base_dir)
        meta = _read_session_meta(session_dir)
        if meta is None or not _has_session_messages_file(session_dir):
            raise WorkbenchError(404, "WORKBENCH_SESSION_NOT_FOUND", "找不到对应的工作台历史记录")
        folded_items, _, _, source = _load_folded_messages(session_dir, strict=True)
        if source == "none":
            raise WorkbenchError(404, "WORKBENCH_SESSION_NOT_FOUND", "找不到对应的工作台历史记录")
    total_messages = len(folded_items)
    if before_seq is not None:
        filtered = [item for item in folded_items if item[0] < before_seq]
    else:
        filtered = folded_items
    page_items = filtered[-effective_limit:] if len(filtered) > effective_limit else filtered
    has_more = len(filtered) > len(page_items)
    oldest_seq = page_items[0][0] if page_items else None
    newest_seq = page_items[-1][0] if page_items else None
    raw_messages = [msg for _, _, msg in page_items]

    enriched_meta = _enrich_session_summary(session_dir, meta, binding)
    messages = _annotate_message_file_availability(
        raw_messages,
        session_dir=session_dir,
    )
    from jiuwenswarm.genesis_workbench.field_clarification import PendingClarificationStore

    clar_store = PendingClarificationStore(session_dir)
    pending_clarification = clar_store.project_public_card(
        clar_store.load(),
        is_original_session=True,
        owner_key=owner,
        app_id=str(binding.get("app_id") or ""),
    )
    return {
        "session": enriched_meta,
        "messages": _annotate_history_evidence(
            messages,
            session_dir,
            owner_key=owner,
            app_id=str(binding.get("app_id") or "") or None,
        ),
        "pagination": {
            "total_messages": total_messages,
            "has_more": has_more,
            "oldest_seq": oldest_seq,
            "newest_seq": newest_seq,
            "limit": effective_limit,
        },
        **({"pending_clarification": pending_clarification} if pending_clarification is not None else {}),
    }


def delete_session(
    wb_session_id: str,
    *,
    owner_key: str | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Delete an owned persisted workbench session along with its stored files."""
    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    root = _sessions_root(base_dir)
    with _HISTORY_LOCK:
        session_dir, binding = _require_owned_session_dir(wb_session_id, owner_key=owner, base_dir=base_dir)
        if session_dir.parent.resolve() != root or session_dir.resolve() != session_dir:
            raise WorkbenchError(403, "INVALID_SESSION_PATH", "会话路径无效")
    from .reload_operations import check_delete

    with claim_execution(wb_session_id, base_dir=root), _claim_session_assets(wb_session_id, root):
        if session_dir.exists():
            check_delete(session_dir)
            _tombstone_session(session_dir)
            shutil.rmtree(session_dir)
    return {"deleted": True, "wb_session_id": wb_session_id, "app_id": binding["app_id"]}


def resolve_session_file(
    wb_session_id: str,
    category: str,
    filename: str,
    *,
    owner_key: str | None = None,
    base_dir: Path | None = None,
) -> tuple[Path, str]:
    """Resolve an owned file under <session_dir>/(uploads|screenshots)/."""
    clean_cat = str(category or "").strip().lower()
    if clean_cat not in _ALLOWED_FILE_CATEGORIES:
        raise WorkbenchError(404, "FILE_NOT_FOUND", "文件分类无效")
    clean_name = Path(str(filename or "").strip()).name
    if not clean_name or clean_name != str(filename or "").strip() or ".." in clean_name:
        raise WorkbenchError(400, "INVALID_FILENAME", "文件名无效")

    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    with _HISTORY_LOCK:
        session_dir, _binding = _require_owned_session_dir(wb_session_id, owner_key=owner, base_dir=base_dir)
        cat_dir = (session_dir / clean_cat).resolve()
        target = (cat_dir / clean_name).resolve()
        if target.parent != cat_dir or not target.is_file():
            raise WorkbenchError(404, "FILE_NOT_FOUND", "历史会话对应的文件不存在或已被清理")
        suffix = target.suffix.lower()
        mime = _IMAGE_EXT_TO_MIME.get(suffix) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return target, mime


def open_session_local_file(
    wb_session_id: str,
    file_path: str,
    *,
    owner_key: str | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Open an owned session deliverable or attachment with the OS default application."""
    cleaned = str(file_path or "").strip()
    if not cleaned:
        raise WorkbenchError(400, "INVALID_FILE_PATH", "文件路径不能为空")
    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    with _HISTORY_LOCK:
        session_dir, _binding = _require_owned_session_dir(wb_session_id, owner_key=owner, base_dir=base_dir)
    allowed_roots = _allowed_asset_roots(session_dir)
    if not _is_existing_allowed_file(cleaned, allowed_roots):
        raise WorkbenchError(404, "FILE_NOT_FOUND", "文件不存在或已被移动")
    target = Path(cleaned).expanduser().resolve(strict=True)
    if is_forbidden_download_suffix(target):
        raise WorkbenchError(403, "FORBIDDEN_FILE_TYPE", "不支持直接打开可执行或脚本文件")
    try:
        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
    except Exception as exc:  # noqa: BLE001
        raise WorkbenchError(500, "OPEN_LOCAL_FILE_FAILED", f"调用系统默认程序打开文件失败：{exc}") from exc
    return {"ok": True, "path": str(target)}


_GENERIC_STEP_RESULTS = frozenset({"浏览器工具执行成功", "执行成功"})
_MAX_HISTORY_CONTENT_CHARS = 1600
_MAX_HISTORY_STEP_SUMMARY_CHARS = 320
_UNKNOWN_WRITE_STATUSES = frozenset({"unknown", "pending_reconcile", "unverified", "ambiguous"})


def _collect_verified_pending_unknown_writes(session_dir: Path) -> list[str]:
    """Read host-persisted automation run/ledger state under session_dir for unresolved writes (G3-07, G3-08)."""
    notes: list[str] = []
    if not session_dir.is_dir():
        return notes
    candidate_dirs = (
        session_dir / "automation_runs",
        session_dir / "runs",
        session_dir / "batches",
    )
    for root in candidate_dirs:
        if not root.is_dir():
            continue
        try:
            files = sorted(root.rglob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            continue
        for fp in files[:16]:
            try:
                if fp.resolve(strict=True) != fp:
                    continue
                payload = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, ValueError, RuntimeError):
                continue
            if not isinstance(payload, dict):
                continue
            run_id = str(payload.get("run_id") or fp.stem)[:32]
            unknown_count = 0
            raw_counts = payload.get("counts")
            if isinstance(raw_counts, dict):
                for key in ("unknown", "pending_reconcile", "unverified", "unknown_rows"):
                    val = raw_counts.get(key)
                    if type(val) is int and val > 0:
                        unknown_count += val
            if unknown_count == 0 and isinstance(payload.get("unknown_rows"), list):
                unknown_count = len(payload["unknown_rows"])
            if unknown_count == 0 and isinstance(payload.get("rows"), list):
                unknown_count = sum(
                    1
                    for row in payload["rows"]
                    if isinstance(row, dict) and str(row.get("status") or "").lower() in _UNKNOWN_WRITE_STATUSES
                )
            run_status = str(payload.get("status") or "").lower()
            if unknown_count > 0:
                notes.append(f"待核对写入:{run_id}({unknown_count}条未知，不可重提)")
            elif run_status in _UNKNOWN_WRITE_STATUSES:
                notes.append(f"未核验执行:{run_id}({run_status})")
            if len(notes) >= 3:
                return notes
    return notes


def _collect_active_waiting_state(session_dir: Path) -> str:
    """Return a concise host-verified waiting-choice notice when an active pending clarification exists."""
    from jiuwenswarm.genesis_workbench.field_clarification import PendingClarificationStore

    store = PendingClarificationStore(session_dir)
    rec = store.load()
    if not isinstance(rec, dict) or rec.get("status") != "pending" or store.is_expired(rec):
        return ""
    labels = [
        str(o.get("label") or "").strip()
        for o in (rec.get("options") or [])[:4]
        if isinstance(o, dict) and str(o.get("label") or "").strip()
    ]
    if labels:
        return f"待用户选择字段:{'/'.join(labels)}"
    q = re.sub(r"\s+", " ", str(rec.get("question") or "").strip())[:60]
    return f"待用户确认:{q}" if q else ""


def _trim_segment(text: str, limit: int) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if limit <= 0 or not clean:
        return ""
    if len(clean) <= limit:
        return clean
    if limit <= 1:
        return clean[:limit]
    return clean[: limit - 1].rstrip() + "…"


def build_priority_history_summary(
    raw_trace: Any = None,
    *,
    pending_unknown_writes: list[str] | None = None,
    waiting_choice: str | None = None,
    pause_reason: str | None = None,
    goal_summary: str | None = None,
    max_chars: int = _MAX_HISTORY_STEP_SUMMARY_CHARS,
) -> str:
    """Build a bounded <=320-char factual summary preserving key facts by strict 4-tier priority (G3-07, G3-08).

    Priority tiers:
      1. Verified pending unknown writes / unverified batches (never displaced by step logs)
      2. Active waiting user choice or explicit pause reason
      3. Recent executed steps (tail-first so latest progress survives truncation, deduped)
      4. Goal / background summary (filled only if budget remains)
    """
    budget = max(32, int(max_chars))
    segments: list[str] = []
    remaining = budget

    def _append_seg(seg: str) -> None:
        nonlocal remaining
        clean = re.sub(r"\s+", " ", str(seg or "")).strip()
        if not clean or remaining <= 0:
            return
        sep = " | " if segments else ""
        if len(sep) >= remaining:
            return
        avail = remaining - len(sep)
        fitted = _trim_segment(clean, avail)
        if fitted:
            segments.append(fitted)
            remaining -= len(sep) + len(fitted)

    # Tier 1: Host-verified unresolved/unknown writes (highest priority)
    unknown_items = [
        re.sub(r"\s+", " ", str(item or "")).strip()
        for item in (pending_unknown_writes or [])
        if str(item or "").strip()
    ]
    if unknown_items:
        _append_seg("; ".join(unknown_items[:3]))

    # Tier 2: Active waiting choice / pause reason
    wait_parts: list[str] = []
    if waiting_choice and str(waiting_choice).strip():
        wait_parts.append(str(waiting_choice).strip())
    if pause_reason and str(pause_reason).strip():
        wait_parts.append(f"暂停:{str(pause_reason).strip()}")
    if wait_parts:
        _append_seg("; ".join(wait_parts))

    # Tier 3: Recent executed steps (tail-first, consecutive duplicates collapsed)
    step_entries: list[str] = []
    if isinstance(raw_trace, list):
        for item in raw_trace:
            if not isinstance(item, dict):
                continue
            label = re.sub(r"\s+", " ", str(item.get("label") or item.get("type") or "").strip())[:52]
            if not label:
                continue
            status = str(item.get("status") or "").strip().lower()
            raw_result = re.sub(r"\s+", " ", str(item.get("result") or "").strip())[:64]
            detail = ""
            if raw_result and raw_result not in _GENERIC_STEP_RESULTS and raw_result != label:
                detail = raw_result
            elif status == "error":
                detail = "失败"
            elif status == "skipped":
                detail = "已中止"
            elif status == "waiting_approval":
                detail = "待确认"
            entry = f"{label}({detail})" if detail else label
            if step_entries and step_entries[-1] == entry:
                continue
            step_entries.append(entry)

    if step_entries and remaining > 8:
        sep_len = 3 if segments else 0
        step_budget = remaining - sep_len
        if step_budget > 6:
            # Select tail-first (newest steps first), then restore chronological order
            chosen_rev: list[str] = []
            used = 0
            for entry in reversed(step_entries):
                arrow_len = 3 if chosen_rev else 0
                if used + arrow_len + len(entry) <= step_budget:
                    chosen_rev.append(entry)
                    used += arrow_len + len(entry)
                elif not chosen_rev:
                    chosen_rev.append(_trim_segment(entry, step_budget))
                    break
                else:
                    omitted_count = len(step_entries) - len(chosen_rev)
                    prefix = f"…前{omitted_count}步→"
                    if used + len(prefix) <= step_budget:
                        chosen_rev.append(prefix[:-1])
                    break
            step_text = " → ".join(reversed(chosen_rev))
            _append_seg(step_text)

    # Tier 4: Goal / background (lowest priority, only if budget remains)
    if goal_summary and str(goal_summary).strip() and remaining > 12:
        _append_seg(f"目标:{str(goal_summary).strip()}")

    result = " | ".join(segments)
    if len(result) > budget:
        result = _trim_segment(result, budget)
    return result


def _summarize_step_trace(raw_trace: Any, *, max_steps: int = 6) -> str:
    """Build a compact, bounded summary of executed steps for cold-start context recovery."""
    del max_steps  # Tail-first priority packing handles variable trace lengths within 320 chars.
    return build_priority_history_summary(raw_trace, max_chars=_MAX_HISTORY_STEP_SUMMARY_CHARS)


def _is_existing_session_file(session_dir: Path, raw_path: str) -> bool:
    """Verify a persisted artifact file still exists within session_dir (prevents expired/foreign paths, G3-08)."""
    clean = str(raw_path or "").strip()
    if not clean:
        return False
    try:
        resolved_root = session_dir.resolve(strict=True)
        candidate = Path(clean).resolve(strict=True)
        return candidate.is_file() and candidate.is_relative_to(resolved_root)
    except (OSError, ValueError, RuntimeError):
        return False


def load_recent_history_turns(
    session_dir: Path,
    *,
    limit: int = 12,
    include_file_paths: bool = True,
    exclude_turn_id: str | None = None,
) -> list[dict[str, Any]]:
    """Read compact recent messages from disk so a cold-restarted DeepAgent can resume seamlessly."""
    folded_items, _, _, source = _load_folded_messages(session_dir, strict=False)
    if source == "none":
        return []
    clean_exclude = str(exclude_turn_id or "").strip()
    raw = [
        msg
        for _, _, msg in folded_items
        if not (clean_exclude and str(msg.get("runtimeTurnId") or "").strip() == clean_exclude)
    ]

    verified_unknown_writes = _collect_verified_pending_unknown_writes(session_dir)
    active_waiting = _collect_active_waiting_state(session_dir)
    turns: list[dict[str, Any]] = []
    sliced = raw[-max(1, limit):]
    last_assistant_idx = max(
        (idx for idx, m in enumerate(sliced) if isinstance(m, dict) and str(m.get("role") or "") == "assistant"),
        default=-1,
    )

    for idx, msg in enumerate(sliced):
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        if role not in {"user", "assistant"}:
            continue
        content = str(msg.get("content") or "").strip()[:_MAX_HISTORY_CONTENT_CHARS]
        is_continued = bool(msg.get("continuedFromSessionId"))
        emit_paths = include_file_paths and not is_continued
        files: list[str] = []
        for att in msg.get("attachments") or []:
            if isinstance(att, dict) and att.get("filename"):
                files.append(f"附件:{att['filename']}")
        for art in msg.get("artifacts") or []:
            if isinstance(art, dict) and art.get("filename"):
                raw_fp = str(art.get("file_path") or "")
                fp = raw_fp if (emit_paths and _is_existing_session_file(session_dir, raw_fp)) else ""
                files.append(f"产物:{art['filename']}({fp})" if fp else f"产物:{art['filename']}")
        excel_art = msg.get("excelArtifact")
        if isinstance(excel_art, dict) and excel_art.get("filename"):
            raw_fp = str(excel_art.get("file_path") or "")
            fp = raw_fp if (emit_paths and _is_existing_session_file(session_dir, raw_fp)) else ""
            files.append(f"Excel:{excel_art['filename']}({fp})" if fp else f"Excel:{excel_art['filename']}")
        steps = ""
        if role == "assistant":
            pause_reason = str(msg.get("errorCode") or msg.get("errorDetailKey") or "").strip() or None
            is_latest_assistant = idx == last_assistant_idx
            steps = build_priority_history_summary(
                msg.get("stepTrace"),
                pending_unknown_writes=verified_unknown_writes if is_latest_assistant else None,
                waiting_choice=active_waiting if is_latest_assistant else None,
                pause_reason=pause_reason,
                max_chars=_MAX_HISTORY_STEP_SUMMARY_CHARS,
            )
            # G3-08: Never allow unverified model completion claims to mask host-verified pending unknown writes!
            if is_latest_assistant and verified_unknown_writes and content:
                content = f"[宿主事实提示：以下记录含待核对写入，历史文本不可当作最终业务生效依据] {content}"[:_MAX_HISTORY_CONTENT_CHARS]
        if content or files or steps:
            turn: dict[str, Any] = {"role": role, "content": content, "files": files}
            if steps:
                turn["steps"] = steps
            if is_continued:
                turn["continued"] = True
            turns.append(turn)

    # If the session has host-verified pending unknown writes or waiting choice but no assistant turn in the slice,
    # append a synthetic host-fact assistant turn so cold-start & fallback paths never drop Tier 1/2 facts.
    if (verified_unknown_writes or active_waiting) and last_assistant_idx == -1:
        host_summary = build_priority_history_summary(
            None,
            pending_unknown_writes=verified_unknown_writes,
            waiting_choice=active_waiting,
            max_chars=_MAX_HISTORY_STEP_SUMMARY_CHARS,
        )
        if host_summary:
            turns.append({"role": "assistant", "content": "[宿主事实摘要]", "files": [], "steps": host_summary})
    return turns


def load_owned_continuation_history_turns(
    source_session_id: str,
    *,
    owner_key: str,
    app_id: str,
    limit: int = 12,
    base_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Authorize and load read-only historical turns to seed a newly forked continuation session.

    Enforces owner and app_id boundaries on disk and strips source-session file paths so a
    forked session inherits conversational intent without gaining cross-session filesystem paths.
    """
    clean_id = validate_session_id(source_session_id)
    clean_app_id = str(app_id or "").strip()
    if not clean_app_id:
        raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 不能为空")
    with _HISTORY_LOCK:
        source_dir = _resolve_session_dir(clean_id, base_dir=base_dir, create=False)
        if not source_dir.exists():
            return []
        binding = _read_binding(source_dir)
        if binding is None or binding["owner"] != owner_key:
            raise WorkbenchError(403, "WORKBENCH_CONTINUATION_FORBIDDEN", "无权承接该历史会话")
        meta = _read_session_meta(source_dir) or {}
        source_app_id = str(binding.get("app_id") or meta.get("app_id") or "").strip()
        if source_app_id != clean_app_id:
            raise WorkbenchError(403, "WORKBENCH_CONTINUATION_FORBIDDEN", "不能跨应用承接历史会话")
        return load_recent_history_turns(source_dir, limit=limit, include_file_paths=False)


def resolve_mentioned_open_tabs(
    user_prompt: str,
    open_tabs: list[dict[str, Any]] | None,
    referenced_tabs: list[dict[str, Any]] | None = None,
    *,
    current_app_id: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Identify @<system_name> mentions strictly among currently open tabs and merge into referenced_tabs.

    Returns:
        (merged_referenced_tabs, newly_or_explicitly_mentioned_tabs)
    """
    prompt = str(user_prompt or "")
    existing_refs: list[dict[str, Any]] = [
        dict(item) for item in (referenced_tabs or []) if isinstance(item, dict) and str(item.get("app_id") or "").strip()
    ]
    if not prompt or "@" not in prompt or not isinstance(open_tabs, list) or not open_tabs:
        return existing_refs[:MAX_REFERENCED_TABS], []

    candidates: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for tab in open_tabs:
        if not isinstance(tab, dict):
            continue
        app_id = str(tab.get("app_id") or tab.get("appId") or "").strip()
        title = str(tab.get("title") or "").strip()
        url = str(tab.get("url") or "").strip()
        if not app_id or not title or app_id == current_app_id or app_id in seen_ids:
            continue
        seen_ids.add(app_id)
        candidates.append({"app_id": app_id, "title": title, "url": url})

    if not candidates:
        return existing_refs[:MAX_REFERENCED_TABS], []

    # Longest title first prevents shorter prefixes from stealing longer system names.
    candidates.sort(key=lambda item: len(item["title"]), reverse=True)
    prompt_lower = prompt.lower()
    mentioned: list[dict[str, str]] = []
    mentioned_ids: set[str] = set()

    boundary_after = frozenset(" \t\r\n,，.。;；:：!！?？、()（）[]【】\"'<>")
    pos = 0
    while True:
        at_idx = prompt_lower.find("@", pos)
        if at_idx < 0:
            break
        # Ignore emails like user@example.com where an ASCII word char precedes '@'.
        if at_idx > 0 and (prompt[at_idx - 1].isascii() and (prompt[at_idx - 1].isalnum() or prompt[at_idx - 1] in "._-")):
            pos = at_idx + 1
            continue
        rest_lower = prompt_lower[at_idx + 1:]
        matched_tab: dict[str, str] | None = None
        for cand in candidates:
            title_lower = cand["title"].lower()
            if rest_lower.startswith(title_lower):
                end_idx = at_idx + 1 + len(cand["title"])
                # Allow Chinese/punctuation/whitespace/end-of-string immediately after the system name.
                if end_idx >= len(prompt) or prompt[end_idx] in boundary_after or not prompt[end_idx].isascii():
                    matched_tab = cand
                    break
        if matched_tab is not None:
            if matched_tab["app_id"] not in mentioned_ids:
                mentioned_ids.add(matched_tab["app_id"])
                mentioned.append(matched_tab)
            pos = at_idx + 1 + len(matched_tab["title"])
        else:
            pos = at_idx + 1

    if not mentioned:
        return existing_refs[:MAX_REFERENCED_TABS], []

    merged_by_id: dict[str, dict[str, Any]] = {}
    for ref in existing_refs:
        merged_by_id[str(ref["app_id"])] = ref
    for tab in mentioned:
        if tab["app_id"] not in merged_by_id and len(merged_by_id) < MAX_REFERENCED_TABS:
            merged_by_id[tab["app_id"]] = {
                "app_id": tab["app_id"],
                "title": tab["title"],
                **({"url": tab["url"]} if tab["url"] else {}),
                "mentioned_by_at": True,
            }
        elif tab["app_id"] in merged_by_id:
            merged_by_id[tab["app_id"]]["mentioned_by_at"] = True

    return list(merged_by_id.values())[:MAX_REFERENCED_TABS], mentioned


def session_storage_for_owner(
    session_id: str, *, cleanup: bool, preview: str | None = None,
) -> dict[str, int | str]:
    """Resolve and recheck ownership, including when a preview predates an account switch."""
    from .session_storage import cleanup_session_storage, preview_storage

    owner = resolve_active_owner_key()
    directory, _ = _require_owned_session_dir(session_id, owner_key=owner)
    if cleanup:
        if not isinstance(preview, str) or not preview:
            raise WorkbenchError(409, "STORAGE_CHANGED", "Refresh the inventory")
        with claim_desktop(directory.parent):
            result = cleanup_session_storage(directory, expected=preview, owner=owner)
    else:
        result = preview_storage(directory)
    assert_active_owner(owner)
    return result
