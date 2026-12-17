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
import threading
import time
from typing import Any, Iterator
from urllib.parse import quote

import portalocker

from jiuwenswarm.common.config_persistence import atomic_write
from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_auth.oidc import get_genesis_auth_service
from jiuwenswarm.genesis_library.storage import get_library_root
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.file_parser import get_default_downloads_dirs

logger = logging.getLogger(__name__)

MAX_SESSIONS_PER_APP = 5
MAX_MESSAGES_PER_SESSION = 80
MAX_UPLOAD_FILE_BYTES = 8 * 1024 * 1024
MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024
MAX_REFERENCED_TABS = 4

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
        directory.mkdir(parents=True, exist_ok=True)
    if directory.exists() and directory.resolve() != directory:
        raise WorkbenchError(403, "INVALID_SESSION_PATH", "会话路径无效")
    return directory


def _read_binding(session_dir: Path) -> dict[str, str] | None:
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
        return {"owner": owner, "app_id": app_id}
    except (OSError, ValueError, TypeError, RuntimeError):
        return None


def ensure_session_binding(
    session_dir: Path,
    *,
    app_id: str,
    owner_key: str,
) -> None:
    clean_app = str(app_id or "").strip()
    if not clean_app:
        raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 不能为空")
    binding_path = session_dir / "binding.json"
    expected = {"app_id": clean_app, "owner": owner_key}
    lock_path = _session_lock_path(session_dir.parent, session_dir.name, "binding")
    try:
        with portalocker.Lock(str(lock_path), mode="a", timeout=0, fail_when_locked=True):
            if binding_path.exists():
                if _read_binding(session_dir) != expected:
                    raise WorkbenchError(403, "WORKBENCH_SESSION_FORBIDDEN", "该工作台会话属于其他账号或应用")
            else:
                if (session_dir / "turns.jsonl").exists() or (session_dir / "work" / "datasets").exists():
                    raise WorkbenchError(403, "WORKBENCH_SESSION_FORBIDDEN", "历史工作台会话缺少归属绑定")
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
) -> dict[str, str]:
    """Persist an uploaded attachment into <session_dir>/uploads/ for history retention."""
    if len(raw_bytes) > MAX_UPLOAD_FILE_BYTES:
        raise WorkbenchError(413, "FILE_TOO_LARGE", "单个附件大小超出限制")
    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    stored_name = session_upload_filename(attachment_id, filename)
    with _HISTORY_LOCK:
        session_dir = _resolve_session_dir(wb_session_id, base_dir=base_dir, create=True)
        ensure_session_binding(session_dir, app_id=app_id, owner_key=owner)
        uploads_dir = session_dir / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        target = uploads_dir / stored_name
        if target.parent.resolve() != uploads_dir.resolve():
            raise WorkbenchError(403, "INVALID_FILE_PATH", "附件存储路径无效")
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
                        if not target.exists():
                            atomic_write(target, raw)
                        shot_copy["dataUrl"] = build_session_file_url(
                            wb_session_id,
                            "screenshots",
                            stored_name,
                        )
                        shot_copy["stored_path"] = str(target.resolve())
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
    """Return (attachment_count, artifact_count) across all messages in a session."""
    attachments = 0
    artifacts = 0
    for msg in messages:
        if not isinstance(msg, dict):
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


