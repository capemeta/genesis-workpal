"""Durable cumulative input/output token totals for a product Session."""

from __future__ import annotations

import atexit
from collections import OrderedDict, deque
from collections.abc import Mapping, Sequence
from contextlib import closing
import contextvars
from pathlib import Path
import logging
import os
import sqlite3
import threading
import time
from typing import Any

from jiuwenswarm.common.config import get_config_without_symphony as get_config
from jiuwenswarm.common.sqlite_config import normalize_journal_mode, workspace_sqlite_journal_mode

logger = logging.getLogger(__name__)

_MAX_TOKEN_COUNT = (1 << 53) - 1
_CATEGORIES = ("main", "others")
_WRITE_LOCKS = tuple(threading.Lock() for _ in range(64))
_INITIALIZED_LEDGERS_MAX = 512
_INITIALIZED_LEDGERS: OrderedDict[tuple[str, str], tuple[int, int]] = OrderedDict()
_INITIALIZED_LEDGERS_LOCK = threading.Lock()
_WRITE_QUEUE_MAXSIZE = 1024
_DEFAULT_FLUSH_TIMEOUT_SECONDS = 10.0


def _ledger_file_identity(path: Path) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _is_ledger_initialized(path: Path, journal_mode: str) -> bool:
    key = (str(path.resolve()), journal_mode)
    ident = _ledger_file_identity(path)
    if ident is None:
        with _INITIALIZED_LEDGERS_LOCK:
            _INITIALIZED_LEDGERS.pop(key, None)
        return False
    with _INITIALIZED_LEDGERS_LOCK:
        cached = _INITIALIZED_LEDGERS.get(key)
        if cached == ident:
            _INITIALIZED_LEDGERS.move_to_end(key)
            return True
    return False


def _mark_ledger_initialized(path: Path, journal_mode: str) -> None:
    ident = _ledger_file_identity(path)
    if ident is None:
        return
    key = (str(path.resolve()), journal_mode)
    with _INITIALIZED_LEDGERS_LOCK:
        _INITIALIZED_LEDGERS[key] = ident
        _INITIALIZED_LEDGERS.move_to_end(key)
        while len(_INITIALIZED_LEDGERS) > _INITIALIZED_LEDGERS_MAX:
            _INITIALIZED_LEDGERS.popitem(last=False)


def _invalidate_ledger_initialized(path: Path, journal_mode: str) -> None:
    key = (str(path.resolve()), journal_mode)
    with _INITIALIZED_LEDGERS_LOCK:
        _INITIALIZED_LEDGERS.pop(key, None)


def _write_lock(path: Path):
    """Serialize same-process journal transitions without retaining every session path."""
    return _WRITE_LOCKS[hash(path.resolve()) % len(_WRITE_LOCKS)]


def _token_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= _MAX_TOKEN_COUNT else None


def classify_usage_owner(
    attribution: Mapping[str, Any] | None,
    *,
    fallback_role: str | None = None,
) -> str:
    """Put a model call into the main Agent or collaborator total."""
    values = attribution if isinstance(attribution, Mapping) else {}
    role = str(values.get("role") or fallback_role or "").strip().lower()
    if str(values.get("delegation_id") or "").strip():
        return "others"
    if role == "leader":
        return "main"
    if role == "teammate":
        return "others"
    depth = values.get("depth")
    if isinstance(depth, int) and not isinstance(depth, bool) and depth > 0:
        return "others"
    if any(str(values.get(key) or "").strip() for key in ("parent_invocation_id", "delegation_id")):
        return "others"
    path = values.get("agent_path")
    if isinstance(path, Sequence) and not isinstance(path, (str, bytes)) and len(path) > 1:
        return "others"
    if str(values.get("member_name") or "").strip():
        return "others"
    return "main"


