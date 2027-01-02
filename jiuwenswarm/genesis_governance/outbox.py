"""Single-writer reliable audit outbox (SQLite + sealed payloads).

One database per owner partition:
``<workspace_root>/.genesis_governance/<owner_ref>/outbox.sqlite3``.

Rows hold sealed whitelist event payloads; scheduling metadata stays outside
the sealed blob. An OS-level file lock guarantees single-writer ownership per
partition, and a dedicated writer thread owns the only SQLite connection. No
chat text, attachments, file contents, credentials or raw error messages are
stored.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import itertools
import json
import logging
import os
import queue
import shutil
import sqlite3
import threading
import time
import uuid
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import portalocker

from jiuwenswarm.genesis_governance.seal import seal_json, unseal_json

logger = logging.getLogger(__name__)

EVENT_KINDS = frozenset({"app.open", "task.accepted", "policy.decision", "task.finished", "ui.receipt"})
LOCAL_HARD_MAX_BYTES = 16 * 1024 * 1024
MAX_SAFE_INT = 9007199254740991
MAX_UNACKED_SEQ_WINDOW = 4096
_PER_TASK_RESERVE_BYTES = 2048
_PER_TASK_RESERVE_SEQS = 3
_MIN_DISK_FREE_BYTES = 32 * 1024 * 1024
_PURPOSE_EVENT = "outbox-event-v1"
_PURPOSE_LOCATOR = "outbox-locator-v1"
_WRITE_TIMEOUT_S = 10.0
_QUEUE_SOFT_CAP = 384
_QUEUE_HARD_CAP = 512
_SCHEMA_VERSION = 1

_PRIO_SHUTDOWN = 0
_PRIO_CRITICAL = 1
_PRIO_NORMAL = 2

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS stream_state (
    stream_id TEXT PRIMARY KEY,
    owner_ref TEXT NOT NULL,
    login_ref TEXT NOT NULL,
    workspace_ref TEXT NOT NULL,
    revision INTEGER NOT NULL,
    next_seq INTEGER NOT NULL DEFAULT 1,
    ack_through INTEGER NOT NULL DEFAULT 0,
    health_seq INTEGER NOT NULL DEFAULT 0,
    seq_paused INTEGER NOT NULL DEFAULT 0,
    accept_until TEXT,
    replay_until TEXT,
    expires_at TEXT,
    state TEXT NOT NULL,
    notice_revision INTEGER,
    applied_revision INTEGER,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS task_map (
    local_key_hash TEXT PRIMARY KEY,
    stream_id TEXT NOT NULL,
    task_ref TEXT NOT NULL,
    surface TEXT NOT NULL,
    app_key TEXT,
    fingerprint_hash TEXT NOT NULL,
    phase TEXT NOT NULL,
    owner_token TEXT,
    accepted_event_id TEXT,
    accepted_seq INTEGER,
    accepted_acked INTEGER NOT NULL DEFAULT 0,
    finished_event_id TEXT,
    finished_seq INTEGER,
    finished_result TEXT,
    finished_reason_code TEXT,
    finished_acked INTEGER NOT NULL DEFAULT 0,
    delivery_released INTEGER NOT NULL DEFAULT 0,
    receipt_event_id TEXT,
    receipt_result TEXT,
    locator_blob BLOB,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(stream_id, task_ref)
);
CREATE TABLE IF NOT EXISTS outbox (
    stream_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload BLOB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    retry_count INTEGER NOT NULL DEFAULT 0,
    next_retry_at REAL NOT NULL DEFAULT 0,
    sent_at REAL,
    ever_sent INTEGER NOT NULL DEFAULT 0,
    last_error_code TEXT,
    created_at REAL NOT NULL,
    PRIMARY KEY (stream_id, seq),
    UNIQUE(stream_id, event_id)
);
CREATE TABLE IF NOT EXISTS acked_events (
    stream_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    acked_at REAL NOT NULL,
    PRIMARY KEY (stream_id, event_id)
);
CREATE INDEX IF NOT EXISTS ix_outbox_status_due ON outbox(status, next_retry_at, seq);
CREATE INDEX IF NOT EXISTS ix_outbox_stream_status_due ON outbox(stream_id, status, next_retry_at, seq);
CREATE INDEX IF NOT EXISTS ix_acked_stream_seq ON acked_events(stream_id, seq);
CREATE INDEX IF NOT EXISTS ix_task_map_task_ref ON task_map(task_ref);
"""


class OutboxError(RuntimeError):
    """Raised for outbox persistence or state errors."""


class OutboxConflict(OutboxError):
    """Raised when a business key is reused with a different fingerprint."""


class OutboxCapacityError(OutboxError):
    """Raised when the local outbox queue or sequence window cannot accept new work."""


@dataclass(frozen=True)
class QueuedEvent:
    stream_id: str
    seq: int
    event_id: str
    kind: str
    payload: dict[str, Any]
    ever_sent: bool = False


@dataclass
class TaskRecord:
    local_key_hash: str
    stream_id: str
    task_ref: str
    surface: str
    app_key: str | None
    fingerprint_hash: str
    phase: str
    accepted_event_id: str | None
    accepted_seq: int | None
    finished_event_id: str | None
    finished_seq: int | None
    finished_result: str | None
    receipt_event_id: str | None
    receipt_result: str | None
    owner_token: str | None = None
    accepted_acked: bool = False
    finished_acked: bool = False
    delivery_released: int = 0
    finished_reason_code: str | None = None
    has_locator: bool = False


