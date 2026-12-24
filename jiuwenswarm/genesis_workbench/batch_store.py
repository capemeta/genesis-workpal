"""Bounded desktop jobs and immutable, independently hashed record blocks."""

from __future__ import annotations

from collections.abc import Iterator
import asyncio
from contextlib import closing, contextmanager
from contextvars import ContextVar
import sqlite3
from dataclasses import dataclass
from functools import wraps
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
import shutil
import threading
from typing import Any
from uuid import uuid4

from .errors import WorkbenchError
from .models import utc_now_iso

MIB = 1024 * 1024
BLOCK_BYTES = MIB
BLOCK_ROWS = 1000
MAX_COLUMNS = 512
MAX_EXPORT_CELLS = 2_000_000
MAX_ARTIFACT_BYTES = 16 * MIB
MAX_GROUPS = 10_000
MAX_DATASET_ROWS = 1_000_000
_LOCK = threading.RLock()
_TURN = ContextVar("workbench_publication", default=None)


@dataclass(frozen=True)
class Budget:
    rows: int
    size: int
    session: int


_PROFILES = {
    "compact": Budget(50_000, 32 * MIB, 256 * MIB),
    "standard": Budget(200_000, 128 * MIB, 1024 * MIB),
    "large": Budget(MAX_DATASET_ROWS, 512 * MIB, 3072 * MIB),
}


def budget() -> Budget:
    profile = os.getenv("WORKPAL_DATA_PROFILE", "standard").strip().lower()
    return _PROFILES.get(profile, _PROFILES["compact"])


def check_size(rows: int, size: int) -> None:
    limit = budget()
    if rows > limit.rows or size > limit.size:
        raise WorkbenchError(
            413, "DATASET_BUDGET_EXCEEDED",
            f"超过桌面单份数据预算（{limit.rows} 行或 {limit.size // MIB} MiB），未保存结果。请按时间或业务范围分批。",
        )


def check_export(rows: int, columns: int, size: int = 0):
    if rows * columns > MAX_EXPORT_CELLS or size > MAX_ARTIFACT_BYTES:
        raise WorkbenchError(413, "EXPORT_CELL_LIMIT", "明细超过 200 万单元格或文件超过 16 MiB，请缩小范围或导出汇总")


def session_usage(root: Path) -> int:
    """Include the entire owning session of a work/datasets root."""
    from .session_storage import session_storage_summary

    if root.parts[-2:] != ("work", "datasets"):
        raise ValueError("Expected session dataset root")
    return session_storage_summary(root.parent.parent)["total_bytes"]


def check_session(size: int):
    if size > budget().session:
        raise WorkbenchError(413, "DATASET_SESSION_LIMIT", "会话数据空间已满，请清理旧数据或缩小范围")


def preview(records) -> list[dict]:
    sample = []
    used = 0
    for row in islice(records, 3):
        used += len(encode(row))
        if used > 2048:
            break
        sample.append(row)
    return sample


def check_disk(root: Path, reserve: int = 0) -> None:
    if shutil.disk_usage(root).free < 512 * MIB + reserve:
        raise WorkbenchError(507, "DATASET_DISK_LOW", "可用空间不足，请清理磁盘后重试")


@contextmanager
def publication_guard(authorize, progress=None):
    """Carry the initiating turn's cancellation and permission checks into worker threads."""
    cancelled = threading.Event()
    loop = asyncio.get_running_loop()

    def check():
        if cancelled.is_set():
            raise WorkbenchError(409, "COLLECTION_INTERRUPTED", "任务已经停止")
        if authorize:
            pending = asyncio.run_coroutine_threadsafe(authorize(), loop)
            try:
                pending.result(timeout=30)
            except TimeoutError as exc:
                pending.cancel()
                raise WorkbenchError(409, "COLLECTION_TIMEOUT", "无法及时复核权限，已停止发布") from exc
        if cancelled.is_set():
            raise WorkbenchError(409, "COLLECTION_INTERRUPTED", "任务已经停止")

    def report(count):
        if progress and not cancelled.is_set():
            loop.call_soon_threadsafe(progress, count)

    token = _TURN.set((check, report, cancelled))
    try:
        yield cancelled
    finally:
        cancelled.set()
        _TURN.reset(token)


def before_publish():
    guard = _TURN.get()
    if guard:
        guard[0]()