class SessionTokenUsageLedger:
    """SQLite ledger keyed by Core's model-call request ID."""

    def __init__(self, session_dir: Path, session_id: str, *, journal_mode: str = "WAL") -> None:
        self._path = Path(session_dir) / "session_token_usage.sqlite3"
        self._session_id = session_id
        self._journal_mode = normalize_journal_mode(journal_mode)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        try:
            connection.execute("PRAGMA busy_timeout = 10000")
            if self._journal_mode == "DELETE":
                actual = connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
                if actual.upper() != self._journal_mode:
                    raise sqlite3.OperationalError("could not select SQLite DELETE journal mode")
                _invalidate_ledger_initialized(self._path, "WAL")
            return connection
        except Exception:
            connection.close()
            raise

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        connection.execute(f"PRAGMA journal_mode = {self._journal_mode}")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS usage_events (
                request_id TEXT PRIMARY KEY,
                category TEXT NOT NULL CHECK (category IN ('main', 'others')),
                input_tokens INTEGER,
                output_tokens INTEGER
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS usage_state (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                revision INTEGER NOT NULL
            )
            """
        )
        connection.execute("INSERT OR IGNORE INTO usage_state VALUES (1, 0)")

    def _insert_event(
        self,
        connection: sqlite3.Connection,
        request_id: str,
        category: str,
        safe_input: int | None,
        safe_output: int | None,
    ) -> None:
        connection.execute("BEGIN IMMEDIATE")
        try:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO usage_events
                    (request_id, category, input_tokens, output_tokens)
                VALUES (?, ?, ?, ?)
                """,
                (request_id, category, safe_input, safe_output),
            )
            if cursor.rowcount:
                connection.execute("UPDATE usage_state SET revision = revision + 1 WHERE singleton = 1")
            connection.commit()
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise

    def record(
        self,
        request_id: str,
        category: str,
        input_tokens: Any,
        output_tokens: Any,
    ) -> None:
        normalized_request_id = str(request_id or "").strip()
        if not normalized_request_id:
            raise ValueError("request_id is required")
        if category not in _CATEGORIES:
            raise ValueError("unsupported usage category")

        safe_input = _token_count(input_tokens)
        safe_output = _token_count(output_tokens)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock(self._path):
            with closing(self._connect()) as connection:
                initialized = _is_ledger_initialized(self._path, self._journal_mode)
                if not initialized:
                    self._ensure_schema(connection)
                    _mark_ledger_initialized(self._path, self._journal_mode)
                try:
                    self._insert_event(
                        connection,
                        normalized_request_id,
                        category,
                        safe_input,
                        safe_output,
                    )
                except sqlite3.OperationalError:
                    if not initialized:
                        raise
                    _invalidate_ledger_initialized(self._path, self._journal_mode)
                    self._ensure_schema(connection)
                    _mark_ledger_initialized(self._path, self._journal_mode)
                    self._insert_event(
                        connection,
                        normalized_request_id,
                        category,
                        safe_input,
                        safe_output,
                    )

    def snapshot(self) -> dict[str, Any]:
        flush_session_token_usage(self._session_id)
        if not self._path.exists():
            return self._empty_snapshot()
        with closing(self._connect()) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")
            table_rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            tables = {row[0] for row in table_rows}
            if not {"usage_events", "usage_state"}.issubset(tables):
                return self._empty_snapshot()
            return self._snapshot(connection)

    def _snapshot(self, connection: sqlite3.Connection) -> dict[str, Any]:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT revision FROM usage_state WHERE singleton = 1"
        ).fetchone()
        revision = int(row["revision"]) if row is not None else 0
        totals: dict[str, dict[str, int | None]] = {}
        for category in _CATEGORIES:
            aggregate = connection.execute(
                """
                SELECT COUNT(*) AS calls_total,
                       COUNT(input_tokens) AS input_calls,
                       SUM(input_tokens) AS input_tokens,
                       COUNT(output_tokens) AS output_calls,
                       SUM(output_tokens) AS output_tokens
                FROM usage_events WHERE category = ?
                """,
                (category,),
            ).fetchone()
            calls_total = int(aggregate["calls_total"])
            totals[category] = {
                "input_tokens": (
                    int(aggregate["input_tokens"]) if aggregate["input_tokens"] is not None
                    else 0 if calls_total == 0 else None
                ),
                "output_tokens": (
                    int(aggregate["output_tokens"]) if aggregate["output_tokens"] is not None
                    else 0 if calls_total == 0 else None
                ),
                "input_calls": int(aggregate["input_calls"]),
                "output_calls": int(aggregate["output_calls"]),
                "calls_total": calls_total,
            }
        return {
            "schema_version": 1,
            "revision": revision,
            "session_id": self._session_id,
            "main": totals["main"],
            "others": totals["others"],
        }

    def _empty_snapshot(self) -> dict[str, Any]:
        empty = {
            "input_tokens": None,
            "output_tokens": None,
            "input_calls": 0,
            "output_calls": 0,
            "calls_total": 0,
        }
        return {
            "schema_version": 1,
            "revision": 0,
            "session_id": self._session_id,
            "main": dict(empty),
            "others": dict(empty),
        }


