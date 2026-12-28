"""Local file ingestion. Only immutable, byte-addressable sources may resume."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
import os
import codecs
import csv
from hashlib import sha256
from pathlib import Path
from threading import Event
from typing import Any
from zipfile import BadZipFile, ZipFile

from .batch_store import BatchWriter, DatasetRows, MAX_COLUMNS, MIB, budget, check_size, desktop_job, encode, preview
from .errors import WorkbenchError
from .file_parser import (
    _normalize_table_headers, _resolve_allowed_local_file, _stringify_cell, _xlsx_values, extract_records_from_table_file,
    get_default_downloads_dirs, get_library_root, is_forbidden_download_suffix,
)


def _digest(stream, cancel: Event, detect_encoding=False):
    stream.seek(0)
    decoder = codecs.getincrementaldecoder("utf-8-sig")() if detect_encoding else None
    digest = sha256()
    size = 0
    while True:
        if cancel.is_set():
            raise WorkbenchError(409, "COLLECTION_INTERRUPTED", "读取已中断，请重新选择同一文件")
        block = stream.read(MIB)
        size += len(block)
        check_size(0, size)
        digest.update(block)
        if decoder:
            try:
                decoder.decode(block, final=not block)
            except UnicodeDecodeError:
                decoder = None
        if not block:
            break
    stream.seek(0)
    return digest.hexdigest(), ("utf-8" if decoder else "gb18030")


def _headers(values):
    if len(values) > MAX_COLUMNS or any(len(str(k).strip()) > 120 for k in values):
        raise WorkbenchError(413, "DATASET_COLUMN_LIMIT", "表头过宽，请减少列数或缩短字段名")
    return _normalize_table_headers(values)


_SUMMARY_LABELS = frozenset({"合计", "总计", "小计", "汇总", "total", "subtotal", "grand total"})


def _is_summary_row(row_values: list[str]) -> bool:
    if not row_values:
        return False
    first = str(row_values[0] or "").strip().lower().rstrip(":：")
    return first in _SUMMARY_LABELS


def _csv(stream, encoding, delimiter, writer, cancel, *, exclude_summary_rows: bool = False):
    def lines():
        nonlocal position
        while True:
            line = stream.readline(MIB + 1)
            if not line:
                return
            if len(line) > MIB:
                raise WorkbenchError(413, "DATASET_ROW_LIMIT", "数据行过长，请减少字段")
            position += len(line)
            yield line.decode(encoding)

    if stream.read(3) != codecs.BOM_UTF8:
        stream.seek(0)
    position = stream.tell()
    reader = csv.reader(lines(), delimiter=delimiter, strict=True)
    first = next((row for row in reader if any(k.strip() for k in row)), None)
    if not first:
        raise WorkbenchError(400, "EMPTY_TABLE_FILE", "表格缺少表头")
    headers = _headers(first)
    writer.restore()
    if writer.offset:
        if not stream.tell() < writer.offset <= stream.seek(0, 2):
            raise WorkbenchError(409, "CHECKPOINT_INVALID", "断点与文件不一致，请重新导出")
        position = stream.seek(writer.offset)
    resumed = writer.count
    summary_excluded = 0
    for row in reader:
        if cancel.is_set():
            writer.flush()
            raise WorkbenchError(409, "COLLECTION_INTERRUPTED", "读取已中断，请重新选择同一文件")
        if not row:
            continue
        if len(row) != len(headers):
            raise WorkbenchError(400, "TABLE_COLUMN_CONFLICT", "列数与表头不符，请核对文件")
        if exclude_summary_rows and _is_summary_row(row):
            summary_excluded += 1
            continue
        writer.add(dict(zip(headers, row)), position)
    return resumed, summary_excluded


def _xlsx(stream, sheet, writer, cancel, *, exclude_summary_rows: bool = False):
    from openpyxl import load_workbook

    with ZipFile(stream) as archive:
        entries = archive.infolist()
        if (len(entries) > 4096 or sum(item.file_size for item in entries) > budget().size * 3
                or sum(item.file_size for item in entries if not item.filename.startswith("xl/worksheets/")) > 16 * MIB):
            raise WorkbenchError(413, "WORKBOOK_LIMIT", "工作簿解压后过大，请改用 UTF-8 CSV")
    wb = load_workbook(stream, read_only=True, data_only=False)
    try:
        if sheet and sheet not in wb.sheetnames:
            raise WorkbenchError(400, "SHEET_NOT_FOUND", "未找到指定工作表")
        ws = wb[sheet] if sheet else wb.active
        ws.reset_dimensions()
        headers = None
        summary_excluded = 0
        for index, values in enumerate(_xlsx_values(ws)):
            if cancel.is_set():
                raise WorkbenchError(409, "COLLECTION_INTERRUPTED", "读取已中断，请重新导入")
            check_size(max(0, index), 0)
            while values and values[-1] is None:
                values.pop()
            if not any(v is not None for v in values):
                continue
            if headers is None:
                headers = _headers(values)
            elif len(values) > len(headers):
                raise WorkbenchError(400, "TABLE_COLUMN_CONFLICT", "数据列超过表头，请核对文件")
            else:
                str_vals = [_stringify_cell(values[i]) if i < len(values) else "" for i in range(len(headers))]
                if exclude_summary_rows and _is_summary_row(str_vals):
                    summary_excluded += 1
                    continue
                writer.add({k: str_vals[i] for i, k in enumerate(headers)})
        if headers is None:
            raise WorkbenchError(400, "EMPTY_TABLE_FILE", "表格缺少表头")
        return ws.title, summary_excluded
    finally:
        wb.close()


@desktop_job
def import_table(
    session: Path,
    app_id: str,
    file_path: str,
    name: str,
    sheet: str | None,
    cancel: Event,
    *,
    exclude_summary_rows: bool = False,
    expected_total_rows: int | None = None,
):
    roots = [get_library_root().resolve(), *get_default_downloads_dirs(), session.resolve()]
    path, _ = _resolve_allowed_local_file(file_path, allowed_roots=roots)
    if is_forbidden_download_suffix(path):
        raise WorkbenchError(403, "FORBIDDEN_FILE_TYPE", "不允许读取可执行或脚本文件")
    suffix = path.suffix.lower()
    text = suffix in {".csv", ".tsv"}
    check_size(0, path.stat().st_size)
    with path.open("rb") as stream:
        digest, encoding = _digest(stream, cancel, text)
        resume = encode(["csv-v2", app_id, suffix, digest, encoding, bool(exclude_summary_rows)]).decode() if text else ""
        with BatchWriter(session, resume) as writer:
            chosen, resumed, summary_excluded = "", 0, 0
            try:
                if text:
                    resumed, summary_excluded = _csv(
                        stream,
                        encoding,
                        "\t" if suffix == ".tsv" else ",",
                        writer,
                        cancel,
                        exclude_summary_rows=exclude_summary_rows,
                    )
                elif suffix == ".xlsx":
                    chosen, summary_excluded = _xlsx(
                        stream,
                        sheet,
                        writer,
                        cancel,
                        exclude_summary_rows=exclude_summary_rows,
                    )
                else:
                    rows, info = extract_records_from_table_file(file_path, extra_allowed_roots=[session])
                    if info["file_digest"] != digest or info["truncated"]:
                        raise WorkbenchError(409, "TABLE_FILE_UNVERIFIED", "文件发生变化或超出 JSON 上限，请导出为 CSV")
                    for row in rows:
                        if exclude_summary_rows and _is_summary_row([str(v) for v in row.values()]):
                            summary_excluded += 1
                            continue
                        writer.add(row)
            except (ValueError, csv.Error, BadZipFile, KeyError) as exc:
                raise WorkbenchError(400, "INVALID_TABLE_FILE", "表格内容或编码无效，请核对后导出为 UTF-8 CSV") from exc
            if _digest(stream, cancel)[0] != digest or not os.path.samestat(path.stat(), os.fstat(stream.fileno())):
                raise WorkbenchError(409, "TABLE_FILE_CHANGED", "文件读取期间发生变化，请重新导出")
            truncated = expected_total_rows is not None and writer.count < expected_total_rows
            coverage: dict[str, object] = {
                "status": "partial" if truncated else "unknown",
                "reason": "EXPORT_TRUNCATED" if truncated else "FILE_SCOPE_ONLY",
                "channel": "exported_file",
                "file_digest": digest,
                "sheet_name": chosen,
                "captured_rows": writer.count,
            }
            if expected_total_rows is not None:
                coverage["expected_rows"] = expected_total_rows
            meta = writer.finish(name or path.name, "exported_file", source_app_id=app_id, provenance={"coverage": coverage})
            file_meta = {
                "filename": path.name,
                "format": suffix[1:],
                "file_digest": digest,
                "sheet_name": chosen,
                "row_count": writer.count,
                "truncated": truncated,
                "resumed_rows": resumed,
                "summary_rows_excluded": summary_excluded,
            }
            # finish() already verified every block. Read only the bounded preview here.
            return meta, file_meta, preview(DatasetRows(writer.root / meta["dataset_id"], meta))


_ALLOWED_EXPORT_REJECTION_CODES = frozenset({
    "EXPORT_ORIGIN_MISMATCH",
    "FORBIDDEN_FILE_TYPE",
    "EXPORT_PATH_OUTSIDE_ROOT",
    "EXPORT_NOT_AUTHORIZED",
    "EXPORT_REJECTED",
})
_WAITABLE_EXPORT_STATES = frozenset({"pending", "in_progress", "awaiting_event"})


def publish_unique_download(temporary_path: Path, destination_dir: Path, filename: str) -> Path:
    """Publish a verified staging file without ever overwriting an existing same-name file (G2-21).

    Uses os.link when supported on the filesystem and falls back to O_CREAT|O_EXCL exclusive
    copy + fsync + unlink across Windows, macOS, Linux, and shared volumes where hardlinks fail.
    """
    src = Path(temporary_path)
    if not src.is_file():
        raise WorkbenchError(409, "EXPORT_FILE_MISSING", "导出临时文件不存在或已在等待期间消失")
    clean_name = Path(str(filename or src.name)).name
    if not clean_name or clean_name in {".", ".."}:
        clean_name = src.name
    dest_root = Path(destination_dir).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    requested = dest_root / clean_name

    for collision_index in range(1000):
        candidate = (
            requested
            if collision_index == 0
            else requested.with_name(f"{requested.stem} ({collision_index}){requested.suffix}")
        )
        try:
            os.link(src, candidate)
            src.unlink(missing_ok=True)
            return candidate
        except FileExistsError:
            continue
        except FileNotFoundError as exc:
            raise WorkbenchError(409, "EXPORT_FILE_MISSING", "导出临时文件在发布前消失") from exc
        except OSError:
            # Cross-device / SMB / NFS / restricted hardlink fallback using atomic exclusive create
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_BINARY"):
                flags |= os.O_BINARY
            try:
                fd = os.open(str(candidate), flags, 0o600)
            except FileExistsError:
                continue
            try:
                with src.open("rb") as reader, os.fdopen(fd, "wb") as writer:
                    while True:
                        chunk = reader.read(65536)
                        if not chunk:
                            break
                        writer.write(chunk)
                    writer.flush()
                    os.fsync(writer.fileno())
            except BaseException:
                candidate.unlink(missing_ok=True)
                raise
            src.unlink(missing_ok=True)
            return candidate
    raise WorkbenchError(409, "EXPORT_PUBLISH_CONFLICT", "导出目标目录同名文件过多，请清理后重试")


@dataclass(frozen=True)
class DownloadBinding:
    """Host-issued one-shot binding tying an authorized export action to page, query, and scope."""

    binding_id: str
    app_id: str
    tab_id: str
    origin: str
    query_digest: str
    started_at_ms: int
    export_authorized: bool = False
    required_full: bool = True
    allowed_roots: tuple[Path, ...] = ()
    query_generation: int | None = None
    require_verified_query_scope: bool = False
    publish_dir: Path | None = None
    run_id: str = ""
    step_id: str = ""

    def with_binding_id(self, binding_id: str) -> "DownloadBinding":
        return replace(self, binding_id=binding_id)


class DownloadReceiptRegistry:
    """Tracks consumed controlled-export bindings (with optional durable disk store across restarts, G2-21)."""

    def __init__(self, *, storage_path: Path | None = None) -> None:
        self.storage_path = storage_path
        self._consumed_bindings: dict[str, dict[str, Any]] = {}
        self._consumed_downloads: set[str] = set()
        if self.storage_path is not None:
            self._load_from_disk()

    def _load_from_disk(self) -> None:
        assert self.storage_path is not None
        if not self.storage_path.is_file():
            return
        try:
            raw = json.loads(self.storage_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkbenchError(409, "EXPORT_RECEIPT_CORRUPTED", "导出消费记录已损坏，请先核对原运行") from exc
        if not isinstance(raw, dict) or raw.get("version") != 1:
            raise WorkbenchError(409, "EXPORT_RECEIPT_CORRUPTED", "导出消费记录格式不受支持，请先核对原运行")
        bindings = raw.get("bindings")
        downloads = raw.get("downloads")
        if not isinstance(bindings, dict) or not isinstance(downloads, list):
            raise WorkbenchError(409, "EXPORT_RECEIPT_CORRUPTED", "导出消费记录字段无效，请先核对原运行")
        self._consumed_bindings = {str(k): dict(v) for k, v in bindings.items() if isinstance(v, dict)}
        self._consumed_downloads = {str(d) for d in downloads if isinstance(d, str) and d}

    def _persist_to_disk(self) -> None:
        if self.storage_path is None:
            return
        from jiuwenswarm.genesis_workbench.batch_store import atomic as atomic_write

        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "bindings": self._consumed_bindings,
            "downloads": sorted(self._consumed_downloads),
        }
        atomic_write(self.storage_path, json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"))

    @property
    def consumed_count(self) -> int:
        return len(self._consumed_bindings)

    def lookup(self, binding_id: str) -> dict[str, Any] | None:
        rec = self._consumed_bindings.get(binding_id)
        return dict(rec) if isinstance(rec, dict) else None

    def mark_consumed(
        self,
        binding_id: str,
        download_id: str,
        *,
        file_digest: str = "",
        run_id: str = "",
        step_id: str = "",
        published_path: str = "",
    ) -> None:
        self._consumed_bindings[binding_id] = {
            "binding_id": binding_id,
            "download_id": download_id,
            "file_digest": file_digest,
            "run_id": run_id,
            "step_id": step_id,
            "published_path": published_path,
        }
        if download_id:
            self._consumed_downloads.add(download_id)
        self._persist_to_disk()

    def is_consumed(self, binding_id: str, download_id: str = "") -> bool:
        return binding_id in self._consumed_bindings or (bool(download_id) and download_id in self._consumed_downloads)


def bind_and_verify_export(
    session: Path,
    binding: DownloadBinding,
    event: dict[str, Any],
    *,
    registry: DownloadReceiptRegistry,
    cancel: Event,
    dataset_name: str = "",
    sheet: str | None = None,
    exclude_summary_rows: bool = True,
) -> dict[str, Any]:
    """Verify an authorized download event against its pre-dispatch host binding before ingesting (D04, X12, G2-20..21)."""
    if not binding.export_authorized:
        raise WorkbenchError(403, "EXPORT_NOT_AUTHORIZED", "当前导出入口未获显式授权，已阻止自动导出与入库")
    if cancel.is_set():
        raise WorkbenchError(409, "EXPORT_CANCELLED", "导出已取消")

    ev_binding = str(event.get("binding_id") or "").strip()
    download_id = str(event.get("download_id") or "").strip()
    if ev_binding != binding.binding_id:
        raise WorkbenchError(409, "EXPORT_ORIGIN_MISMATCH", "下载事件与当前导出绑定不匹配")
    if registry.is_consumed(binding.binding_id, download_id):
        raise WorkbenchError(409, "EXPORT_DUPLICATE_ARRIVAL", "同一导出绑定已消费，拒绝重复到达的文件")

    state = str(event.get("state") or "").strip().lower()
    if state == "cancelled":
        raise WorkbenchError(409, "EXPORT_CANCELLED", "导出下载已取消")
    if state == "interrupted":
        raise WorkbenchError(502, "EXPORT_INTERRUPTED", "导出下载传输中断，请核对目标系统后再决定是否重试")
    if state == "failed":
        raise WorkbenchError(502, "EXPORT_FAILED", "导出下载失败，请检查目标系统状态")
    if state == "rejected":
        raw_err = str(event.get("error") or "").strip()
        err_code = raw_err if raw_err in _ALLOWED_EXPORT_REJECTION_CODES else "EXPORT_REJECTED"
        raise WorkbenchError(403 if err_code == "FORBIDDEN_FILE_TYPE" else 409, err_code, "受控导出已被宿主安全策略拒绝")
    if state in _WAITABLE_EXPORT_STATES:
        raise WorkbenchError(409, "EXPORT_PENDING", "导出文件尚未完成落地，请稍后核对")
    if state != "completed":
        raise WorkbenchError(409, "EXPORT_STATE_UNVERIFIED", "导出返回未知状态，无法确认文件已完成")

    ev_tab = str(event.get("tab_id") or "").strip()
    ev_origin = str(event.get("origin") or "").strip().rstrip("/").lower()
    exp_origin = binding.origin.strip().rstrip("/").lower()
    if ev_tab != binding.tab_id or ev_origin != exp_origin:
        raise WorkbenchError(409, "EXPORT_ORIGIN_MISMATCH", "下载来源页签或站点与发起导出时不一致")

    ev_query_digest = event.get("query_digest")
    clean_binding_q = str(binding.query_digest or "").strip()
    if binding.require_verified_query_scope:
        if not clean_binding_q or clean_binding_q.startswith("q_"):
            raise WorkbenchError(409, "EXPORT_QUERY_UNVERIFIED", "缺少有效的查询口径摘要，无法证明导出属于当前筛选条件")
        if not isinstance(ev_query_digest, str) or not ev_query_digest.strip():
            raise WorkbenchError(409, "EXPORT_QUERY_UNVERIFIED", "下载回执缺少查询口径摘要，无法核实导出范围")
    if ev_query_digest is not None and clean_binding_q and str(ev_query_digest).strip() != clean_binding_q:
        raise WorkbenchError(409, "EXPORT_QUERY_MISMATCH", "下载对应的查询条件摘要与发起导出时不一致")
    if binding.query_generation is not None:
        ev_qgen = event.get("query_generation")
        if type(ev_qgen) is not int or int(ev_qgen) != int(binding.query_generation):
            raise WorkbenchError(409, "EXPORT_QUERY_MISMATCH", "下载对应的查询代次与发起导出时不一致")

    export_scope = str(event.get("export_scope") or "").strip().lower()
    if binding.required_full and export_scope == "current_page":
        raise WorkbenchError(409, "EXPORT_CURRENT_PAGE_ONLY", "本次导出仅包含当前页，无法满足全量要求")

    raw_path = str(event.get("file_path") or "").strip()
    if not raw_path:
        raise WorkbenchError(400, "EXPORT_FILE_MISSING", "未收到受控导出文件路径")
    allowed = list(binding.allowed_roots) if binding.allowed_roots else [
        get_library_root().resolve(),
        *get_default_downloads_dirs(),
        session.resolve(),
    ]
    if binding.publish_dir is not None:
        pub_resolved = binding.publish_dir.resolve()
        if pub_resolved not in allowed:
            allowed.append(pub_resolved)
    resolved_path, _ = _resolve_allowed_local_file(raw_path, allowed_roots=allowed)
    if is_forbidden_download_suffix(resolved_path):
        raise WorkbenchError(403, "FORBIDDEN_FILE_TYPE", "不允许读取可执行或脚本文件")

    try:
        st = resolved_path.stat()
    except OSError as exc:
        raise WorkbenchError(409, "EXPORT_FILE_MISSING", "导出文件在校验前已消失") from exc

    mtime_ms = int(st.st_mtime * 1000)
    if mtime_ms < binding.started_at_ms:
        raise WorkbenchError(409, "EXPORT_STALE_FILE", "检测到早于本次导出触发时间的同名旧文件，已拒绝导入")

    total_bytes = event.get("total_bytes")
    received_bytes = event.get("received_bytes")
    if type(total_bytes) is int and total_bytes > 0 and st.st_size != total_bytes:
        raise WorkbenchError(409, "EXPORT_FILE_INCOMPLETE", "导出文件字节数与浏览器声明不一致，疑似未完成落地")
    if type(received_bytes) is int and received_bytes > 0 and st.st_size != received_bytes:
        raise WorkbenchError(409, "EXPORT_FILE_INCOMPLETE", "导出文件字节数与已接收大小不一致，请核对文件完整性")

    raw_expected = event.get("expected_total_rows")
    expected_total = raw_expected if type(raw_expected) is int and raw_expected >= 0 else None
    desired_name = str(event.get("filename") or resolved_path.name).strip() or resolved_path.name
    # G2-21 (§5.7): Validate digest, parse & ingest from staging BEFORE non-overwriting publish so
    # corrupted files never pollute the published export directory!
    meta, file_meta, sample = import_table(
        session,
        binding.app_id,
        str(resolved_path),
        dataset_name or desired_name,
        sheet,
        cancel,
        exclude_summary_rows=exclude_summary_rows,
        expected_total_rows=expected_total,
    )
    final_path = resolved_path
    if binding.publish_dir is not None:
        final_path = publish_unique_download(resolved_path, binding.publish_dir, desired_name)
    registry.mark_consumed(
        binding.binding_id,
        download_id,
        file_digest=str(file_meta.get("file_digest") or ""),
        run_id=binding.run_id,
        step_id=binding.step_id,
        published_path=str(final_path),
    )
    coverage_obj = meta.get("coverage") or {}
    receipt = {
        "binding_id": binding.binding_id,
        "download_id": download_id,
        "tab_id": binding.tab_id,
        "origin": binding.origin,
        "query_digest": clean_binding_q,
        **({"query_generation": binding.query_generation} if binding.query_generation is not None else {}),
        "export_scope": export_scope or "unknown",
        "coverage_status": str(coverage_obj.get("status") or "unknown"),
        "coverage_reason": str(coverage_obj.get("reason") or "FILE_SCOPE_ONLY"),
        "file_digest": file_meta["file_digest"],
        "published_path": str(final_path),
        "row_count": file_meta["row_count"],
        "truncated": file_meta["truncated"],
    }
    return {"meta": meta, "file_meta": file_meta, "sample": sample, "receipt": receipt}


def verify_upload_attachment_receipt(
    *,
    file_path: str,
    allowed_roots: tuple[Path, ...],
    expected_order_no: str,
    server_receipt: dict[str, Any],
) -> dict[str, Any]:
    """Verify a controlled attachment upload only after bound file + server attachment_id + parsed status (X12)."""
    resolved, _ = _resolve_allowed_local_file(file_path, allowed_roots=list(allowed_roots))
    if is_forbidden_download_suffix(resolved):
        raise WorkbenchError(403, "FORBIDDEN_FILE_TYPE", "不允许上传可执行或脚本文件")
    size = resolved.stat().st_size
    if size <= 0:
        raise WorkbenchError(400, "EMPTY_ATTACHMENT_FILE", "附件文件为空，禁止提交")
    check_size(0, size)

    parse_status = str(server_receipt.get("parse_status") or "").strip().lower()
    if parse_status in {"failed", "error", "rejected"}:
        raise WorkbenchError(422, "ATTACHMENT_PARSE_FAILED", "附件虽已传输，但服务端解析失败，未完成上传")
    attachment_id = str(server_receipt.get("attachment_id") or "").strip()
    if not attachment_id:
        raise WorkbenchError(409, "ATTACHMENT_RECEIPT_MISSING", "缺少服务端附件回执编号，禁止判定上传完成")
    receipt_order = str(server_receipt.get("order_no") or "").strip()
    if expected_order_no and receipt_order != expected_order_no:
        raise WorkbenchError(409, "ATTACHMENT_ORDER_MISMATCH", "附件回执绑定的目标单号与当前业务对象不符")
    if parse_status != "parsed":
        raise WorkbenchError(409, "ATTACHMENT_PARSE_PENDING", "服务端尚未确认附件解析完成，请稍后核对")

    digest = sha256(resolved.read_bytes()).hexdigest()
    return {
        "verified": True,
        "attachment_id": attachment_id,
        "order_no": receipt_order,
        "file_digest": digest,
        "size_bytes": size,
    }