def _prune_app_sessions_unlocked(
    *,
    owner_key: str,
    app_id: str,
    keep_limit: int = MAX_SESSIONS_PER_APP,
    protect_session_id: str = "",
    base_dir: Path | None = None,
) -> list[str]:
    """Keep at most `keep_limit` most recently updated sessions for (owner_key, app_id)."""
    root = _sessions_root(base_dir)
    matching: list[tuple[int, str, Path]] = []
    for child in root.iterdir():
        if not child.is_dir():
            continue
        binding = _read_binding(child)
        if binding is None or binding["owner"] != owner_key or binding["app_id"] != app_id:
            continue
        meta = _read_session_meta(child)
        if meta is None:
            # Skip uninitialized runtime directories without saved messages unless stale.
            continue
        updated_at = int(meta.get("updated_at") or 0)
        matching.append((updated_at, child.name, child))

    matching.sort(key=lambda item: (item[0], item[1]), reverse=True)
    kept: list[tuple[int, str, Path]] = []
    evicted: list[Path] = []
    for item in matching:
        if len(kept) < keep_limit or item[1] == protect_session_id:
            kept.append(item)
        else:
            evicted.append(item[2])
    # If protecting a session pushed kept above limit, drop the oldest non-protected entry.
    while len(kept) > keep_limit:
        drop_idx = next(
            (idx for idx in range(len(kept) - 1, -1, -1) if kept[idx][1] != protect_session_id),
            None,
        )
        if drop_idx is None:
            break
        evicted.append(kept.pop(drop_idx)[2])

    removed_ids: list[str] = []
    for stale_dir in evicted:
        try:
            with claim_session_activity(stale_dir.name, base_dir=root):
                if stale_dir.parent.resolve() == root and stale_dir.resolve() == stale_dir:
                    shutil.rmtree(stale_dir, ignore_errors=False)
                    removed_ids.append(stale_dir.name)
        except WorkbenchError as exc:
            logger.debug("[workbench_history] Kept session %s (%s)", stale_dir.name, exc.code)
        except OSError as exc:
            logger.debug("[workbench_history] Failed to prune stale session %s (%s)", stale_dir.name, exc)
    return removed_ids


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
    keep_limit: int = MAX_SESSIONS_PER_APP,
) -> dict[str, Any]:
    """Persist messages and metadata for a workbench session and enforce per-app retention."""
    session_id = validate_session_id(wb_session_id)
    clean_app_id = str(app_id or "").strip()
    if not clean_app_id:
        raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 不能为空")
    if not isinstance(messages, list):
        raise WorkbenchError(400, "INVALID_MESSAGES", "消息列表格式无效")
    bounded_messages = [m for m in messages if isinstance(m, dict)][-MAX_MESSAGES_PER_SESSION:]
    if not bounded_messages:
        raise WorkbenchError(400, "EMPTY_SESSION", "空会话无需持久化")

    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    now_ms = int(time.time() * 1000)

    with _HISTORY_LOCK:
        session_dir = _resolve_session_dir(session_id, base_dir=base_dir, create=True)
        ensure_session_binding(session_dir, app_id=clean_app_id, owner_key=owner)
        previous_meta = _read_session_meta(session_dir) or {}
        sanitized_messages, screenshot_count = _externalize_screenshots(
            bounded_messages,
            wb_session_id=session_id,
            session_dir=session_dir,
        )
        attachment_count, artifact_count = _count_session_assets(sanitized_messages)

        prev_refs = _normalize_referenced_apps(previous_meta.get("referenced_apps"))
        next_refs = _normalize_referenced_apps(referenced_apps)
        merged_refs_map = {item["app_id"]: item for item in prev_refs}
        for item in next_refs:
            merged_refs_map[item["app_id"]] = item
        merged_refs = list(merged_refs_map.values())[:MAX_REFERENCED_TABS]

        first_msg_ts = int(sanitized_messages[0].get("createdAt") or now_ms)
        created_at = int(previous_meta.get("created_at") or first_msg_ts)
        meta: dict[str, Any] = {
            "wb_session_id": session_id,
            "app_id": clean_app_id,
            "app_name": str(app_name or previous_meta.get("app_name") or clean_app_id).strip()[:120],
            "agent_id": str(agent_id or previous_meta.get("agent_id") or "default-general").strip()[:80],
            "agent_name": str(agent_name or previous_meta.get("agent_name") or "").strip()[:120],
            "title": _derive_session_title(sanitized_messages, fallback_title=title or str(previous_meta.get("title") or "")),
            "message_count": len(sanitized_messages),
            "attachment_count": attachment_count,
            "artifact_count": artifact_count,
            "screenshot_count": screenshot_count,
            "referenced_apps": merged_refs,
            "created_at": created_at,
            "updated_at": now_ms,
        }

        atomic_write(
            session_dir / "messages.json",
            json.dumps(sanitized_messages, ensure_ascii=False).encode("utf-8"),
        )
        atomic_write(
            session_dir / "session_meta.json",
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        pruned_ids = _prune_app_sessions_unlocked(
            owner_key=owner,
            app_id=clean_app_id,
            keep_limit=max(1, min(keep_limit, MAX_SESSIONS_PER_APP)),
            protect_session_id=session_id,
            base_dir=base_dir,
        )

    return {"session": meta, "messages": sanitized_messages, "pruned_session_ids": pruned_ids}


def list_app_sessions(
    app_id: str,
    *,
    owner_key: str | None = None,
    limit: int = MAX_SESSIONS_PER_APP,
    base_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """List up to `limit` most recently updated persisted sessions for (owner, app_id)."""
    clean_app_id = str(app_id or "").strip()
    if not clean_app_id:
        raise WorkbenchError(400, "INVALID_APP_ID", "应用 ID 不能为空")
    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    bounded_limit = max(1, min(int(limit or MAX_SESSIONS_PER_APP), MAX_SESSIONS_PER_APP))

    root = _sessions_root(base_dir)
    items: list[dict[str, Any]] = []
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
        if meta is None or not (child / "messages.json").is_file():
            continue
        items.append(meta)
    items.sort(key=lambda item: (int(item.get("updated_at") or 0), str(item.get("wb_session_id") or "")), reverse=True)
    return items[:bounded_limit]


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


def get_session_detail(
    wb_session_id: str,
    *,
    owner_key: str | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Load persisted session metadata and messages for an owned session."""
    owner = owner_key if owner_key is not None else resolve_active_owner_key()
    with _HISTORY_LOCK:
        session_dir, _binding = _require_owned_session_dir(wb_session_id, owner_key=owner, base_dir=base_dir)
        meta = _read_session_meta(session_dir)
        messages_path = session_dir / "messages.json"
        if meta is None or not messages_path.is_file():
            raise WorkbenchError(404, "WORKBENCH_SESSION_NOT_FOUND", "找不到对应的工作台历史记录")
        try:
            raw_messages = json.loads(messages_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkbenchError(500, "CORRUPTED_SESSION_HISTORY", "读取历史聊天记录失败") from exc
    messages = _annotate_message_file_availability(
        raw_messages if isinstance(raw_messages, list) else [],
        session_dir=session_dir,
    )
    return {"session": meta, "messages": messages}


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
    with claim_session_activity(wb_session_id, base_dir=root):
        if session_dir.exists():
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


_GENERIC_STEP_RESULTS = frozenset({"浏览器工具执行成功", "执行成功"})
_MAX_HISTORY_CONTENT_CHARS = 1600
_MAX_HISTORY_STEP_SUMMARY_CHARS = 320


def _summarize_step_trace(raw_trace: Any, *, max_steps: int = 6) -> str:
    """Build a compact, bounded summary of executed steps for cold-start context recovery."""
    if not isinstance(raw_trace, list) or not raw_trace:
        return ""
    entries: list[str] = []
    for item in raw_trace:
        if not isinstance(item, dict):
            continue
        label = re.sub(r"\s+", " ", str(item.get("label") or item.get("type") or "").strip())[:60]
        if not label:
            continue
        status = str(item.get("status") or "").strip().lower()
        raw_result = re.sub(r"\s+", " ", str(item.get("result") or "").strip())[:80]
        detail = ""
        if raw_result and raw_result not in _GENERIC_STEP_RESULTS and raw_result != label:
            detail = raw_result
        elif status == "error":
            detail = "失败"
        elif status == "skipped":
            detail = "已中止"
        entry = f"{label}({detail})" if detail else label
        if entries and entries[-1] == entry:
            continue
        entries.append(entry)
    if not entries:
        return ""
    if len(entries) > max_steps:
        omitted = len(entries) - max_steps
        entries = [*entries[: max_steps - 2], f"…略去{omitted}步…", *entries[-2:]]
    summary = " → ".join(entries)
    if len(summary) > _MAX_HISTORY_STEP_SUMMARY_CHARS:
        summary = summary[: _MAX_HISTORY_STEP_SUMMARY_CHARS - 1].rstrip() + "…"
    return summary


def load_recent_history_turns(session_dir: Path, *, limit: int = 12) -> list[dict[str, Any]]:
    """Read compact recent messages from disk so a cold-restarted DeepAgent can resume seamlessly."""
    messages_path = session_dir / "messages.json"
    try:
        if not messages_path.is_file() or messages_path.resolve(strict=True) != messages_path:
            return []
        raw = json.loads(messages_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RuntimeError):
        return []
    if not isinstance(raw, list):
        return []
    turns: list[dict[str, Any]] = []
    for msg in raw[-max(1, limit):]:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        if role not in {"user", "assistant"}:
            continue
        content = str(msg.get("content") or "").strip()[:_MAX_HISTORY_CONTENT_CHARS]
        files: list[str] = []
        for att in msg.get("attachments") or []:
            if isinstance(att, dict) and att.get("filename"):
                files.append(f"附件:{att['filename']}")
        for art in msg.get("artifacts") or []:
            if isinstance(art, dict) and art.get("filename"):
                fp = str(art.get("file_path") or "")
                files.append(f"产物:{art['filename']}({fp})" if fp else f"产物:{art['filename']}")
        excel_art = msg.get("excelArtifact")
        if isinstance(excel_art, dict) and excel_art.get("filename"):
            fp = str(excel_art.get("file_path") or "")
            files.append(f"Excel:{excel_art['filename']}({fp})" if fp else f"Excel:{excel_art['filename']}")
        steps = _summarize_step_trace(msg.get("stepTrace")) if role == "assistant" else ""
        if content or files or steps:
            turn: dict[str, Any] = {"role": role, "content": content, "files": files}
            if steps:
                turn["steps"] = steps
            turns.append(turn)
    return turns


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