class _SessionTokenUsageWriteQueue:
    """Bounded ordered background writer for per-turn token usage persistence.

    Guarantees:
    - Model calls never block on SQLite / file-lock I/O during normal turns.
    - All readers (``get_session_token_usage`` and ``SessionTokenUsageLedger.snapshot``)
      and turn boundaries (``after_invoke``) flush pending records for that
      ``session_id`` before returning, preserving strict read-after-write consistency.
    - When the queue reaches ``max_size``, callers fall back to synchronous
      persistence (backpressure) so usage records are never dropped and memory
      stays bounded.
    """

    def __init__(self, *, max_size: int = _WRITE_QUEUE_MAXSIZE) -> None:
        self._max_size = max(1, int(max_size))
        self._lock = threading.Lock()
        self._has_work = threading.Condition(self._lock)
        self._drained = threading.Condition(self._lock)
        self._queue: deque[tuple[str, contextvars.Context, dict[str, Any]]] = deque()
        self._pending_by_session: dict[str, int] = {}
        self._total_pending = 0
        self._worker: threading.Thread | None = None
        self._worker_ident: int | None = None

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        worker = threading.Thread(
            target=self._run,
            name="session-token-usage-writer",
            daemon=True,
        )
        self._worker = worker
        worker.start()

    def enqueue(
        self,
        session_id: str,
        captured_ctx: contextvars.Context,
        payload: dict[str, Any],
    ) -> bool:
        """Enqueue one usage record; return False when backpressure requires sync write."""
        sid = str(session_id or "").strip()
        if not sid:
            return False
        with self._lock:
            if len(self._queue) >= self._max_size:
                return False
            self._queue.append((sid, captured_ctx, payload))
            self._pending_by_session[sid] = self._pending_by_session.get(sid, 0) + 1
            self._total_pending += 1
            self._ensure_worker_locked()
            self._has_work.notify()
            return True

    def flush(
        self,
        session_id: str | None = None,
        *,
        timeout: float = _DEFAULT_FLUSH_TIMEOUT_SECONDS,
    ) -> bool:
        """Wait until pending writes for ``session_id`` (or all sessions) finish."""
        sid = str(session_id or "").strip() or None
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._lock:
            if self._worker_ident is not None and threading.get_ident() == self._worker_ident:
                return True
            while True:
                pending = (
                    self._pending_by_session.get(sid, 0)
                    if sid is not None
                    else self._total_pending
                )
                if pending <= 0:
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._drained.wait(timeout=remaining)

    def pending_count(self, session_id: str | None = None) -> int:
        sid = str(session_id or "").strip() or None
        with self._lock:
            if sid is not None:
                return self._pending_by_session.get(sid, 0)
            return self._total_pending

    def _run(self) -> None:
        with self._lock:
            self._worker_ident = threading.get_ident()
        try:
            while True:
                with self._lock:
                    while not self._queue:
                        self._has_work.wait()
                    sid, captured_ctx, payload = self._queue.popleft()
                try:
                    captured_ctx.run(_record_session_token_usage_resolved, **payload)
                except Exception:
                    logger.warning(
                        "[SessionTokenUsage] background write failed session_id=%s",
                        sid,
                        exc_info=True,
                    )
                finally:
                    with self._lock:
                        self._total_pending = max(0, self._total_pending - 1)
                        rem = self._pending_by_session.get(sid, 0) - 1
                        if rem <= 0:
                            self._pending_by_session.pop(sid, None)
                        else:
                            self._pending_by_session[sid] = rem
                        self._drained.notify_all()
        finally:
            with self._lock:
                if self._worker_ident == threading.get_ident():
                    self._worker_ident = None


_TOKEN_USAGE_WRITER = _SessionTokenUsageWriteQueue()
atexit.register(lambda: _TOKEN_USAGE_WRITER.flush(timeout=5.0))


