"""Bounded, session-local consumption of authorized MCP page streams."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from threading import Event
from typing import TypeVar
from urllib.parse import urlparse

from .session_storage import temporary_index
from .batch_store import BatchWriter, DatasetRows, check_cancel, check_disk, desktop_job, encode, preview, publication_guard
from .datasets import _redact_credentials, check_requested_scope, is_masked, snapshot_key
from .errors import WorkbenchError

_T = TypeVar("_T")


def _fail(code: str):
    raise WorkbenchError(409, code, "未能核实完整数据，请检查权限、范围和唯一键，从首页重试或导入系统导出文件")


def _key(row, paths):
    values = [snapshot_key(row, path) for path in paths]
    if not values or not all((type(v) is int and abs(v) < 2**53)
                             or isinstance(v, str) and v.strip() and len(v) <= 512 and not is_masked(v) for v in values):
        _fail("COLLECTION_KEY_MISSING")
    return encode(values)


@desktop_job
def _collect(session, app, tab, origins, args, name, pull, cancelled):
    from .datasets import FieldCoverage

    fields = FieldCoverage()
    pages = [[], []]
    snapshot_key = None
    paths = args.get("record_key")
    paths = [paths] if isinstance(paths, str) else paths
    continuation = None
    seen_tokens: set[str] = set()
    with BatchWriter(session) as writer, temporary_index(session) as tmp, closing(
        sqlite3.connect(str(Path(tmp) / "keys.db"))
    ) as db:
        db.execute("PRAGMA cache_size=-4096")
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("CREATE TABLE seen(k BLOB PRIMARY KEY, digest BLOB) WITHOUT ROWID")
        for seq in range(2 * args["max_pages"] + 1):
            if cancelled.is_set():
                _fail("COLLECTION_INTERRUPTED")
            part = pull(continuation)
            if not isinstance(part, dict):
                _fail("COLLECTION_RESPONSE_INVALID")
            if part.get("ok") is not True:
                _fail(str(part.get("error") or "COLLECTION_INTERRUPTED"))
            if type(part.get("sequence")) is not int or part["sequence"] != seq or type(part.get("done")) is not bool:
                _fail("COLLECTION_PAGE_GAP")
            if part["done"]:
                break
            turn = part.get("pass")
            rows = part.get("records")
            continuation = part.get("continuation")
            if (not isinstance(rows, list) or not isinstance(continuation, str) or not continuation.strip()
                    or continuation in seen_tokens or type(turn) is not int or turn not in (1, 2)
                    or (turn == 1 and pages[1]) or (turn == 2 and not pages[0])
                    or len(pages[turn - 1]) >= args["max_pages"]):
                _fail("COLLECTION_PAGE_GAP")
            seen_tokens.add(continuation)
            if not seq:
                snapshot_key = part.get("snapshot_key")
                if snapshot_key:
                    paths = [snapshot_key]
            if (snapshot_key != part.get("snapshot_key") or (snapshot_key and turn == 2)
                    or not isinstance(paths, list) or not 1 <= len(paths) <= 8
                    or not all(isinstance(p, str) and 0 < len(p) <= 120 for p in paths)):
                _fail("COLLECTION_KEY_REQUIRED")
            check_disk(Path(tmp), 8 * 1024 * 1024)
            pages[turn - 1].append(len(rows))
            for record in rows:
                if not isinstance(record, dict):
                    _fail("COLLECTION_RESPONSE_INVALID")
                if turn == 1:
                    fields.observe(record)
                row = _redact_credentials(record)
                key = _key(row, paths)
                digest = sha256(json.dumps(row, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).digest()
                if turn == 1:
                    if writer.count >= args["max_records"]:
                        _fail("ROW_LIMIT_REACHED")
                    if snapshot_key:
                        writer.add(row)
                        continue
                    try:
                        db.execute("INSERT INTO seen VALUES (?,?)", (sha256(key).digest(), digest))
                    except sqlite3.IntegrityError:
                        _fail("COLLECTION_DUPLICATE_KEY")
                    writer.add(row)
                elif db.execute("DELETE FROM seen WHERE k=? AND digest=?", (sha256(key).digest(), digest)).rowcount != 1:
                    _fail("COLLECTION_DATA_CHANGED")
        else:
            _fail("PAGE_LIMIT_REACHED")
        source = urlparse(str(part.get("source_url") or ""))
        if source.username is not None or f"{source.scheme}://{source.netloc}".lower() not in {o.lower() for o in origins}:
            _fail("DATASET_SOURCE_NOT_ALLOWED")
        count = writer.count
        if cancelled.is_set() or not pages[0] or len(pages[0]) != part.get("pages_fetched"):
            _fail("COLLECTION_INTERRUPTED")
        provenance = {"source_tab_id": tab, "field_coverage": fields.summary(), "schema_digest": fields.schema_digest()}
        if snapshot_key:
            proof = part.get("collection") or {}
            check_requested_scope(proof, args.get("scope_filters"))
            cov = part.get("coverage") or {}
            if cov.get("reason") == "COLLECTION_TOTAL_CONFLICT" or "conflicting_rows" in cov or "conflicting_page" in cov:
                raise WorkbenchError(409, "COLLECTION_TOTAL_CONFLICT", "来源总数或分页信号冲突", detail=cov)
            if (proof.get("key_path") != snapshot_key
                    or proof.get("page_rows") != pages[0] or proof.get("received_rows") != count
                    or proof.get("terminated") is not True or cov.get("status") != "complete"
                    or cov.get("captured_rows") != count or cov.get("captured_pages") != len(pages[0])
                    or cov.get("expected_rows", count) != count or cov.get("reason") or cov.get("issues")):
                _fail(cov.get("reason") or "COLLECTION_KEY_SET_CONFLICT")
            provenance.update(collection=proof, coverage=cov)
        else:
            if (not pages[1] or len(pages[1]) != part.get("second_pages") or sum(pages[1]) != count
                    or count != part.get("count") or part.get("total", count) not in (None, count)
                    or not re.fullmatch("[0-9a-f]{64}", str(part.get("scope_digest")))
                    or db.execute("SELECT 1 FROM seen LIMIT 1").fetchone()):
                _fail("COLLECTION_DATA_CHANGED")
            provenance["coverage"] = {
                "status": "unknown", "reason": "FULL_SCOPE_UNVERIFIED", "channel": "api_capture",
                "passes": 2, "scope_digest": part["scope_digest"], "traversal": "exhausted",
                "distinct_keys": count, "missing_keys": 0, "duplicate_keys": 0, "issues": [],
                "consistency": "matched" if count else "unchecked", "expected_rows": part.get("total"),
            }
        meta = writer.finish(name, "api_capture", source_app_id=app, source_url=part["source_url"],
                             pages_fetched=len(pages[0]), provenance=provenance)
        return meta, preview(DatasetRows(writer.root / meta["dataset_id"], meta))


class CaptureWorker:
    """Run one synchronous capture with serial callbacks on its owning event loop."""

    def __init__(self, verify_source: Callable[[], Awaitable[None]] | None = None):
        self._verify_source = verify_source
        self._active: asyncio.Task | None = None

    async def call(self, operation: Callable[[], Awaitable[_T]]) -> _T:
        # A callback queued by the worker may start after the caller requested cancellation.
        check_cancel()
        self._active = asyncio.current_task()
        try:
            return await operation()
        finally:
            self._active = None

    async def run(self, work: Callable[[Event], _T], progress: Callable[[int], None] | None = None) -> _T:
        from .runtime_execution import await_claimed_work

        async def authorize() -> None:
            if self._verify_source:
                await self.call(self._verify_source)

        def stop() -> None:
            cancelled.set()
            if self._active:
                self._active.cancel()

        with publication_guard(authorize, progress) as cancelled:
            worker = asyncio.create_task(asyncio.to_thread(work, cancelled))
            return await await_claimed_work(worker, stop)


async def capture_stream(
    session, app, tab, origins, args, name, read, *,
    verify_source: Callable[[], Awaitable[None]] | None = None,
    progress: Callable[[int], None] | None = None,
):
    worker = CaptureWorker(verify_source)
    loop = asyncio.get_running_loop()

    async def read_next(request):
        # Apply the deadline to the actual read so cancellation runs its cleanup before the worker exits.
        async with asyncio.timeout(45):
            return await worker.call(lambda: read(request))

    def pull(token):
        request = {**args, "stream_pages": True}
        if token:
            request["continuation"] = token
        return asyncio.run_coroutine_threadsafe(read_next(request), loop).result()

    try:
        async with asyncio.timeout(900):
            return await worker.run(
                lambda cancelled: _collect(session, app, tab, origins, args, name, pull, cancelled), progress,
            )
    except TimeoutError:
        _fail("COLLECTION_TIMEOUT")
    except (ValueError, sqlite3.Error, OSError, TypeError):
        _fail("DATASET_SAVE_FAILED")