def _hash_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _strict_int(value: Any) -> int | None:
    if type(value) is not int:
        return None
    if value < 0 or value > MAX_SAFE_INT:
        return None
    return value


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(row[1]) for row in rows}


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """Create or migrate outbox schema transactionally while preserving legacy evidence."""
    current_version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
    if current_version > _SCHEMA_VERSION:
        raise OutboxError("OUTBOX_SCHEMA_UNSUPPORTED")

    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if not tables:
        conn.executescript(_SCHEMA_V1)
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        return

    if current_version == 0:
        conn.execute("BEGIN IMMEDIATE")
        try:
            stream_cols = _table_columns(conn, "stream_state")
            if stream_cols and "seq_paused" not in stream_cols:
                conn.execute("ALTER TABLE stream_state ADD COLUMN seq_paused INTEGER NOT NULL DEFAULT 0")

            task_cols = _table_columns(conn, "task_map")
            if task_cols:
                if "owner_token" not in task_cols:
                    conn.execute("ALTER TABLE task_map ADD COLUMN owner_token TEXT")
                if "accepted_acked" not in task_cols:
                    conn.execute("ALTER TABLE task_map ADD COLUMN accepted_acked INTEGER NOT NULL DEFAULT 0")
                if "finished_acked" not in task_cols:
                    conn.execute("ALTER TABLE task_map ADD COLUMN finished_acked INTEGER NOT NULL DEFAULT 0")
                if "delivery_released" not in task_cols:
                    conn.execute("ALTER TABLE task_map ADD COLUMN delivery_released INTEGER NOT NULL DEFAULT 0")
                if "locator_blob" not in task_cols:
                    conn.execute("ALTER TABLE task_map ADD COLUMN locator_blob BLOB")
                # Conservative migration of legacy rows: never claim unknown rows are eligible for first release.
                conn.execute(
                    "UPDATE task_map SET phase='pending_ack' WHERE phase='prepared' AND accepted_event_id IS NOT NULL"
                )
                conn.execute(
                    "UPDATE task_map SET delivery_released=1 WHERE receipt_event_id IS NOT NULL"
                )
                conn.execute(
                    "UPDATE task_map SET delivery_released=-1"
                    " WHERE finished_result='generated' AND receipt_event_id IS NULL AND delivery_released=0"
                )
                conn.execute(
                    "UPDATE task_map SET phase='terminal' WHERE finished_event_id IS NOT NULL AND phase NOT IN ('terminal','rejected')"
                )

            outbox_cols = _table_columns(conn, "outbox")
            if outbox_cols and "ever_sent" not in outbox_cols:
                conn.execute("ALTER TABLE outbox ADD COLUMN ever_sent INTEGER NOT NULL DEFAULT 0")
                conn.execute("UPDATE outbox SET ever_sent=1 WHERE sent_at IS NOT NULL OR status='sending'")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS acked_events (
                    stream_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    acked_at REAL NOT NULL,
                    PRIMARY KEY (stream_id, event_id)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS ix_outbox_status_due ON outbox(status, next_retry_at, seq)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_outbox_stream_status_due ON outbox(stream_id, status, next_retry_at, seq)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS ix_acked_stream_seq ON acked_events(stream_id, seq)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_task_map_task_ref ON task_map(task_ref)")
            conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


class OutboxStore:
    """OS-locked, thread-affine SQLite outbox backed by a dedicated writer thread."""

    def __init__(self, db_path: Path, *, owner_ref: str, lock_timeout_s: float = 0.5) -> None:
        self._db_path = Path(db_path)
        self._owner_ref = owner_ref
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_path = self._db_path.with_name(self._db_path.name + ".lock")
        self._file_lock: portalocker.Lock | None = None
        try:
            lock = portalocker.Lock(str(self._lock_path), mode="a+", timeout=lock_timeout_s)
            lock.acquire()
            self._file_lock = lock
        except (OSError, portalocker.LockException) as exc:
            raise OutboxError("OUTBOX_LOCKED") from exc

        self._jobs: queue.PriorityQueue[tuple[int, int, Callable[[sqlite3.Connection], Any] | None, Future[Any] | None]] = (
            queue.PriorityQueue(maxsize=_QUEUE_HARD_CAP)
        )
        self._seq_gen = itertools.count()
        self._closed = False
        self._started = threading.Event()
        self._init_error: str | None = None
        self._payload_bytes = 0
        self._capacity_known = False
        self._active_task_count = 0
        self._thread = threading.Thread(target=self._run, name="gov-outbox-writer", daemon=True)
        self._thread.start()
        if not self._started.wait(timeout=5.0):
            self.close()
            raise OutboxError("OUTBOX_START_TIMEOUT")
        if self._init_error is not None:
            err = self._init_error
            self.close()
            raise OutboxError(err)
        self._recalibrate_capacity()

    @property
    def path(self) -> Path:
        return self._db_path

    def _run(self) -> None:
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(self._db_path), timeout=5.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            try:
                if os.name != "nt":
                    os.chmod(self._db_path, 0o600)
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=5000")
                conn.execute("PRAGMA temp_store=MEMORY")
                _migrate_schema(conn)
                # Preserve ever_sent & sent_at for rows that were in flight when the prior process exited.
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "UPDATE outbox SET status='pending', ever_sent=1, next_retry_at=0 WHERE status='sending'"
                    )
                    # Clear live caller execution tokens from any prior process.
                    conn.execute("UPDATE task_map SET owner_token=NULL WHERE owner_token IS NOT NULL")
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            except (sqlite3.DatabaseError, OutboxError) as exc:
                logger.warning("Governance outbox initialization failed: %s", exc)
                self._init_error = str(exc)
                if conn is not None:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                    conn = None
        except Exception as exc:  # noqa: BLE001
            logger.warning("Governance outbox unavailable: %s", exc)
            conn = None
            self._init_error = str(exc)
        self._started.set()
        while True:
            _, _, func, future = self._jobs.get()
            if func is None:
                break
            if conn is None:
                if future is not None and not future.done():
                    future.set_exception(OutboxError(self._init_error or "OUTBOX_UNAVAILABLE"))
                continue
            try:
                result = func(conn)
            except BaseException as exc:  # noqa: BLE001
                if future is not None and not future.done():
                    future.set_exception(exc)
            else:
                if future is not None and not future.done():
                    future.set_result(result)
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def _submit(
        self,
        func: Callable[[sqlite3.Connection], Any],
        *,
        priority: int = _PRIO_NORMAL,
        timeout: float = _WRITE_TIMEOUT_S,
    ) -> Any:
        if self._closed:
            raise OutboxError("OUTBOX_CLOSED")
        if priority >= _PRIO_NORMAL and self._jobs.qsize() >= _QUEUE_SOFT_CAP:
            raise OutboxError("OUTBOX_BUSY")
        future: Future[Any] = Future()
        try:
            self._jobs.put_nowait((priority, next(self._seq_gen), func, future))
        except queue.Full as exc:
            raise OutboxError("OUTBOX_BUSY") from exc
        try:
            return future.result(timeout=max(0.05, timeout))
        except TimeoutError as exc:
            raise OutboxError("OUTBOX_BUSY") from exc

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._jobs.put((_PRIO_SHUTDOWN, next(self._seq_gen), None, None), timeout=1.0)
            except queue.Full:
                pass
            if self._thread.is_alive():
                self._thread.join(timeout=2.0)
        lock = self._file_lock
        self._file_lock = None
        if lock is not None:
            try:
                lock.release()
            except Exception:  # noqa: BLE001
                pass

    def _recalibrate_capacity(self) -> None:
        def job(conn: sqlite3.Connection) -> tuple[int, int]:
            row = conn.execute("SELECT COALESCE(SUM(length(payload)), 0) FROM outbox").fetchone()
            active = conn.execute(
                "SELECT COUNT(*) FROM task_map WHERE finished_event_id IS NULL AND phase NOT IN ('rejected','terminal')"
            ).fetchone()
            return int(row[0] or 0) if row else 0, int(active[0] or 0) if active else 0

        try:
            payload_bytes, active_tasks = self._submit(job, priority=_PRIO_CRITICAL)
            self._payload_bytes = payload_bytes
            self._active_task_count = active_tasks
            self._capacity_known = True
        except OutboxError:
            self._capacity_known = False

    @property
    def approximate_payload_bytes(self) -> int:
        return self._payload_bytes

    def db_file_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self._db_path) + suffix)
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                pass
        return total

    def _effective_limit_bytes(self, limit_bytes: int) -> int:
        configured = max(1024, min(int(limit_bytes or LOCAL_HARD_MAX_BYTES), LOCAL_HARD_MAX_BYTES))
        try:
            free_bytes = shutil.disk_usage(self._db_path.parent).free
            if free_bytes <= _MIN_DISK_FREE_BYTES:
                return 0
            disk_budget = max(1024, free_bytes - _MIN_DISK_FREE_BYTES)
            return min(configured, disk_budget)
        except OSError:
            return configured

    def capacity_report(self, limit_bytes: int, *, stream_id: str = "") -> dict[str, Any]:
        if not self._capacity_known:
            return {
                "used_bytes": 0,
                "db_bytes": 0,
                "reserved_bytes": 0,
                "limit_bytes": 0,
                "ratio": 1.0,
                "pressure": True,
                "full": True,
                "known": False,
                "window_full": False,
            }
        effective = self._effective_limit_bytes(limit_bytes)
        used = self._payload_bytes
        db_bytes = self.db_file_bytes()
        reserved_bytes = self._active_task_count * _PER_TASK_RESERVE_BYTES
        window_full = False
        if stream_id:
            try:
                row = self.get_stream(stream_id)
                if row is not None:
                    unacked = max(0, int(row["next_seq"]) - 1 - int(row["ack_through"]))
                    reserved_seqs = self._active_task_count * _PER_TASK_RESERVE_SEQS
                    window_full = (unacked + reserved_seqs) >= MAX_UNACKED_SEQ_WINDOW or bool(row.get("seq_paused"))
            except OutboxError:
                return {
                    "used_bytes": used,
                    "db_bytes": db_bytes,
                    "reserved_bytes": reserved_bytes,
                    "limit_bytes": effective,
                    "ratio": 1.0,
                    "pressure": True,
                    "full": True,
                    "known": False,
                    "window_full": True,
                }
        effective_used = used + reserved_bytes
        if effective <= 0:
            return {
                "used_bytes": used,
                "db_bytes": db_bytes,
                "reserved_bytes": reserved_bytes,
                "limit_bytes": 0,
                "ratio": 1.0,
                "pressure": True,
                "full": True,
                "known": True,
                "window_full": window_full,
            }
        return {
            "used_bytes": used,
            "db_bytes": db_bytes,
            "reserved_bytes": reserved_bytes,
            "limit_bytes": effective,
            "ratio": round(min(1.0, effective_used / effective), 4),
            "pressure": effective_used >= int(effective * 0.8),
            "full": effective_used >= effective or window_full,
            "known": True,
            "window_full": window_full,
        }

    # ------------------------------------------------------------------ streams

    def upsert_stream(self, stream: dict[str, Any]) -> dict[str, Any]:
        def job(conn: sqlite3.Connection) -> dict[str, Any]:
            now = time.time()
            existing = conn.execute("SELECT * FROM stream_state WHERE stream_id=?", (stream["stream_id"],)).fetchone()
            columns = (
                "stream_id",
                "owner_ref",
                "login_ref",
                "workspace_ref",
                "revision",
                "accept_until",
                "replay_until",
                "expires_at",
                "state",
                "notice_revision",
                "applied_revision",
            )
            values = [
                stream["stream_id"],
                self._owner_ref,
                stream["login_ref"],
                stream["workspace_ref"],
                int(stream["revision"]),
                stream.get("accept_until"),
                stream.get("replay_until"),
                stream.get("expires_at"),
                stream.get("state", "active"),
                stream.get("notice_revision"),
                stream.get("applied_revision", stream["revision"]),
            ]
            platform_ack = _strict_int(stream.get("platform_ack_through"))
            platform_health = _strict_int(stream.get("platform_health_seq"))
            conn.execute("BEGIN IMMEDIATE")
            try:
                if existing is None:
                    # If platform already has ack_through > 0 for a stream we have no local record for,
                    # pause new sequence allocation rather than restarting at seq=1.
                    seq_paused = 1 if (platform_ack is not None and platform_ack > 0) else 0
                    init_health = platform_health if platform_health is not None else 0
                    conn.execute(
                        f"INSERT INTO stream_state ({','.join(columns)}, next_seq, ack_through, health_seq, seq_paused, updated_at)"
                        " VALUES (" + ",".join("?" for _ in columns) + ", 1, ?, ?, ?, ?)",
                        (*values, platform_ack or 0, init_health, seq_paused, now),
                    )
                else:
                    assignments = ", ".join(f"{name}=?" for name in columns[1:])
                    conn.execute(
                        f"UPDATE stream_state SET {assignments}, updated_at=? WHERE stream_id=?",
                        (*values[1:], now, stream["stream_id"]),
                    )
                    self._sync_watermarks_tx(
                        conn,
                        stream["stream_id"],
                        platform_ack=platform_ack,
                        platform_health=platform_health,
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            row = conn.execute("SELECT * FROM stream_state WHERE stream_id=?", (stream["stream_id"],)).fetchone()
            return dict(row) if row else {}

        return self._submit(job, priority=_PRIO_CRITICAL)

    @staticmethod
    def _sync_watermarks_tx(
        conn: sqlite3.Connection,
        stream_id: str,
        *,
        platform_ack: int | None,
        platform_health: int | None,
    ) -> None:
        row = conn.execute(
            "SELECT next_seq, ack_through, health_seq, seq_paused FROM stream_state WHERE stream_id=?",
            (stream_id,),
        ).fetchone()
        if row is None:
            return
        next_seq = int(row["next_seq"] or 1)
        health_seq = int(row["health_seq"] or 0)
        seq_paused = int(row["seq_paused"] or 0)
        max_local_seq = max(0, next_seq - 1)
        if platform_ack is not None and platform_ack > max_local_seq:
            seq_paused = 1
        new_health = health_seq
        if platform_health is not None:
            if health_seq >= MAX_SAFE_INT or health_seq < 0:
                # Repair legacy out-of-range sentinel (e.g. 1 << 62) using authoritative platform watermark.
                new_health = platform_health
            elif platform_health > health_seq:
                new_health = platform_health
        conn.execute(
            "UPDATE stream_state SET health_seq=?, seq_paused=?, updated_at=? WHERE stream_id=?",
            (new_health, seq_paused, time.time(), stream_id),
        )

    def sync_platform_watermarks(
        self,
        stream_id: str,
        *,
        platform_ack_through: int | None = None,
        platform_health_seq: int | None = None,
    ) -> dict[str, Any] | None:
        p_ack = _strict_int(platform_ack_through) if platform_ack_through is not None else None
        p_health = _strict_int(platform_health_seq) if platform_health_seq is not None else None

        def job(conn: sqlite3.Connection) -> dict[str, Any] | None:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._sync_watermarks_tx(conn, stream_id, platform_ack=p_ack, platform_health=p_health)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            row = conn.execute("SELECT * FROM stream_state WHERE stream_id=?", (stream_id,)).fetchone()
            return dict(row) if row else None

        return self._submit(job, priority=_PRIO_CRITICAL)

    def get_stream(self, stream_id: str) -> dict[str, Any] | None:
        def job(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = conn.execute("SELECT * FROM stream_state WHERE stream_id=?", (stream_id,)).fetchone()
            return dict(row) if row else None

        return self._submit(job)

    def list_streams(self) -> list[dict[str, Any]]:
        def job(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute("SELECT * FROM stream_state ORDER BY updated_at DESC").fetchall()
            return [dict(row) for row in rows]

        return self._submit(job)

    def update_stream_state(self, stream_id: str, **fields: Any) -> None:
        allowed = {
            "state",
            "revision",
            "applied_revision",
            "notice_revision",
            "accept_until",
            "replay_until",
            "expires_at",
            "login_ref",
            "workspace_ref",
            "seq_paused",
        }
        clean = {key: value for key, value in fields.items() if key in allowed}
        if not clean:
            return

        def job(conn: sqlite3.Connection) -> None:
            assignments = ", ".join(f"{name}=?" for name in clean)
            conn.execute(
                f"UPDATE stream_state SET {assignments}, updated_at=? WHERE stream_id=?",
                (*clean.values(), time.time(), stream_id),
            )

        self._submit(job, priority=_PRIO_CRITICAL)

    def allocate_health_seq(self, stream_id: str, *, baseline_seq: int = 0) -> int:
        """Allocate next monotonic health_seq bounded by MAX_SAFE_INT."""

        def job(conn: sqlite3.Connection) -> int:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT health_seq FROM stream_state WHERE stream_id=?", (stream_id,)).fetchone()
                if row is None:
                    conn.execute("ROLLBACK")
                    raise OutboxError("STREAM_NOT_FOUND")
                current = int(row[0] or 0)
                if current >= MAX_SAFE_INT or current < 0:
                    conn.execute("ROLLBACK")
                    raise OutboxError("HEALTH_SEQ_OUT_OF_RANGE")
                base = max(current, max(0, int(baseline_seq or 0)))
                next_value = base + 1
                if next_value > MAX_SAFE_INT:
                    conn.execute("ROLLBACK")
                    raise OutboxError("HEALTH_SEQ_OUT_OF_RANGE")
                conn.execute(
                    "UPDATE stream_state SET health_seq=?, updated_at=? WHERE stream_id=?",
                    (next_value, time.time(), stream_id),
                )
                conn.execute("COMMIT")
                return next_value
            except OutboxError:
                raise
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return int(self._submit(job))

    def apply_health_response(self, stream_id: str, accepted_seq: int, *, repair_overflow: bool = False) -> None:
        clean = _strict_int(accepted_seq)
        if clean is None:
            raise OutboxError("HEALTH_SEQ_OUT_OF_RANGE")

        def job(conn: sqlite3.Connection) -> None:
            if repair_overflow:
                conn.execute(
                    "UPDATE stream_state SET health_seq=CASE WHEN health_seq >= ? OR health_seq < 0 OR health_seq < ? THEN ? ELSE health_seq END, updated_at=? WHERE stream_id=?",
                    (MAX_SAFE_INT, clean, clean, time.time(), stream_id),
                )
            else:
                conn.execute(
                    "UPDATE stream_state SET health_seq=CASE WHEN health_seq < ? THEN ? ELSE health_seq END, updated_at=? WHERE stream_id=?",
                    (clean, clean, time.time(), stream_id),
                )

        self._submit(job, priority=_PRIO_CRITICAL)

    # ------------------------------------------------------------------ events

    def _check_capacity_tx(
        self,
        conn: sqlite3.Connection,
        stream_row: sqlite3.Row,
        *,
        limit_bytes: int,
        reserve_new_task: bool = False,
        use_reserved_headroom: bool = False,
    ) -> None:
        if bool(stream_row["seq_paused"]):
            raise OutboxCapacityError("STREAM_SEQ_PAUSED")
        next_seq = int(stream_row["next_seq"] or 1)
        ack_through = int(stream_row["ack_through"] or 0)
        unacked = max(0, next_seq - 1 - ack_through)
        if use_reserved_headroom:
            if unacked >= MAX_UNACKED_SEQ_WINDOW:
                raise OutboxCapacityError("SEQ_WINDOW_FULL")
            return
        reserved_seqs = (self._active_task_count + (1 if reserve_new_task else 0)) * _PER_TASK_RESERVE_SEQS
        if unacked + reserved_seqs >= MAX_UNACKED_SEQ_WINDOW:
            raise OutboxCapacityError("SEQ_WINDOW_FULL")
        effective = self._effective_limit_bytes(limit_bytes)
        reserved_bytes = (self._active_task_count + (1 if reserve_new_task else 0)) * _PER_TASK_RESERVE_BYTES
        if effective <= 0 or (self._payload_bytes + reserved_bytes) >= effective:
            raise OutboxCapacityError("QUEUE_FULL")

    def _insert_event_tx(
        self,
        conn: sqlite3.Connection,
        stream_id: str,
        kind: str,
        fields: dict[str, Any],
        *,
        limit_bytes: int = LOCAL_HARD_MAX_BYTES,
        reserve_new_task: bool = False,
        use_reserved_headroom: bool = False,
    ) -> QueuedEvent:
        row = conn.execute(
            "SELECT revision, next_seq, ack_through, seq_paused FROM stream_state WHERE stream_id=?",
            (stream_id,),
        ).fetchone()
        if row is None:
            raise OutboxError("STREAM_NOT_FOUND")
        self._check_capacity_tx(
            conn,
            row,
            limit_bytes=limit_bytes,
            reserve_new_task=reserve_new_task,
            use_reserved_headroom=use_reserved_headroom,
        )
        revision = int(row["revision"])
        seq = int(row["next_seq"])
        if seq > MAX_SAFE_INT:
            raise OutboxCapacityError("SEQ_WINDOW_FULL")
        event_id = str(uuid.uuid4())
        occurred_at = fields.pop("occurred_at", None)
        if not occurred_at:
            occurred_at = _dt.datetime.now(_dt.timezone.utc).isoformat().replace("+00:00", "Z")
        payload: dict[str, Any] = {
            "event_id": event_id,
            "seq": seq,
            "revision": revision,
            "occurred_at": occurred_at,
            "kind": kind,
            **fields,
        }
        blob = seal_json(payload, purpose=_PURPOSE_EVENT)
        conn.execute(
            "INSERT INTO outbox(stream_id, seq, event_id, kind, payload, status, retry_count, next_retry_at, ever_sent, created_at)"
            " VALUES (?,?,?,?,?, 'pending', 0, 0, 0, ?)",
            (stream_id, seq, event_id, kind, blob, time.time()),
        )
        conn.execute(
            "UPDATE stream_state SET next_seq=?, updated_at=? WHERE stream_id=?",
            (seq + 1, time.time(), stream_id),
        )
        self._payload_bytes += len(blob)
        return QueuedEvent(stream_id=stream_id, seq=seq, event_id=event_id, kind=kind, payload=payload)

    def enqueue_event(
        self,
        stream_id: str,
        kind: str,
        fields: dict[str, Any],
        *,
        limit_bytes: int = LOCAL_HARD_MAX_BYTES,
        use_reserved_headroom: bool = False,
    ) -> QueuedEvent:
        if kind not in EVENT_KINDS:
            raise OutboxError("EVENT_KIND_NOT_ALLOWED")

        def job(conn: sqlite3.Connection) -> QueuedEvent:
            conn.execute("BEGIN IMMEDIATE")
            try:
                event = self._insert_event_tx(
                    conn,
                    stream_id,
                    kind,
                    dict(fields),
                    limit_bytes=limit_bytes,
                    use_reserved_headroom=use_reserved_headroom,
                )
                conn.execute("COMMIT")
                return event
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return self._submit(job, priority=_PRIO_CRITICAL if use_reserved_headroom else _PRIO_NORMAL)

    # ------------------------------------------------------------------ task lifecycle

    def reserve_task(
        self,
        *,
        local_key: str,
        fingerprint: str,
        stream_id: str,
        surface: str,
        app_key: str | None,
        owner_token: str,
        locator: dict[str, Any] | None = None,
        task_ref: str | None = None,
    ) -> tuple[TaskRecord, bool]:
        """Reserve a prepared task mapping without allocating seq or enqueuing task.accepted."""
        local_hash = _hash_key(local_key)
        fingerprint_hash = _hash_key(fingerprint)
        locator_blob = seal_json(locator, purpose=_PURPOSE_LOCATOR) if isinstance(locator, dict) else None

        def job(conn: sqlite3.Connection) -> tuple[TaskRecord, bool]:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM task_map WHERE local_key_hash=?",
                    (local_hash,),
                ).fetchone()
                if existing is not None:
                    if str(existing["fingerprint_hash"]) != fingerprint_hash:
                        raise OutboxConflict("TASK_KEY_CONFLICT")
                    conn.execute("COMMIT")
                    return _task_from_row(existing), False
                resolved_ref = task_ref or str(uuid.uuid4())
                now = time.time()
                conn.execute(
                    "INSERT INTO task_map(local_key_hash, stream_id, task_ref, surface, app_key, fingerprint_hash,"
                    " phase, owner_token, accepted_acked, finished_acked, delivery_released, locator_blob, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?, 'prepared', ?, 0, 0, 0, ?, ?, ?)",
                    (
                        local_hash,
                        stream_id,
                        resolved_ref,
                        surface,
                        app_key,
                        fingerprint_hash,
                        owner_token,
                        locator_blob,
                        now,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM task_map WHERE local_key_hash=?", (local_hash,)).fetchone()
                conn.execute("COMMIT")
                return _task_from_row(row), True
            except OutboxConflict:
                conn.execute("ROLLBACK")
                raise
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return self._submit(job)

    def commit_task_accepted(
        self,
        *,
        local_key: str,
        owner_token: str | None = None,
        limit_bytes: int = LOCAL_HARD_MAX_BYTES,
    ) -> tuple[TaskRecord, QueuedEvent | None]:
        """Transition a prepared task to pending_ack and enqueue task.accepted in one transaction."""
        local_hash = _hash_key(local_key)

        def job(conn: sqlite3.Connection) -> tuple[TaskRecord, QueuedEvent | None]:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM task_map WHERE local_key_hash=?",
                    (local_hash,),
                ).fetchone()
                if row is None:
                    conn.execute("ROLLBACK")
                    raise OutboxError("TASK_NOT_FOUND")
                if row["accepted_event_id"]:
                    # Already committed; clear residual locator if any.
                    if row["locator_blob"] is not None:
                        conn.execute(
                            "UPDATE task_map SET locator_blob=NULL, updated_at=? WHERE local_key_hash=?",
                            (time.time(), local_hash),
                        )
                    conn.execute("COMMIT")
                    return _task_from_row(row), None
                if str(row["phase"]) != "prepared":
                    conn.execute("COMMIT")
                    return _task_from_row(row), None
                stream_id = str(row["stream_id"])
                surface = str(row["surface"])
                app_key = row["app_key"]
                fields: dict[str, Any] = {"task_ref": str(row["task_ref"]), "surface": surface}
                if app_key is not None:
                    fields["app_key"] = str(app_key)
                event = self._insert_event_tx(
                    conn,
                    stream_id,
                    "task.accepted",
                    fields,
                    limit_bytes=limit_bytes,
                    reserve_new_task=True,
                )
                next_owner = owner_token if owner_token is not None else row["owner_token"]
                conn.execute(
                    "UPDATE task_map SET accepted_event_id=?, accepted_seq=?, phase='pending_ack',"
                    " owner_token=?, locator_blob=NULL, updated_at=? WHERE local_key_hash=?",
                    (event.event_id, event.seq, next_owner, time.time(), local_hash),
                )
                self._active_task_count += 1
                updated = conn.execute("SELECT * FROM task_map WHERE local_key_hash=?", (local_hash,)).fetchone()
                conn.execute("COMMIT")
                return _task_from_row(updated), event
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return self._submit(job)

    def discard_prepared_task(self, local_key: str, *, owner_token: str | None = None) -> bool:
        """Remove a prepared-only mapping when business admission failed before writing request files."""
        local_hash = _hash_key(local_key)

        def job(conn: sqlite3.Connection) -> bool:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if owner_token is not None:
                    cur = conn.execute(
                        "DELETE FROM task_map WHERE local_key_hash=? AND phase='prepared' AND accepted_event_id IS NULL AND owner_token=?",
                        (local_hash, owner_token),
                    )
                else:
                    cur = conn.execute(
                        "DELETE FROM task_map WHERE local_key_hash=? AND phase='prepared' AND accepted_event_id IS NULL",
                        (local_hash,),
                    )
                conn.execute("COMMIT")
                return bool(cur.rowcount)
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return bool(self._submit(job, priority=_PRIO_CRITICAL))

    def list_prepared_with_locators(self, *, limit: int = 32) -> list[tuple[TaskRecord, dict[str, Any]]]:
        """Return bounded pending prepared tasks that carry sealed relative locators."""

        def job(conn: sqlite3.Connection) -> list[tuple[TaskRecord, dict[str, Any]]]:
            rows = conn.execute(
                "SELECT * FROM task_map WHERE phase='prepared' AND accepted_event_id IS NULL AND locator_blob IS NOT NULL"
                " ORDER BY created_at ASC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            out: list[tuple[TaskRecord, dict[str, Any]]] = []
            for row in rows:
                loc = unseal_json(bytes(row["locator_blob"]), purpose=_PURPOSE_LOCATOR)
                if isinstance(loc, dict):
                    out.append((_task_from_row(row), loc))
            return out

        return self._submit(job)

    def clear_task_locator(self, stream_id: str, task_ref: str) -> None:
        def job(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE task_map SET locator_blob=NULL, updated_at=? WHERE stream_id=? AND task_ref=?",
                (time.time(), stream_id, task_ref),
            )

        self._submit(job, priority=_PRIO_CRITICAL)

    def commit_prepared_by_ref(
        self,
        stream_id: str,
        task_ref: str,
        *,
        limit_bytes: int = LOCAL_HARD_MAX_BYTES,
    ) -> tuple[TaskRecord | None, QueuedEvent | None]:
        """Reconcile a crashed prepared task whose business request file exists on disk."""

        def job(conn: sqlite3.Connection) -> tuple[TaskRecord | None, QueuedEvent | None]:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM task_map WHERE stream_id=? AND task_ref=?",
                    (stream_id, task_ref),
                ).fetchone()
                if row is None:
                    conn.execute("COMMIT")
                    return None, None
                if row["accepted_event_id"] or str(row["phase"]) != "prepared":
                    if row["locator_blob"] is not None:
                        conn.execute(
                            "UPDATE task_map SET locator_blob=NULL, updated_at=? WHERE stream_id=? AND task_ref=?",
                            (time.time(), stream_id, task_ref),
                        )
                    conn.execute("COMMIT")
                    return _task_from_row(row), None
                surface = str(row["surface"])
                app_key = row["app_key"]
                fields: dict[str, Any] = {"task_ref": str(row["task_ref"]), "surface": surface}
                if app_key is not None:
                    fields["app_key"] = str(app_key)
                event = self._insert_event_tx(
                    conn,
                    stream_id,
                    "task.accepted",
                    fields,
                    limit_bytes=limit_bytes,
                    reserve_new_task=True,
                )
                conn.execute(
                    "UPDATE task_map SET accepted_event_id=?, accepted_seq=?, phase='pending_ack',"
                    " owner_token=NULL, locator_blob=NULL, updated_at=? WHERE stream_id=? AND task_ref=?",
                    (event.event_id, event.seq, time.time(), stream_id, task_ref),
                )
                self._active_task_count += 1
                updated = conn.execute(
                    "SELECT * FROM task_map WHERE stream_id=? AND task_ref=?",
                    (stream_id, task_ref),
                ).fetchone()
                conn.execute("COMMIT")
                return _task_from_row(updated), event
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return self._submit(job, priority=_PRIO_CRITICAL)

    def discard_prepared_by_ref(self, stream_id: str, task_ref: str) -> bool:
        """Delete an orphaned prepared task whose business request file was never created."""

        def job(conn: sqlite3.Connection) -> bool:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "DELETE FROM task_map WHERE stream_id=? AND task_ref=? AND phase='prepared' AND accepted_event_id IS NULL",
                    (stream_id, task_ref),
                )
                conn.execute("COMMIT")
                return bool(cur.rowcount)
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return bool(self._submit(job, priority=_PRIO_CRITICAL))

    def accept_task(
        self,
        *,
        local_key: str,
        fingerprint: str,
        stream_id: str,
        surface: str,
        app_key: str | None,
        task_ref: str | None = None,
        assistant_ref: str | None = None,
        assistant_kind: str | None = None,
        owner_token: str | None = None,
        limit_bytes: int = LOCAL_HARD_MAX_BYTES,
    ) -> tuple[TaskRecord, QueuedEvent | None, bool]:
        """Atomically register the task map and enqueue task.accepted.

        Returns ``(task_record, event_or_none, created)``. Same local key with a
        matching fingerprint returns the existing mapping without a new event.
        """
        local_hash = _hash_key(local_key)
        fingerprint_hash = _hash_key(fingerprint)

        def job(conn: sqlite3.Connection) -> tuple[TaskRecord, QueuedEvent | None, bool]:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM task_map WHERE local_key_hash=?",
                    (local_hash,),
                ).fetchone()
                if existing is not None:
                    if str(existing["fingerprint_hash"]) != fingerprint_hash:
                        raise OutboxConflict("TASK_KEY_CONFLICT")
                    conn.execute("COMMIT")
                    return _task_from_row(existing), None, False
                resolved_ref = task_ref or str(uuid.uuid4())
                now = time.time()
                fields: dict[str, Any] = {"task_ref": resolved_ref, "surface": surface}
                if app_key is not None:
                    fields["app_key"] = app_key
                if assistant_ref is not None and assistant_kind is not None:
                    fields["assistant_ref"] = assistant_ref
                    fields["assistant_kind"] = assistant_kind
                event = self._insert_event_tx(
                    conn,
                    stream_id,
                    "task.accepted",
                    fields,
                    limit_bytes=limit_bytes,
                    reserve_new_task=True,
                )
                conn.execute(
                    "INSERT INTO task_map(local_key_hash, stream_id, task_ref, surface, app_key, fingerprint_hash,"
                    " phase, owner_token, accepted_event_id, accepted_seq, accepted_acked, finished_acked, delivery_released,"
                    " created_at, updated_at) VALUES (?,?,?,?,?,?, 'pending_ack', ?, ?, ?, 0, 0, 0, ?, ?)",
                    (
                        local_hash,
                        stream_id,
                        resolved_ref,
                        surface,
                        app_key,
                        fingerprint_hash,
                        owner_token,
                        event.event_id,
                        event.seq,
                        now,
                        now,
                    ),
                )
                self._active_task_count += 1
                row = conn.execute("SELECT * FROM task_map WHERE local_key_hash=?", (local_hash,)).fetchone()
                conn.execute("COMMIT")
                return _task_from_row(row), event, True
            except OutboxConflict:
                conn.execute("ROLLBACK")
                raise
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return self._submit(job)

    def claim_task_dispatch(
        self,
        stream_id: str,
        task_ref: str,
        owner_token: str,
        *,
        allow_unacked: bool = False,
    ) -> bool:
        """Atomically grant the single dispatch right to the original waiting holder."""
        if not owner_token:
            return False

        def job(conn: sqlite3.Connection) -> bool:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if allow_unacked:
                    cur = conn.execute(
                        "UPDATE task_map SET phase='dispatched', updated_at=?"
                        " WHERE stream_id=? AND task_ref=? AND phase IN ('pending_ack','accepted')"
                        " AND owner_token=? AND finished_event_id IS NULL",
                        (time.time(), stream_id, task_ref, owner_token),
                    )
                else:
                    cur = conn.execute(
                        "UPDATE task_map SET phase='dispatched', updated_at=?"
                        " WHERE stream_id=? AND task_ref=? AND phase='accepted'"
                        " AND accepted_acked=1 AND owner_token=? AND finished_event_id IS NULL",
                        (time.time(), stream_id, task_ref, owner_token),
                    )
                conn.execute("COMMIT")
                return cur.rowcount == 1
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return bool(self._submit(job, priority=_PRIO_CRITICAL))

    def revoke_task_owner(self, stream_id: str, task_ref: str, owner_token: str) -> TaskRecord | None:
        """Atomically revoke dispatch intent if the task has not already been dispatched."""

        def job(conn: sqlite3.Connection) -> TaskRecord | None:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE task_map SET owner_token=NULL, updated_at=?"
                    " WHERE stream_id=? AND task_ref=? AND owner_token=?"
                    " AND phase IN ('prepared','pending_ack','accepted') AND finished_event_id IS NULL",
                    (time.time(), stream_id, task_ref, owner_token),
                )
                row = conn.execute(
                    "SELECT * FROM task_map WHERE stream_id=? AND task_ref=?",
                    (stream_id, task_ref),
                ).fetchone()
                conn.execute("COMMIT")
                return _task_from_row(row) if row else None
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return self._submit(job, priority=_PRIO_CRITICAL)

    def claim_delivery_release(self, stream_id: str, task_ref: str) -> bool:
        """Atomically claim the single first-delivery release right for a generated task."""

        def job(conn: sqlite3.Connection) -> bool:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE task_map SET delivery_released=1, updated_at=?"
                    " WHERE stream_id=? AND task_ref=? AND finished_result='generated'"
                    " AND delivery_released=0 AND receipt_event_id IS NULL",
                    (time.time(), stream_id, task_ref),
                )
                conn.execute("COMMIT")
                return cur.rowcount == 1
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return bool(self._submit(job, priority=_PRIO_CRITICAL))

    def get_task_by_local_key(self, local_key: str) -> TaskRecord | None:
        local_hash = _hash_key(local_key)

        def job(conn: sqlite3.Connection) -> TaskRecord | None:
            row = conn.execute("SELECT * FROM task_map WHERE local_key_hash=?", (local_hash,)).fetchone()
            return _task_from_row(row) if row else None

        return self._submit(job)

    def get_task_by_accepted_event(self, event_id: str) -> TaskRecord | None:
        def job(conn: sqlite3.Connection) -> TaskRecord | None:
            row = conn.execute(
                "SELECT * FROM task_map WHERE accepted_event_id=?",
                (event_id,),
            ).fetchone()
            return _task_from_row(row) if row else None

        return self._submit(job)

    def get_task_by_ref(self, stream_id: str, task_ref: str) -> TaskRecord | None:
        def job(conn: sqlite3.Connection) -> TaskRecord | None:
            row = conn.execute(
                "SELECT * FROM task_map WHERE stream_id=? AND task_ref=?",
                (stream_id, task_ref),
            ).fetchone()
            return _task_from_row(row) if row else None

        return self._submit(job)

    def get_task_by_ref_any_stream(self, task_ref: str) -> TaskRecord | None:
        def job(conn: sqlite3.Connection) -> TaskRecord | None:
            row = conn.execute(
                "SELECT * FROM task_map WHERE task_ref=? ORDER BY created_at DESC LIMIT 1",
                (task_ref,),
            ).fetchone()
            return _task_from_row(row) if row else None

        return self._submit(job)

    def set_task_phase(
        self,
        stream_id: str,
        task_ref: str,
        phase: str,
        *,
        expected: tuple[str, ...] | None = None,
    ) -> bool:
        def job(conn: sqlite3.Connection) -> bool:
            if expected:
                placeholders = ",".join("?" for _ in expected)
                cursor = conn.execute(
                    f"UPDATE task_map SET phase=?, updated_at=? WHERE stream_id=? AND task_ref=? AND phase IN ({placeholders})",
                    (phase, time.time(), stream_id, task_ref, *expected),
                )
            else:
                cursor = conn.execute(
                    "UPDATE task_map SET phase=?, updated_at=? WHERE stream_id=? AND task_ref=?",
                    (phase, time.time(), stream_id, task_ref),
                )
            return bool(cursor.rowcount)

        return bool(self._submit(job, priority=_PRIO_CRITICAL))

    def mark_task_accepted(self, stream_id: str, task_ref: str) -> None:
        def job(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE task_map SET phase='accepted', accepted_acked=1, updated_at=?"
                " WHERE stream_id=? AND task_ref=? AND phase IN ('prepared','pending_ack')",
                (time.time(), stream_id, task_ref),
            )

        self._submit(job, priority=_PRIO_CRITICAL)

    def mark_task_finished(
        self,
        *,
        stream_id: str,
        task_ref: str,
        result: str,
        duration_ms: int,
        reason_code: str | None = None,
        assets: list[dict[str, Any]] | None = None,
        assets_truncated: bool | None = None,
        assets_omitted_count: int | None = None,
        high_risk_confirmed_count: int | None = None,
        high_risk_denied_count: int | None = None,
    ) -> QueuedEvent | None:
        """Enqueue the single terminal event for a task; idempotent for the same task."""

        def job(conn: sqlite3.Connection) -> QueuedEvent | None:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM task_map WHERE stream_id=? AND task_ref=?",
                    (stream_id, task_ref),
                ).fetchone()
                if row is None:
                    conn.execute("ROLLBACK")
                    raise OutboxError("TASK_NOT_FOUND")
                if row["finished_event_id"]:
                    conn.execute("COMMIT")
                    return None
                fields: dict[str, Any] = {
                    "task_ref": task_ref,
                    "result": result,
                    "duration_ms": max(0, int(duration_ms)),
                }
                if reason_code:
                    fields["reason_code"] = reason_code
                if assets:
                    fields["assets"] = assets
                    if assets_truncated is True and assets_omitted_count and assets_omitted_count > 0:
                        fields["assets_truncated"] = True
                        fields["assets_omitted_count"] = int(assets_omitted_count)
                if high_risk_confirmed_count is not None and high_risk_confirmed_count >= 0:
                    fields["high_risk_confirmed_count"] = int(high_risk_confirmed_count)
                if high_risk_denied_count is not None and high_risk_denied_count >= 0:
                    fields["high_risk_denied_count"] = int(high_risk_denied_count)
                event = self._insert_event_tx(
                    conn,
                    stream_id,
                    "task.finished",
                    fields,
                    use_reserved_headroom=True,
                )
                conn.execute(
                    "UPDATE task_map SET finished_event_id=?, finished_seq=?, finished_result=?,"
                    " finished_reason_code=?, phase='terminal', owner_token=NULL, updated_at=?"
                    " WHERE stream_id=? AND task_ref=?",
                    (event.event_id, event.seq, result, reason_code, time.time(), stream_id, task_ref),
                )
                self._active_task_count = max(0, self._active_task_count - 1)
                conn.execute("COMMIT")
                return event
            except OutboxError:
                conn.execute("ROLLBACK")
                raise
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return self._submit(job, priority=_PRIO_CRITICAL)

    def mark_task_receipt(self, *, stream_id: str, task_ref: str, result: str) -> tuple[QueuedEvent | None, str]:
        """Enqueue the single ui.receipt for a generated task; returns (event_or_none, effective_result)."""

        def job(conn: sqlite3.Connection) -> tuple[QueuedEvent | None, str]:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM task_map WHERE stream_id=? AND task_ref=?",
                    (stream_id, task_ref),
                ).fetchone()
                if row is None:
                    conn.execute("ROLLBACK")
                    raise OutboxError("TASK_NOT_FOUND")
                if row["receipt_event_id"]:
                    conn.execute("COMMIT")
                    return None, str(row["receipt_result"] or result)
                if str(row["finished_result"] or "") != "generated":
                    conn.execute("ROLLBACK")
                    raise OutboxError("NOT_DELIVERABLE")
                event = self._insert_event_tx(
                    conn,
                    stream_id,
                    "ui.receipt",
                    {"task_ref": task_ref, "result": result},
                    use_reserved_headroom=True,
                )
                conn.execute(
                    "UPDATE task_map SET receipt_event_id=?, receipt_result=?, delivery_released=1, updated_at=?"
                    " WHERE stream_id=? AND task_ref=?",
                    (event.event_id, result, time.time(), stream_id, task_ref),
                )
                conn.execute("COMMIT")
                return event, result
            except OutboxError:
                conn.execute("ROLLBACK")
                raise
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return self._submit(job, priority=_PRIO_CRITICAL)

    # ------------------------------------------------------------------ delivery

    def pending_batches(
        self,
        *,
        limit_streams: int = 2,
        now: float | None = None,
        priority_stream_id: str = "",
        exclude_streams: set[str] | None = None,
    ) -> list[tuple[str, str, list[QueuedEvent]]]:
        """Select due batches using the composite index; never scans empty historical streams."""
        now_ts = time.time() if now is None else now
        excluded = set(exclude_streams or ())

        def job(conn: sqlite3.Connection) -> list[tuple[str, str, list[QueuedEvent]]]:
            due_streams_rows = conn.execute(
                "SELECT o.stream_id, s.login_ref, MIN(o.next_retry_at) AS earliest"
                " FROM outbox o JOIN stream_state s ON s.stream_id = o.stream_id"
                " WHERE o.status='pending' AND o.next_retry_at <= ?"
                " AND s.state NOT IN ('paused','expired','revoked')"
                " GROUP BY o.stream_id"
                " ORDER BY CASE WHEN o.stream_id = ? THEN 0 ELSE 1 END, earliest ASC",
                (now_ts, priority_stream_id),
            ).fetchall()
            result: list[tuple[str, str, list[QueuedEvent]]] = []
            for row in due_streams_rows:
                sid = str(row["stream_id"])
                if sid in excluded:
                    continue
                if len(result) >= limit_streams:
                    break
                # Single batch in flight per stream: skip streams that already have sending rows.
                in_flight = conn.execute(
                    "SELECT 1 FROM outbox WHERE stream_id=? AND status='sending' LIMIT 1",
                    (sid,),
                ).fetchone()
                if in_flight is not None:
                    continue
                rows = conn.execute(
                    "SELECT seq, event_id, kind, payload, ever_sent FROM outbox"
                    " WHERE stream_id=? AND status='pending' AND next_retry_at<=?"
                    " ORDER BY seq ASC LIMIT 50",
                    (sid, now_ts),
                ).fetchall()
                if not rows:
                    continue
                batch: list[QueuedEvent] = []
                bad_seqs: list[int] = []
                for seq, event_id, kind, blob, ever_sent in rows:
                    payload = unseal_json(bytes(blob), purpose=_PURPOSE_EVENT)
                    if payload is None:
                        bad_seqs.append(int(seq))
                        continue
                    batch.append(
                        QueuedEvent(
                            stream_id=sid,
                            seq=int(seq),
                            event_id=str(event_id),
                            kind=str(kind),
                            payload=payload,
                            ever_sent=bool(ever_sent),
                        )
                    )
                if bad_seqs:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        conn.executemany(
                            "UPDATE outbox SET status='quarantined', last_error_code='CORRUPT_PAYLOAD'"
                            " WHERE stream_id=? AND seq=?",
                            [(sid, s) for s in bad_seqs],
                        )
                        conn.execute("COMMIT")
                    except Exception:
                        conn.execute("ROLLBACK")
                if batch:
                    result.append((sid, str(row["login_ref"]), batch))
            return result

        return self._submit(job)

    def next_due_at(self) -> float | None:
        """Return earliest pending retry timestamp across active/replay streams, or None."""

        def job(conn: sqlite3.Connection) -> float | None:
            row = conn.execute(
                "SELECT MIN(o.next_retry_at) FROM outbox o"
                " JOIN stream_state s ON s.stream_id = o.stream_id"
                " WHERE o.status='pending' AND s.state NOT IN ('paused','expired','revoked')"
            ).fetchone()
            if row is None or row[0] is None:
                return None
            return float(row[0])

        return self._submit(job)

    def mark_sending(self, stream_id: str, seqs: list[int], *, now: float | None = None) -> None:
        if not seqs:
            return
        now_ts = time.time() if now is None else now

        def job(conn: sqlite3.Connection) -> None:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    "UPDATE outbox SET status='sending', sent_at=?, ever_sent=1"
                    " WHERE stream_id=? AND seq=? AND status='pending'",
                    [(now_ts, stream_id, int(seq)) for seq in seqs],
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        self._submit(job, priority=_PRIO_CRITICAL)

    def retry_sending(
        self,
        stream_id: str,
        seqs: list[int],
        *,
        delay_s: float | None = None,
        code: str,
        now: float | None = None,
        backoff_fn: Callable[[int], float] | None = None,
    ) -> None:
        if not seqs:
            return
        now_ts = time.time() if now is None else now

        def compute_delay(retry_count: int) -> float:
            if delay_s is not None:
                return max(0.0, float(delay_s))
            if backoff_fn is not None:
                return max(0.0, float(backoff_fn(retry_count)))
            return min(300.0, float(2 ** max(0, min(retry_count - 1, 8))))

        def job(conn: sqlite3.Connection) -> None:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for seq in seqs:
                    row = conn.execute(
                        "SELECT retry_count FROM outbox WHERE stream_id=? AND seq=? AND status='sending'",
                        (stream_id, int(seq)),
                    ).fetchone()
                    if row is None:
                        continue
                    retry_count = int(row[0] or 0) + 1
                    wait = compute_delay(retry_count)
                    conn.execute(
                        "UPDATE outbox SET status='pending', retry_count=?, next_retry_at=?, last_error_code=?"
                        " WHERE stream_id=? AND seq=?",
                        (retry_count, now_ts + wait, str(code or "RETRY")[:64], stream_id, int(seq)),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        self._submit(job, priority=_PRIO_CRITICAL)

    def quarantine_seqs(self, stream_id: str, seqs: list[int], *, code: str) -> int:
        if not seqs:
            return 0
        clean_code = str(code or "REJECTED")[:64]

        def job(conn: sqlite3.Connection) -> int:
            count = 0
            conn.execute("BEGIN IMMEDIATE")
            try:
                for seq in seqs:
                    row = conn.execute(
                        "SELECT event_id, kind FROM outbox WHERE stream_id=? AND seq=? AND status IN ('pending','sending')",
                        (stream_id, int(seq)),
                    ).fetchone()
                    if row is None:
                        continue
                    cur = conn.execute(
                        "UPDATE outbox SET status='quarantined', last_error_code=? WHERE stream_id=? AND seq=?",
                        (clean_code, stream_id, int(seq)),
                    )
                    if cur.rowcount:
                        count += 1
                    if str(row["kind"]) == "task.accepted":
                        conn.execute(
                            "UPDATE task_map SET phase='rejected', owner_token=NULL, updated_at=?"
                            " WHERE stream_id=? AND accepted_event_id=? AND phase IN ('prepared','pending_ack')",
                            (time.time(), stream_id, str(row["event_id"])),
                        )
                conn.execute("COMMIT")
                return count
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return int(self._submit(job, priority=_PRIO_CRITICAL))

    def apply_batch_ack(
        self,
        stream_id: str,
        items: list[dict[str, Any]],
        *,
        sent_batch: list[QueuedEvent] | None = None,
        response_stream_id: str | None = None,
        response_ack_through: int | None = None,
        now: float | None = None,
        backoff_fn: Callable[[int], float] | None = None,
    ) -> dict[str, Any]:
        """Strictly validate and apply per-item ACKs for this batch only.

        Rejects stream mismatch, watermark regression/out-of-range, duplicate
        conflicting items, or unexpected extra items without deleting rows.
        Updates task_map confirmation flags in the same transaction before
        removing confirmed payloads.
        """
        now_ts = time.time() if now is None else now
        if response_stream_id is not None and str(response_stream_id).strip().lower() != stream_id.lower():
            return {"valid": False, "reason": "STREAM_MISMATCH", "stored": 0, "duplicate": 0, "retry": 0, "rejected": 0}

        if response_ack_through is not None and _strict_int(response_ack_through) is None:
            return {"valid": False, "reason": "WATERMARK_INVALID", "stored": 0, "duplicate": 0, "retry": 0, "rejected": 0}

        expected_keys: set[tuple[str, int]] | None = None
        if sent_batch is not None:
            expected_keys = {(ev.event_id, ev.seq) for ev in sent_batch}

        by_key: dict[tuple[str, int], dict[str, Any]] = {}
        for item in items:
            if not isinstance(item, dict):
                return {"valid": False, "reason": "INVALID_ITEM", "stored": 0, "duplicate": 0, "retry": 0, "rejected": 0}
            ev_id = item.get("event_id")
            seq = _strict_int(item.get("seq"))
            status = item.get("status")
            if (
                not isinstance(ev_id, str)
                or not ev_id
                or seq is None
                or seq < 1
                or status not in ("stored", "duplicate", "retry", "rejected")
            ):
                return {"valid": False, "reason": "INVALID_ITEM", "stored": 0, "duplicate": 0, "retry": 0, "rejected": 0}
            key = (ev_id, seq)
            if expected_keys is not None and key not in expected_keys:
                return {"valid": False, "reason": "UNEXPECTED_ITEM", "stored": 0, "duplicate": 0, "retry": 0, "rejected": 0}
            prev = by_key.get(key)
            if prev is not None:
                if prev.get("status") != status or prev.get("code") != item.get("code"):
                    return {"valid": False, "reason": "DUPLICATE_CONFLICT", "stored": 0, "duplicate": 0, "retry": 0, "rejected": 0}
                continue
            by_key[key] = item

        def backoff(retry_count: int) -> float:
            if backoff_fn is not None:
                return max(0.0, float(backoff_fn(retry_count)))
            return min(300.0, float(2 ** max(0, min(retry_count - 1, 8))))

        def job(conn: sqlite3.Connection) -> dict[str, Any]:
            stored = duplicate = retry = rejected = 0
            acked_tasks: list[tuple[str, str]] = []
            rejected_tasks: list[tuple[str, str]] = []
            conn.execute("BEGIN IMMEDIATE")
            try:
                stream_row = conn.execute(
                    "SELECT next_seq, ack_through FROM stream_state WHERE stream_id=?",
                    (stream_id,),
                ).fetchone()
                if stream_row is None:
                    conn.execute("ROLLBACK")
                    raise OutboxError("STREAM_NOT_FOUND")
                next_seq = int(stream_row["next_seq"] or 1)
                ack = int(stream_row["ack_through"] or 0)
                max_allocated = max(0, next_seq - 1)
                if response_ack_through is not None:
                    if response_ack_through < ack or response_ack_through > max_allocated:
                        conn.execute("ROLLBACK")
                        return {
                            "valid": False,
                            "reason": "WATERMARK_INVALID",
                            "stored": 0,
                            "duplicate": 0,
                            "retry": 0,
                            "rejected": 0,
                            "ack_through": ack,
                        }

                target_keys = list(expected_keys) if expected_keys is not None else list(by_key.keys())
                bytes_removed = 0
                for event_id, seq in target_keys:
                    row = conn.execute(
                        "SELECT seq, event_id, kind, status, retry_count, length(payload) AS payload_len"
                        " FROM outbox WHERE stream_id=? AND seq=? AND event_id=?",
                        (stream_id, seq, event_id),
                    ).fetchone()
                    if row is None:
                        continue
                    current_status = str(row["status"])
                    if current_status == "quarantined":
                        continue
                    item = by_key.get((event_id, seq))
                    if item is None:
                        # Missing item in server response: keep pending for re-check, never delete.
                        if current_status == "sending":
                            next_count = int(row["retry_count"] or 0) + 1
                            conn.execute(
                                "UPDATE outbox SET status='pending', retry_count=?, next_retry_at=?, last_error_code='MISSING_ACK_ITEM'"
                                " WHERE stream_id=? AND seq=? AND event_id=?",
                                (next_count, now_ts + backoff(next_count), stream_id, seq, event_id),
                            )
                        continue
                    status = str(item["status"])
                    code = item.get("code")
                    kind = str(row["kind"])
                    if status in ("stored", "duplicate"):
                        if status == "stored":
                            stored += 1
                        else:
                            duplicate += 1
                        conn.execute(
                            "INSERT OR IGNORE INTO acked_events(stream_id, event_id, seq, kind, acked_at) VALUES (?,?,?,?,?)",
                            (stream_id, event_id, seq, kind, now_ts),
                        )
                        if kind == "task.accepted":
                            conn.execute(
                                "UPDATE task_map SET accepted_acked=1,"
                                " phase=CASE WHEN phase IN ('prepared','pending_ack') THEN 'accepted' ELSE phase END,"
                                " updated_at=? WHERE stream_id=? AND accepted_event_id=?",
                                (now_ts, stream_id, event_id),
                            )
                            acked_tasks.append(("task.accepted", event_id))
                        elif kind == "task.finished":
                            conn.execute(
                                "UPDATE task_map SET finished_acked=1, phase='terminal', updated_at=?"
                                " WHERE stream_id=? AND finished_event_id=?",
                                (now_ts, stream_id, event_id),
                            )
                            acked_tasks.append(("task.finished", event_id))
                        conn.execute(
                            "DELETE FROM outbox WHERE stream_id=? AND seq=? AND event_id=?",
                            (stream_id, seq, event_id),
                        )
                        bytes_removed += int(row["payload_len"] or 0)
                    elif status == "retry":
                        retry += 1
                        next_count = int(row["retry_count"] or 0) + 1
                        conn.execute(
                            "UPDATE outbox SET status='pending', retry_count=?, next_retry_at=?, last_error_code=?"
                            " WHERE stream_id=? AND seq=? AND event_id=?",
                            (next_count, now_ts + backoff(next_count), str(code or "RETRY")[:64], stream_id, seq, event_id),
                        )
                    elif status == "rejected":
                        rejected += 1
                        conn.execute(
                            "UPDATE outbox SET status='quarantined', last_error_code=?"
                            " WHERE stream_id=? AND seq=? AND event_id=?",
                            (str(code or "REJECTED")[:64], stream_id, seq, event_id),
                        )
                        if kind == "task.accepted":
                            conn.execute(
                                "UPDATE task_map SET phase='rejected', owner_token=NULL, updated_at=?"
                                " WHERE stream_id=? AND accepted_event_id=? AND phase IN ('prepared','pending_ack')",
                                (now_ts, stream_id, event_id),
                            )
                            rejected_tasks.append(("task.accepted", event_id))

                # Recompute contiguous ack watermark strictly from confirmed acked_events.
                while ack + 1 < next_seq:
                    in_outbox = conn.execute(
                        "SELECT 1 FROM outbox WHERE stream_id=? AND seq=?",
                        (stream_id, ack + 1),
                    ).fetchone()
                    if in_outbox is not None:
                        break
                    confirmed = conn.execute(
                        "SELECT 1 FROM acked_events WHERE stream_id=? AND seq=?",
                        (stream_id, ack + 1),
                    ).fetchone()
                    if confirmed is None:
                        break
                    ack += 1
                conn.execute(
                    "UPDATE stream_state SET ack_through=?, updated_at=? WHERE stream_id=?",
                    (ack, now_ts, stream_id),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

            self._payload_bytes = max(0, self._payload_bytes - bytes_removed)
            return {
                "valid": True,
                "stored": stored,
                "duplicate": duplicate,
                "retry": retry,
                "rejected": rejected,
                "ack_through": ack,
                "acked_tasks": acked_tasks,
                "rejected_tasks": rejected_tasks,
            }

        return self._submit(job, priority=_PRIO_CRITICAL)

    def stream_counts(self, stream_id: str) -> dict[str, int]:
        def job(conn: sqlite3.Connection) -> dict[str, int]:
            counts = {"pending": 0, "sending": 0, "quarantined": 0}
            for status, count in conn.execute(
                "SELECT status, COUNT(*) FROM outbox WHERE stream_id=? GROUP BY status",
                (stream_id,),
            ).fetchall():
                counts[str(status)] = int(count)
            return counts

        return self._submit(job)

    def is_event_settled(self, stream_id: str, event_id: str) -> bool:
        """True ONLY when the target event has explicit confirmation evidence."""
        return self.event_status(stream_id, event_id) == "settled"

    def event_status(self, stream_id: str, event_id: str) -> str:
        """Return explicit status: 'settled', 'pending', 'sending', 'quarantined', 'expired', or 'unknown'.

        Never treats a missing outbox row as confirmed without ack evidence.
        """

        def job(conn: sqlite3.Connection) -> str:
            row = conn.execute(
                "SELECT status FROM outbox WHERE stream_id=? AND event_id=?",
                (stream_id, event_id),
            ).fetchone()
            if row is not None:
                return str(row["status"])
            acked = conn.execute(
                "SELECT 1 FROM acked_events WHERE stream_id=? AND event_id=?",
                (stream_id, event_id),
            ).fetchone()
            if acked is not None:
                return "settled"
            trow = conn.execute(
                "SELECT accepted_event_id, accepted_acked, finished_event_id, finished_acked"
                " FROM task_map WHERE stream_id=? AND (accepted_event_id=? OR finished_event_id=?)",
                (stream_id, event_id, event_id),
            ).fetchone()
            if trow is not None:
                if trow["accepted_event_id"] == event_id and int(trow["accepted_acked"] or 0) == 1:
                    return "settled"
                if trow["finished_event_id"] == event_id and int(trow["finished_acked"] or 0) == 1:
                    return "settled"
            srow = conn.execute(
                "SELECT state FROM stream_state WHERE stream_id=?",
                (stream_id,),
            ).fetchone()
            if srow is not None and str(srow["state"]) in ("expired", "revoked"):
                return "expired"
            return "unknown"

        return str(self._submit(job))

    def drop_stream_payloads(self, stream_id: str, *, keep_quarantined: bool = False) -> int:
        """Drop disallowed/expired payloads for a stream (default includes quarantined payloads)."""

        def job(conn: sqlite3.Connection) -> int:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if keep_quarantined:
                    size_row = conn.execute(
                        "SELECT COALESCE(SUM(length(payload)), 0) FROM outbox WHERE stream_id=? AND status<>'quarantined'",
                        (stream_id,),
                    ).fetchone()
                    cursor = conn.execute(
                        "DELETE FROM outbox WHERE stream_id=? AND status<>'quarantined'",
                        (stream_id,),
                    )
                else:
                    size_row = conn.execute(
                        "SELECT COALESCE(SUM(length(payload)), 0) FROM outbox WHERE stream_id=?",
                        (stream_id,),
                    ).fetchone()
                    cursor = conn.execute("DELETE FROM outbox WHERE stream_id=?", (stream_id,))
                removed_bytes = int(size_row[0] or 0) if size_row else 0
                conn.execute(
                    "UPDATE stream_state SET state='expired', updated_at=? WHERE stream_id=?",
                    (time.time(), stream_id),
                )
                conn.execute("COMMIT")
                self._payload_bytes = max(0, self._payload_bytes - removed_bytes)
                return int(cursor.rowcount or 0)
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return int(self._submit(job, priority=_PRIO_CRITICAL))

    def prune_stale_records(self, *, acked_max_age_s: float = 86400.0, terminal_task_max_age_s: float = 86400.0) -> int:
        """Bounded low-frequency cleanup of old acked_events and expired streams without dependencies."""
        cutoff_ack = time.time() - max(300.0, acked_max_age_s)
        cutoff_task = time.time() - max(300.0, terminal_task_max_age_s)

        def job(conn: sqlite3.Connection) -> int:
            removed = 0
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "DELETE FROM acked_events WHERE acked_at < ? AND stream_id IN"
                    " (SELECT stream_id FROM stream_state WHERE state='expired')",
                    (cutoff_ack,),
                )
                removed += int(cur.rowcount or 0)
                # Only prune terminal tasks whose stream is expired and past retry/reconcile window.
                cur2 = conn.execute(
                    "DELETE FROM task_map WHERE updated_at < ? AND phase IN ('terminal','rejected')"
                    " AND stream_id IN (SELECT stream_id FROM stream_state WHERE state='expired')",
                    (cutoff_task,),
                )
                removed += int(cur2.rowcount or 0)
                conn.execute("COMMIT")
                return removed
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return int(self._submit(job))

    def quarantine_diagnostics(self, stream_id: str) -> list[dict[str, Any]]:
        def job(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT seq, kind, last_error_code FROM outbox WHERE stream_id=? AND status='quarantined' ORDER BY seq",
                (stream_id,),
            ).fetchall()
            return [{"seq": int(r[0]), "kind": str(r[1]), "code": str(r[2] or "")} for r in rows]

        return self._submit(job)


def _task_from_row(row: sqlite3.Row) -> TaskRecord:
    keys = set(row.keys())
    return TaskRecord(
        local_key_hash=str(row["local_key_hash"]),
        stream_id=str(row["stream_id"]),
        task_ref=str(row["task_ref"]),
        surface=str(row["surface"]),
        app_key=str(row["app_key"]) if row["app_key"] is not None else None,
        fingerprint_hash=str(row["fingerprint_hash"]),
        phase=str(row["phase"]),
        accepted_event_id=str(row["accepted_event_id"]) if row["accepted_event_id"] else None,
        accepted_seq=int(row["accepted_seq"]) if row["accepted_seq"] is not None else None,
        finished_event_id=str(row["finished_event_id"]) if row["finished_event_id"] else None,
        finished_seq=int(row["finished_seq"]) if row["finished_seq"] is not None else None,
        finished_result=str(row["finished_result"]) if row["finished_result"] else None,
        receipt_event_id=str(row["receipt_event_id"]) if row["receipt_event_id"] else None,
        receipt_result=str(row["receipt_result"]) if row["receipt_result"] else None,
        owner_token=str(row["owner_token"]) if "owner_token" in keys and row["owner_token"] else None,
        accepted_acked=bool(row["accepted_acked"]) if "accepted_acked" in keys else False,
        finished_acked=bool(row["finished_acked"]) if "finished_acked" in keys else False,
        delivery_released=int(row["delivery_released"]) if "delivery_released" in keys and row["delivery_released"] is not None else 0,
        finished_reason_code=str(row["finished_reason_code"]) if "finished_reason_code" in keys and row["finished_reason_code"] else None,
        has_locator=("locator_blob" in keys and row["locator_blob"] is not None),
    )