def _record_session_token_usage_resolved(
    *,
    session_dir: Path,
    session_id: str,
    request_id: str,
    attribution: Mapping[str, Any] | None,
    input_tokens: Any,
    output_tokens: Any,
    fallback_role: str | None,
    journal_mode: str,
) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle

    with lifecycle.resource_lock("session", session_id):
        lifecycle.write_guard(session_id)
        ledger = SessionTokenUsageLedger(
            session_dir,
            session_id,
            journal_mode=journal_mode,
        )
        ledger.record(
            request_id,
            classify_usage_owner(attribution, fallback_role=fallback_role),
            input_tokens,
            output_tokens,
        )


def enqueue_session_token_usage(
    *,
    session_id: str,
    request_id: str,
    attribution: Mapping[str, Any] | None,
    input_tokens: Any,
    output_tokens: Any,
    fallback_role: str | None = None,
) -> None:
    """Persist one provider usage record asynchronously with backpressure fallback.

    Resolves ``session_dir`` / ``journal_mode`` and snapshots ``contextvars`` on
    the caller thread so tenant-scoped paths and caller context propagate intact.
    """
    from jiuwenswarm.server.runtime.session import session_history

    normalized_request_id = str(request_id or "").strip()
    if not normalized_request_id:
        raise ValueError("request_id is required")
    session_dir, error = session_history.resolve_session_dir(session_id)
    if error or session_dir is None:
        raise ValueError("invalid session_id")
    journal_mode = workspace_sqlite_journal_mode(get_config()) or "WAL"
    payload = {
        "session_dir": session_dir,
        "session_id": session_id,
        "request_id": normalized_request_id,
        "attribution": dict(attribution) if isinstance(attribution, Mapping) else None,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "fallback_role": fallback_role,
        "journal_mode": journal_mode,
    }
    captured_ctx = contextvars.copy_context()
    if not _TOKEN_USAGE_WRITER.enqueue(session_id, captured_ctx, payload):
        _record_session_token_usage_resolved(**payload)


def flush_session_token_usage(
    session_id: str | None = None,
    *,
    timeout: float = _DEFAULT_FLUSH_TIMEOUT_SECONDS,
) -> bool:
    """Synchronously wait for pending background token usage writes to land."""
    return _TOKEN_USAGE_WRITER.flush(session_id, timeout=timeout)


def flush_pending_writes(timeout: float = _DEFAULT_FLUSH_TIMEOUT_SECONDS) -> bool:
    """Drain all queued token usage writes (aligns with session_history/session_metadata)."""
    return flush_session_token_usage(None, timeout=timeout)


async def flush_session_token_usage_async(
    session_id: str | None = None,
    *,
    timeout: float = _DEFAULT_FLUSH_TIMEOUT_SECONDS,
) -> bool:
    """Asynchronously wait for pending background token usage writes without blocking the loop."""
    if _TOKEN_USAGE_WRITER.pending_count(session_id) <= 0:
        return True
    import asyncio

    return await asyncio.to_thread(
        _TOKEN_USAGE_WRITER.flush,
        session_id,
        timeout=timeout,
    )


def record_session_token_usage(
    *,
    session_id: str,
    request_id: str,
    attribution: Mapping[str, Any] | None,
    input_tokens: Any,
    output_tokens: Any,
    fallback_role: str | None = None,
) -> None:
    """Record one provider result under the durable product Session."""
    from jiuwenswarm.server.runtime.session import session_history

    session_dir, error = session_history.resolve_session_dir(session_id)
    if error or session_dir is None:
        raise ValueError("invalid session_id")
    journal_mode = workspace_sqlite_journal_mode(get_config()) or "WAL"
    _record_session_token_usage_resolved(
        session_dir=session_dir,
        session_id=session_id,
        request_id=request_id,
        attribution=attribution,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        fallback_role=fallback_role,
        journal_mode=journal_mode,
    )


def get_session_token_usage(session_id: str) -> dict[str, Any]:
    """Read the durable cumulative usage snapshot for a product Session."""
    from jiuwenswarm.server.runtime.session import session_history

    flush_session_token_usage(session_id)
    history_path = session_history.get_read_history_path(session_id)
    return SessionTokenUsageLedger(
        history_path.parent, session_id,
        journal_mode=workspace_sqlite_journal_mode(get_config()) or "WAL",
    ).snapshot()
