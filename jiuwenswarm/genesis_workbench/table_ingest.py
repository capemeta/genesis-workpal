"""Local file ingestion. Only immutable, byte-addressable sources may resume."""

from __future__ import annotations

import os
import codecs
import csv
from hashlib import sha256
from pathlib import Path
from threading import Event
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


def _csv(stream, encoding, delimiter, writer, cancel):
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
    for row in reader:
        if cancel.is_set():
            writer.flush()
            raise WorkbenchError(409, "COLLECTION_INTERRUPTED", "读取已中断，请重新选择同一文件")
        if not row:
            continue
        if len(row) != len(headers):
            raise WorkbenchError(400, "TABLE_COLUMN_CONFLICT", "列数与表头不符，请核对文件")
        writer.add(dict(zip(headers, row)), position)
    return resumed


def _xlsx(stream, sheet, writer, cancel):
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
                writer.add({k: _stringify_cell(values[i]) if i < len(values) else "" for i, k in enumerate(headers)})
        if headers is None:
            raise WorkbenchError(400, "EMPTY_TABLE_FILE", "表格缺少表头")
        return ws.title
    finally:
        wb.close()


@desktop_job
def import_table(session: Path, app_id: str, file_path: str, name: str, sheet: str | None, cancel: Event):
    roots = [get_library_root().resolve(), *get_default_downloads_dirs(), session.resolve()]
    path, _ = _resolve_allowed_local_file(file_path, allowed_roots=roots)
    if is_forbidden_download_suffix(path):
        raise WorkbenchError(403, "FORBIDDEN_FILE_TYPE", "不允许读取可执行或脚本文件")
    suffix = path.suffix.lower()
    text = suffix in {".csv", ".tsv"}
    check_size(0, path.stat().st_size)
    with path.open("rb") as stream:
        digest, encoding = _digest(stream, cancel, text)
        resume = encode(["csv-v2", app_id, suffix, digest, encoding]).decode() if text else ""
        with BatchWriter(session, resume) as writer:
            chosen, resumed = "", 0
            try:
                if text:
                    resumed = _csv(stream, encoding, "\t" if suffix == ".tsv" else ",", writer, cancel)
                elif suffix == ".xlsx":
                    chosen = _xlsx(stream, sheet, writer, cancel)
                else:
                    rows, info = extract_records_from_table_file(file_path, extra_allowed_roots=[session])
                    if info["file_digest"] != digest or info["truncated"]:
                        raise WorkbenchError(409, "TABLE_FILE_UNVERIFIED", "文件发生变化或超出 JSON 上限，请导出为 CSV")
                    for row in rows:
                        writer.add(row)
            except (ValueError, csv.Error, BadZipFile, KeyError) as exc:
                raise WorkbenchError(400, "INVALID_TABLE_FILE", "表格内容或编码无效，请核对后导出为 UTF-8 CSV") from exc
            if _digest(stream, cancel)[0] != digest or not os.path.samestat(path.stat(), os.fstat(stream.fileno())):
                raise WorkbenchError(409, "TABLE_FILE_CHANGED", "文件读取期间发生变化，请重新导出")
            coverage = {"status": "unknown", "reason": "FILE_SCOPE_ONLY", "channel": "exported_file",
                        "file_digest": digest, "sheet_name": chosen}
            meta = writer.finish(name or path.name, "exported_file", source_app_id=app_id, provenance={"coverage": coverage})
            file_meta = {"filename": path.name, "format": suffix[1:], "file_digest": digest, "sheet_name": chosen,
                         "row_count": writer.count, "truncated": False, "resumed_rows": resumed}
            # finish() already verified every block. Read only the bounded preview here.
            return meta, file_meta, preview(DatasetRows(writer.root / meta["dataset_id"], meta))