def check_cancel():
    guard = _TURN.get()
    if guard and guard[2].is_set():
        raise WorkbenchError(409, "COLLECTION_INTERRUPTED", "任务已经停止")


@contextmanager
def job():
    if not _LOCK.acquire(blocking=False):
        raise WorkbenchError(409, "DATASET_BUSY", "桌面正在处理另一份数据，请稍后重试")
    try:
        yield
    finally:
        _LOCK.release()


def desktop_job(func):
    @wraps(func)
    def execute(*args, **kwargs):
        with job():
            return func(*args, **kwargs)
    return execute


def encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def atomic(path: Path, payload: bytes) -> None:
    temporary = path.with_name("." + uuid4().hex[:12])
    with temporary.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def read_block(path: Path, expected: str) -> bytes:
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Unexpected block path")
    with path.open("rb") as stream:
        raw = stream.read(BLOCK_BYTES + 1)
    if len(raw) > BLOCK_BYTES or sha256(raw).hexdigest() != expected:
        raise ValueError("Invalid block")
    return raw


class DatasetRows:
    """Repeatable scan with bounded previews. No implicit conversion to one large list."""

    def __init__(self, directory: Path, meta: dict[str, Any]):
        self.directory = directory
        self.count = meta["total_records"]
        self.size = meta["storage_bytes"]
        self.digest = meta["records_sha256"]
        self.manifest = meta["manifest_sha256"]
        self.proof = meta.get("collection")
        self.filters = (self.proof or {}).get("scope_values") if meta.get("source_kind") == "api_capture" else None
        check_size(self.count, self.size)

    def __len__(self):
        return self.count

    def __getitem__(self, item):
        if isinstance(item, slice):
            start, end, step = item.indices(len(self))
            if step != 1 or end - start > BLOCK_ROWS:
                raise WorkbenchError(413, "DATASET_PREVIEW_LIMIT", "请分页查看数据")
            return list(islice(self, start, end))
        index = item if item >= 0 else self.count + item
        if not 0 <= index < self.count:
            raise IndexError
        return next(islice(self, index, index + 1))

    def __iter__(self):
        try:
            yield from self._scan()
        except (ValueError, OSError, TypeError, RecursionError) as exc:
            raise WorkbenchError(409, "DATASET_UNAVAILABLE", "数据分块校验失败，请重新采集") from exc

    def _scan(self) -> Iterator[dict[str, Any]]:
        blocks = json.loads(read_block(self.directory / "manifest.json", self.manifest))
        digest = sha256(b"[")
        count, size = 0, 2
        for seq, expected in enumerate(blocks):
            check_cancel()
            raw = read_block(self.directory / f"{seq}.json", expected)
            rows = json.loads(raw)
            if not isinstance(rows, list) or not 0 < len(rows) <= BLOCK_ROWS or any(not isinstance(r, dict) for r in rows):
                raise ValueError("Invalid block records")
            if seq:
                digest.update(b",")
            digest.update(raw[1:-1])
            count += len(rows)
            size += len(raw) - 2 + bool(seq)
            if count > self.count or size > self.size:
                raise ValueError("Oversized block")
            yield from rows
        digest.update(b"]")
        if count != self.count or size != self.size or digest.hexdigest() != self.digest:
            raise ValueError("Incomplete dataset")

    def verify(self):
        if not self.proof:
            for _ in self:
                pass
            return
        # Bind the persisted key stream independently of the browser's end marker.
        from .datasets import checked_scope_rows, snapshot_key

        ordered = sha256(b"[")
        try:
            from .session_storage import temporary_index

            with temporary_index(self.directory.parents[2]) as tmp, closing(
                sqlite3.connect(str(Path(tmp) / "ids.db"))
            ) as db:
                db.execute("PRAGMA cache_size=-4096")
                db.execute("PRAGMA journal_mode=OFF")
                db.execute("CREATE TABLE seen(k BLOB PRIMARY KEY) WITHOUT ROWID")
                for index, row in enumerate(checked_scope_rows(self, self.filters)):
                    if index % 4096 == 0:
                        check_disk(Path(tmp), 8 * MIB)
                    value = snapshot_key(row, self.proof["key_path"])
                    if value is None:
                        raise WorkbenchError(409, "COLLECTION_KEY_MISSING", "快照记录缺少业务键")
                    key = encode(value)
                    db.execute("INSERT INTO seen VALUES (?)", (sha256(key).digest(),))
                    if index:
                        ordered.update(b",")
                    ordered.update(key)
        except sqlite3.IntegrityError as exc:
            raise WorkbenchError(409, "COLLECTION_DUPLICATE_KEY", "快照存在重复键") from exc
        except sqlite3.Error as exc:
            raise WorkbenchError(507, "DATASET_SAVE_FAILED", "无法建立业务键索引") from exc
        ordered.update(b"]")
        if ordered.hexdigest() != self.proof["key_digest"]:
            raise WorkbenchError(409, "COLLECTION_KEY_SET_CONFLICT", "快照业务键摘要不一致")


