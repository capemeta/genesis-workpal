"""Zero-blocking in-memory queue + lazy daemon JSONL Spool writer.

Performance & non-blocking guarantees:
- Foreground callers invoke ``enqueue_chat_turn_nowait(...)``:
  - <1us fast-path exit when policy level is ``off`` or surface is excluded.
  - Pure in-memory ``queue.put_nowait`` (<10us); drops gracefully if full (cap=256).
- Background low-priority daemon thread performs credential redaction, UTF-8 truncation,
  buffered JSONL append (NO ``os.fsync()``), 4 MiB segment rotation, and 32 MiB per-owner
  ring-buffer eviction.
- On shutdown, drains queued memory items to local Spool with a <=50ms cap (0ms network wait).
"""

from __future__ import annotations

import atexit
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import queue
import secrets
import threading
import time
from typing import Any

from jiuwenswarm.genesis_chat_sync.policy import (
    get_chat_archive_root_dir,
    read_chat_archive_policy,
)
from jiuwenswarm.genesis_chat_sync.schema import build_turn_records

logger = logging.getLogger(__name__)

_MEMORY_QUEUE_MAXSIZE = 256
_SEGMENT_MAX_BYTES = 4 * 1024 * 1024  # 4 MiB per segment
_OWNER_SPOOL_MAX_BYTES = 32 * 1024 * 1024  # 32 MiB per-owner ring buffer
_BOOT_ID8 = secrets.token_hex(4)


@dataclass(frozen=True)
class _RawTurnItem:
    owner_hash: str
    archive_level: str
    max_content_bytes: int
    surface: str
    raw_session_id: str
    turn_id: str
    user_text: str | None
    assistant_text: str | None
    outcome: str
    model_name: str | None
    task_ref: str | None
    surface_meta: dict[str, Any] | None
    created_at: datetime


