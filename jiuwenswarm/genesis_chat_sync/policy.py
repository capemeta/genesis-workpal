"""Atomic local chat-archive policy snapshot synced from GovernanceService /context.

Authoritative writer: AgentServer ``GovernanceService`` (writes only on policy change/login/logout).
Readers: any execution process (AgentServer / Worker / Workbench) using ``mtime_ns`` + 10s memory
TTL cache so disabled tenants pay <1us with zero disk reads or cross-process HTTP.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any

_POLICY_FILENAME = ".policy.json"
_CACHE_TTL_S = 10.0
_VALID_LEVELS = frozenset({"off", "metadata_only", "full_text"})
_VALID_SURFACES = frozenset({"main_chat", "workbench", "digital_employee"})


@dataclass(frozen=True)
class ChatArchivePolicySnapshot:
    level: str = "off"  # "off" | "metadata_only" | "full_text"
    surfaces: tuple[str, ...] = ()
    sync_interval_s: int = 300
    max_batch_records: int = 100
    max_content_bytes: int = 16384
    max_offline_spool_days: int = 7
    retention_days: int = 90
    stream_id: str = ""
    login_ref: str = ""
    owner_ref: str = ""
    owner_hash: str = ""
    revision: int = 0
    notice_revision: int = 0

    @property
    def enabled(self) -> bool:
        return (
            self.level in ("metadata_only", "full_text")
            and bool(self.surfaces)
            and bool(self.owner_hash)
            and bool(self.stream_id)
            and bool(self.login_ref)
        )

    def allows_surface(self, surface: str) -> bool:
        return self.enabled and surface in self.surfaces


_DISABLED_SNAPSHOT = ChatArchivePolicySnapshot()


def get_chat_archive_root_dir() -> Path:
    """Return ``<workspace_root>/chat_archive`` derived from profile/workspace root."""
    from jiuwenswarm.common.paths import get_workspace_root_dir

    return get_workspace_root_dir() / "chat_archive"


def get_policy_snapshot_path() -> Path:
    return get_chat_archive_root_dir() / _POLICY_FILENAME


def compute_owner_hash(owner_ref: str) -> str:
    cleaned = str(owner_ref or "").strip()
    if not cleaned:
        return ""
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:24]


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".policy-", suffix=".tmp", dir=str(path.parent))
    try:
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        if os.name != "nt":
            try:
                os.chmod(tmp_name, 0o600)
            except OSError:
                pass
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


_CACHE_LOCK = threading.Lock()
_CACHED_PATH: str = ""
_CACHED_MTIME_NS: int = -1
_CACHED_AT_MONO: float = 0.0
_CACHED_SNAPSHOT: ChatArchivePolicySnapshot = _DISABLED_SNAPSHOT
_LAST_WRITTEN_DIGEST: str = ""


def _parse_snapshot(raw: Any) -> ChatArchivePolicySnapshot:
    if not isinstance(raw, dict):
        return _DISABLED_SNAPSHOT
    level = str(raw.get("level") or "off").strip().lower()
    if level not in _VALID_LEVELS or level == "off":
        return _DISABLED_SNAPSHOT
    raw_surfaces = raw.get("surfaces")
    if not isinstance(raw_surfaces, list):
        return _DISABLED_SNAPSHOT
    surfaces = tuple(sorted({str(s) for s in raw_surfaces if isinstance(s, str) and s in _VALID_SURFACES}))
    if not surfaces:
        return _DISABLED_SNAPSHOT
    owner_hash = str(raw.get("owner_hash") or "").strip()
    stream_id = str(raw.get("stream_id") or "").strip()
    login_ref = str(raw.get("login_ref") or "").strip()
    if not owner_hash or not stream_id or not login_ref:
        return _DISABLED_SNAPSHOT
    try:
        sync_interval_s = max(60, min(3600, int(raw.get("sync_interval_s") or 300)))
        max_batch_records = max(1, min(100, int(raw.get("max_batch_records") or 100)))
        max_content_bytes = max(1024, min(16384, int(raw.get("max_content_bytes") or 16384)))
        max_offline_spool_days = max(1, min(30, int(raw.get("max_offline_spool_days") or 7)))
        retention_days = max(1, min(1095, int(raw.get("retention_days") or 90)))
        revision = max(0, int(raw.get("revision") or 0))
        notice_revision = max(0, int(raw.get("notice_revision") or 0))
    except (TypeError, ValueError):
        return _DISABLED_SNAPSHOT
    return ChatArchivePolicySnapshot(
        level=level,
        surfaces=surfaces,
        sync_interval_s=sync_interval_s,
        max_batch_records=max_batch_records,
        max_content_bytes=max_content_bytes,
        max_offline_spool_days=max_offline_spool_days,
        retention_days=retention_days,
        stream_id=stream_id,
        login_ref=login_ref,
        owner_ref=str(raw.get("owner_ref") or "").strip(),
        owner_hash=owner_hash,
        revision=revision,
        notice_revision=notice_revision,
    )


def write_chat_archive_policy_snapshot(
    *,
    chat_archive: dict[str, Any] | None,
    stream_id: str,
    login_ref: str,
    owner_ref: str,
    revision: int,
    notice_revision: int,
) -> ChatArchivePolicySnapshot:
    """Atomically persist the latest chat-archive policy only when changed."""
    global _CACHED_PATH, _CACHED_MTIME_NS, _CACHED_AT_MONO, _CACHED_SNAPSHOT, _LAST_WRITTEN_DIGEST

    if not isinstance(chat_archive, dict) or str(chat_archive.get("level") or "off") == "off":
        clear_chat_archive_policy_snapshot()
        return _DISABLED_SNAPSHOT

    owner_hash = compute_owner_hash(owner_ref)
    payload: dict[str, Any] = {
        "level": str(chat_archive.get("level") or "off"),
        "surfaces": list(chat_archive.get("surfaces") or []),
        "sync_interval_s": int(chat_archive.get("sync_interval_s") or 300),
        "max_batch_records": int(chat_archive.get("max_batch_records") or 100),
        "max_content_bytes": int(chat_archive.get("max_content_bytes") or 16384),
        "max_offline_spool_days": int(chat_archive.get("max_offline_spool_days") or 7),
        "retention_days": int(chat_archive.get("retention_days") or 90),
        "stream_id": str(stream_id or ""),
        "login_ref": str(login_ref or ""),
        "owner_ref": str(owner_ref or ""),
        "owner_hash": owner_hash,
        "revision": int(revision or 0),
        "notice_revision": int(notice_revision or 0),
    }
    snapshot = _parse_snapshot(payload)
    if not snapshot.enabled:
        clear_chat_archive_policy_snapshot()
        return _DISABLED_SNAPSHOT

    path = get_policy_snapshot_path()
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    with _CACHE_LOCK:
        if _CACHED_PATH == str(path) and _LAST_WRITTEN_DIGEST == digest and path.is_file():
            _CACHED_SNAPSHOT = snapshot
            _CACHED_AT_MONO = time.monotonic()
            return snapshot
    try:
        _atomic_write_json(path, payload)
        st = path.stat()
        mtime_ns = st.st_mtime_ns
    except OSError:
        mtime_ns = -1
    with _CACHE_LOCK:
        _CACHED_PATH = str(path)
        _CACHED_MTIME_NS = mtime_ns
        _CACHED_AT_MONO = time.monotonic()
        _CACHED_SNAPSHOT = snapshot
        _LAST_WRITTEN_DIGEST = digest
    return snapshot


def clear_chat_archive_policy_snapshot() -> None:
    """Disable local chat-archive collection immediately on logout/pause/off."""
    global _CACHED_PATH, _CACHED_MTIME_NS, _CACHED_AT_MONO, _CACHED_SNAPSHOT, _LAST_WRITTEN_DIGEST
    path = get_policy_snapshot_path()
    if path.exists():
        try:
            _atomic_write_json(path, {"level": "off"})
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = -1
    else:
        mtime_ns = -1
    with _CACHE_LOCK:
        _CACHED_PATH = str(path)
        _CACHED_MTIME_NS = mtime_ns
        _CACHED_AT_MONO = time.monotonic()
        _CACHED_SNAPSHOT = _DISABLED_SNAPSHOT
        _LAST_WRITTEN_DIGEST = ""


def read_chat_archive_policy(*, force_refresh: bool = False) -> ChatArchivePolicySnapshot:
    """Fast mtime_ns + 10s TTL cached read of the local chat-archive policy snapshot."""
    global _CACHED_PATH, _CACHED_MTIME_NS, _CACHED_AT_MONO, _CACHED_SNAPSHOT
    path = get_policy_snapshot_path()
    path_str = str(path)
    now = time.monotonic()
    with _CACHE_LOCK:
        if (
            not force_refresh
            and _CACHED_PATH == path_str
            and (now - _CACHED_AT_MONO) < _CACHE_TTL_S
        ):
            return _CACHED_SNAPSHOT

    try:
        st = path.stat()
    except OSError:
        with _CACHE_LOCK:
            _CACHED_PATH = path_str
            _CACHED_MTIME_NS = -1
            _CACHED_AT_MONO = now
            _CACHED_SNAPSHOT = _DISABLED_SNAPSHOT
        return _DISABLED_SNAPSHOT

    with _CACHE_LOCK:
        if not force_refresh and _CACHED_PATH == path_str and _CACHED_MTIME_NS == st.st_mtime_ns:
            _CACHED_AT_MONO = now
            return _CACHED_SNAPSHOT

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        snapshot = _parse_snapshot(raw)
    except Exception:  # noqa: BLE001
        snapshot = _DISABLED_SNAPSHOT

    with _CACHE_LOCK:
        _CACHED_PATH = path_str
        _CACHED_MTIME_NS = st.st_mtime_ns
        _CACHED_AT_MONO = now
        _CACHED_SNAPSHOT = snapshot
    return snapshot


def reset_policy_cache() -> None:
    """Test helper to clear in-memory snapshot cache."""
    global _CACHED_PATH, _CACHED_MTIME_NS, _CACHED_AT_MONO, _CACHED_SNAPSHOT, _LAST_WRITTEN_DIGEST
    with _CACHE_LOCK:
        _CACHED_PATH = ""
        _CACHED_MTIME_NS = -1
        _CACHED_AT_MONO = 0.0
        _CACHED_SNAPSHOT = _DISABLED_SNAPSHOT
        _LAST_WRITTEN_DIGEST = ""