class BatchWriter:
    """Write private blocks and publish only after verification of the complete manifest."""

    def __init__(self, session: Path, resume_key: str = ""):
        from .datasets import _dataset_root

        self.root = _dataset_root(session)
        self.root.mkdir(parents=True, exist_ok=True)
        self.resumable = bool(resume_key)
        self.binding = sha256(encode([str(self.root), resume_key])).hexdigest()
        self.stage = self.root / (".p-" + (self.binding[:32] if resume_key else uuid4().hex))
        self.count, self.size = 0, 2
        self.pending: list[bytes] = []
        self.pending_size = 2
        self.columns: dict[str, None] = {}
        self.blocks: list[str] = []
        self.digest = sha256(b"[")
        self.offset = 0
        self.next_progress = 10000
        self._text_keys: tuple[str, ...] | None = None
        self._safe_keys: tuple[str, ...] = ()
        self._limit = budget()

    def __enter__(self):
        from .session_storage import stage_size

        self.used = session_usage(self.root)
        check_disk(self.root)
        self.stage.mkdir(mode=0o700, exist_ok=self.resumable)
        if stage_size(self.stage) is None:
            raise WorkbenchError(403, "DATASET_PATH_NOT_ALLOWED", "数据暂存路径无效")
        return self

    def __exit__(self, kind, value, traceback):
        from .session_storage import stage_size

        retryable = isinstance(value, OSError) or getattr(value, "code", None) in {
            "COLLECTION_INTERRUPTED", "DATASET_DISK_LOW", "DATASET_BUSY", "DATASET_SESSION_LIMIT",
        }
        if not self.stage.exists() or stage_size(self.stage) is None:
            return
        if self.resumable and retryable and (self.stage / "progress").is_file():
            # Publication metadata is regenerated after resume and must not consume its budget.
            for name in ("metadata.json", "manifest.json", "seal"):
                (self.stage / name).unlink(missing_ok=True)
        else:
            shutil.rmtree(self.stage)

    def restore(self):
        checkpoint = self.stage / "progress"
        if not checkpoint.exists():
            return
        try:
            if checkpoint.resolve() != checkpoint or checkpoint.stat().st_size > MIB:
                raise ValueError
            data = checkpoint.read_bytes()
            if data[:64] != sha256(data[64:]).hexdigest().encode():
                raise ValueError
            state = json.loads(data[64:])
            if (state.get("binding") != self.binding or type(state.get("offset")) is not int or state["offset"] <= 0
                    or not isinstance(state.get("blocks"), list) or not state["blocks"]):
                raise ValueError
            self.offset = state["offset"]
            for seq, expected in enumerate(state["blocks"]):
                payload = read_block(self.stage / f"{seq}.json", expected)
                rows = json.loads(payload)
                if not isinstance(rows, list) or not 0 < len(rows) <= BLOCK_ROWS or any(not isinstance(r, dict) for r in rows):
                    raise ValueError
                self.count += len(rows)
                self.size += len(payload) - 2 + bool(seq)
                check_size(self.count, self.size)
                for row in rows:
                    self.columns.update(dict.fromkeys(row))
                self._record(payload)
            if self.count != state["count"] or len(self.columns) > MAX_COLUMNS:
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            raise WorkbenchError(409, "CHECKPOINT_INVALID", "断点已损坏并废弃，请从头重试") from exc

    def _record(self, raw: bytes):
        if self.blocks:
            self.digest.update(b",")
        self.digest.update(raw[1:-1])
        self.blocks.append(sha256(raw).hexdigest())

    def flush(self):
        if not self.pending:
            return
        check_cancel()
        raw = b"[" + b",".join(self.pending) + b"]"
        check_disk(self.root, len(raw))
        self.used += len(raw)
        check_session(self.used + 16384 + len(self.blocks) * 68)
        atomic(self.stage / f"{len(self.blocks)}.json", raw)
        self._record(raw)
        guard = _TURN.get()
        if guard and self.count >= self.next_progress:
            guard[1](self.count)
            self.next_progress = self.count + max(budget().rows // 10, 10000)
        self.pending.clear()
        self.pending_size = 2
        if self.resumable:
            state = encode({"binding": self.binding, "offset": self.offset, "count": self.count, "blocks": self.blocks})
            atomic(self.stage / "progress", sha256(state).hexdigest().encode() + state)

    def add(self, row: dict[str, Any], offset: int = 0):
        if not isinstance(row, dict):
            raise WorkbenchError(400, "INVALID_RECORDS", "数据行格式无效")
        # CSV records are flat text. Cache only this writer's last header, never values.
        if self.resumable and all(isinstance(value, str) for value in row.values()):
            keys = tuple(row)
            if keys != self._text_keys:
                from .datasets import sensitive_field

                self._safe_keys = tuple(k for k in keys if not sensitive_field(k))
                self._text_keys = keys
            if len(self._safe_keys) != len(row):
                row = {key: row[key] for key in self._safe_keys}
        else:
            from .datasets import _redact_credentials

            row = _redact_credentials(row)
        raw = encode(row)
        if len(raw) + 2 > BLOCK_BYTES or any(not k or len(k) > 512 for k in row):
            raise WorkbenchError(413, "DATASET_ROW_LIMIT", "单行或字段名过长，请减少采集字段")
        self.columns.update(dict.fromkeys(row))
        if len(self.columns) > MAX_COLUMNS:
            raise WorkbenchError(413, "DATASET_COLUMN_LIMIT", "字段超过 512 列，请拆分后再采集")
        if len(self.pending) >= BLOCK_ROWS or self.pending_size + len(raw) + 1 > BLOCK_BYTES:
            self.flush()
        self.size += len(raw) + bool(self.count)
        self.count += 1
        if self.count > self._limit.rows or self.size > self._limit.size:
            check_size(self.count, self.size)
        self.pending_size += len(raw) + bool(self.pending)
        self.pending.append(raw)
        self.offset = offset

    def finish(self, name: str, source_kind: str, *, source_app_id: str = "", source_url: str = "",
               pages_fetched: int = 1, provenance: dict | None = None):
        from .datasets import _read_metadata

        self.flush()
        manifest = encode(self.blocks)
        atomic(self.stage / "manifest.json", manifest)
        dataset_id = f"ds_{uuid4().hex}"
        self.digest.update(b"]")
        meta = {
            **(provenance or {}), "dataset_id": dataset_id, "source_kind": source_kind,
            "name": name.strip()[:100] or dataset_id, "created_at": utc_now_iso(),
            "source_app_id": source_app_id[:120], "source_url": source_url[:240],
            "pages_fetched": pages_fetched, "total_records": self.count,
            "columns": [key for key in self.columns if len(key) <= 120][:40],
            "storage_version": 2, "storage_bytes": self.size, "records_sha256": self.digest.hexdigest(),
            "manifest_sha256": sha256(manifest).hexdigest(),
        }
        payload = encode(meta)
        if len(payload) > 16 * 1024:
            raise WorkbenchError(413, "DATASET_METADATA_TOO_LARGE", "数据集定义超出保存上限")
        check_session(self.used + len(payload) + len(manifest) + 64)
        atomic(self.stage / "metadata.json", payload)
        atomic(self.stage / "seal", sha256(payload).hexdigest().encode())
        clean = _read_metadata(self.stage, expected_id=dataset_id)
        if source_kind == "api_capture" and meta.get("collection") and not clean.get("collection"):
            raise WorkbenchError(409, "COLLECTION_CONTRACT_INVALID", "来源快照证据无效")
        DatasetRows(self.stage, clean).verify()
        # Include files added during a long read, retaining a usable checkpoint on refusal.
        check_session(session_usage(self.root))
        from .storage_manager import check_growth

        check_growth(self.root.parent.parent)
        before_publish()
        (self.stage / "progress").unlink(missing_ok=True)
        self.stage.rename(self.root / dataset_id)
        return clean