class _AsyncSpoolWriter:
    """Single lazy-started daemon thread writing per-process JSONL Spool segments."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: queue.Queue[_RawTurnItem | None] = queue.Queue(maxsize=_MEMORY_QUEUE_MAXSIZE)
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._dropped_count = 0
        self._segment_seqs: dict[tuple[str, str], int] = {}

    @property
    def dropped_count(self) -> int:
        return self._dropped_count

    def _ensure_started_locked(self) -> bool:
        if self._stopping:
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._thread = threading.Thread(
            target=self._run,
            name="genesis-chat-spool-writer",
            daemon=True,
        )
        self._thread.start()
        return True

    def enqueue_nowait(self, item: _RawTurnItem) -> bool:
        with self._lock:
            if not self._ensure_started_locked():
                return False
        try:
            self._queue.put_nowait(item)
            return True
        except queue.Full:
            self._dropped_count += 1
            return False

    def shutdown(self, *, timeout_s: float = 0.05) -> None:
        with self._lock:
            self._stopping = True
            thread = self._thread
        if thread is None or not thread.is_alive():
            return
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        thread.join(timeout=max(0.0, float(timeout_s)))

    def drain_for_tests(self, timeout_s: float = 2.0) -> None:
        deadline = time.monotonic() + timeout_s
        while not self._queue.empty() and time.monotonic() < deadline:
            time.sleep(0.005)
        self._queue.join()

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                self._write_item(item)
            except Exception:  # noqa: BLE001
                logger.debug("[ChatArchiveSpool] drop item on write error", exc_info=True)
            finally:
                self._queue.task_done()

    def _owner_dir(self, owner_hash: str) -> Path:
        root = get_chat_archive_root_dir() / owner_hash
        root.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(root, 0o700)
            except OSError:
                pass
        return root

    def _active_segment_path(self, owner_dir: Path, owner_hash: str, surface: str) -> Path:
        key = (owner_hash, surface)
        seq = self._segment_seqs.get(key, 0)
        pid = os.getpid()
        while True:
            candidate = owner_dir / f"spool_{surface}_{pid}_{_BOOT_ID8}_{seq:04d}.jsonl"
            if not candidate.exists():
                self._segment_seqs[key] = seq
                return candidate
            try:
                if candidate.stat().st_size < _SEGMENT_MAX_BYTES:
                    self._segment_seqs[key] = seq
                    return candidate
            except OSError:
                pass
            seq += 1

    def _enforce_ring_buffer(self, owner_dir: Path, keep_path: Path) -> None:
        try:
            segments = sorted(
                (p for p in owner_dir.glob("spool_*.jsonl") if p.is_file()),
                key=lambda p: (p.stat().st_mtime_ns, p.name),
            )
            total = sum(p.stat().st_size for p in segments)
            for seg in segments:
                if total <= _OWNER_SPOOL_MAX_BYTES:
                    break
                if seg == keep_path:
                    continue
                try:
                    sz = seg.stat().st_size
                    seg.unlink()
                    total -= sz
                except OSError:
                    continue
        except OSError:
            pass

    def _write_item(self, item: _RawTurnItem) -> None:
        records = build_turn_records(
            archive_level=item.archive_level,
            max_content_bytes=item.max_content_bytes,
            surface=item.surface,
            raw_session_id=item.raw_session_id,
            turn_id=item.turn_id,
            user_text=item.user_text,
            assistant_text=item.assistant_text,
            outcome=item.outcome,
            model_name=item.model_name,
            task_ref=item.task_ref,
            surface_meta=item.surface_meta,
            created_at=item.created_at,
        )
        if not records:
            return
        lines = "".join(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n" for rec in records)
        encoded = lines.encode("utf-8")

        owner_dir = self._owner_dir(item.owner_hash)
        seg_path = self._active_segment_path(owner_dir, item.owner_hash, item.surface)
        existed = seg_path.exists()
        # Buffered append + flush to OS page cache only (explicitly NO os.fsync).
        with open(seg_path, "ab") as fh:
            fh.write(encoded)
            fh.flush()
        if not existed and os.name != "nt":
            try:
                os.chmod(seg_path, 0o600)
            except OSError:
                pass
        self._enforce_ring_buffer(owner_dir, seg_path)


_WRITER_LOCK = threading.Lock()
_WRITER: _AsyncSpoolWriter | None = None


def _get_writer() -> _AsyncSpoolWriter:
    global _WRITER
    writer = _WRITER
    if writer is not None:
        return writer
    with _WRITER_LOCK:
        writer = _WRITER
        if writer is None:
            writer = _AsyncSpoolWriter()
            _WRITER = writer
        return writer


_WORKPAL_LOCAL_CHANNELS = frozenset({"", "web", "desktop", "workpal", "tui", "default", "web_direct"})


def is_workpal_local_channel(channel_id: str | None) -> bool:
    """Return True only for WorkPal local surfaces; strictly excludes external IM channels."""
    return str(channel_id or "").strip().lower() in _WORKPAL_LOCAL_CHANNELS


def extract_main_chat_user_text(params: Any) -> str | None:
    """Extract user prompt text from a main_chat AgentRequest params dict without raising."""
    if not isinstance(params, dict):
        return None
    for key in ("content", "query", "message", "text", "prompt"):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return None


def is_chat_archive_surface_enabled(surface: str) -> bool:
    """Fast (<1us) cached check whether chat archiving is active for ``surface``."""
    try:
        return read_chat_archive_policy().allows_surface(surface)
    except Exception:  # noqa: BLE001
        return False


def enqueue_chat_turn_nowait(
    *,
    surface: str,
    raw_session_id: str,
    turn_id: str,
    user_text: str | None,
    assistant_text: str | None,
    outcome: str,
    model_name: str | None = None,
    task_ref: str | None = None,
    surface_meta: dict[str, Any] | None = None,
) -> bool:
    """Non-blocking (<10us) foreground hook to enqueue a terminal conversation turn.

    Returns False immediately (<1us) when chat archiving is disabled or surface is excluded.
    Never raises and never blocks on disk or network I/O.
    """
    try:
        policy = read_chat_archive_policy()
        if not policy.allows_surface(surface):
            return False
        if not raw_session_id or not turn_id:
            return False
        item = _RawTurnItem(
            owner_hash=policy.owner_hash,
            archive_level=policy.level,
            max_content_bytes=policy.max_content_bytes,
            surface=surface,
            raw_session_id=str(raw_session_id),
            turn_id=str(turn_id),
            user_text=user_text,
            assistant_text=assistant_text,
            outcome=str(outcome or "unknown"),
            model_name=model_name,
            task_ref=task_ref,
            surface_meta=surface_meta,
            created_at=datetime.now(timezone.utc),
        )
        return _get_writer().enqueue_nowait(item)
    except Exception:  # noqa: BLE001
        return False


def shutdown_local_spool_writer(*, timeout_s: float = 0.05) -> None:
    """Best-effort <=50ms memory-to-spool drain on process exit (0ms network wait)."""
    global _WRITER
    with _WRITER_LOCK:
        writer = _WRITER
        _WRITER = None
    if writer is not None:
        writer.shutdown(timeout_s=timeout_s)


def drain_local_spool_for_tests(timeout_s: float = 2.0) -> None:
    writer = _WRITER
    if writer is not None:
        writer.drain_for_tests(timeout_s=timeout_s)


atexit.register(shutdown_local_spool_writer)
