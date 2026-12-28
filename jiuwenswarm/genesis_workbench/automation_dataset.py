"""Bounded Excel/CSV dataset ingestion & extracted-detail Excel export for M5 automation flows.

Enforces D3 relaxed enterprise limits:
- Default soft limit: 5,000 rows; hard limit: 20,000 rows per dataset file
- Max raw upload size: 10 MiB
- Strict namespace isolation under `<workspace>/workbench_skills/task_drafts/<ns[:32]>/automation_datasets/`
- Sensitive number masking in preview responses and Excel formula-injection protection on exports
"""

from __future__ import annotations

import base64
import csv
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
from typing import Any, Iterator
from uuid import uuid4
import zipfile

import openpyxl
from openpyxl.styles import Font, PatternFill

from .automation_flow import DEFAULT_MAX_ROWS, HARD_MAX_ROWS
from .automation_safety import _safe_excel_cell
from .batch_store import atomic
from .errors import WorkbenchError

MAX_DATASET_FILE_BYTES = 10 * 1024 * 1024
MAX_XLSX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_DATASET_COLUMNS = 80
MAX_HEADER_KEY_LEN = 64
_SAFE_NS_RE = re.compile(r"^[0-9a-f]{64}$")
_DATASET_ID_RE = re.compile(r"^ds_[0-9a-f]{24}$")
_SENSITIVE_NUM_RE = re.compile(r"\d{7,}")


def _col_index_to_letter(index: int) -> str:
    """Convert 1-based column index to Excel column letters (1->A, 27->AA)."""
    n = int(index)
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out or "A"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mask_preview_val(raw: Any) -> str:
    s = re.sub(r"\s+", " ", str(raw if raw is not None else "")).strip()[:80]
    return _SENSITIVE_NUM_RE.sub(lambda m: f"{m.group(0)[:3]}****{m.group(0)[-4:]}", s)


def _normalize_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    return str(val).strip()


def parse_tabular_bytes_detailed(
    *,
    filename: str,
    raw_bytes: bytes,
    max_rows: int = HARD_MAX_ROWS,
) -> dict[str, Any]:
    """Parse `.xlsx` or `.csv` bytes into lossless headers, column metadata, rows, and digests."""
    if not raw_bytes:
        raise WorkbenchError(400, "WORKBENCH_DATASET_EMPTY", "上传的数据文件为空")
    if len(raw_bytes) > MAX_DATASET_FILE_BYTES:
        raise WorkbenchError(413, "WORKBENCH_DATASET_TOO_LARGE", "数据文件超过 10 MB 上限")

    lower_name = (filename or "").strip().lower()
    cap = max(1, min(int(max_rows or DEFAULT_MAX_ROWS), HARD_MAX_ROWS))

    if lower_name.endswith(".xlsx"):
        headers, columns, rows, truncated = _parse_xlsx(raw_bytes, cap)
    elif lower_name.endswith(".csv"):
        headers, columns, rows, truncated = _parse_csv(raw_bytes, cap)
    else:
        raise WorkbenchError(400, "WORKBENCH_DATASET_UNSUPPORTED_FORMAT", "当前仅支持 .xlsx 或 .csv 数据文件")

    columns_digest = sha256(
        json.dumps(columns, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
    ).hexdigest()
    return {
        "headers": headers,
        "columns": columns,
        "columns_digest": columns_digest,
        "rows": rows,
        "truncated": truncated,
    }


def parse_tabular_bytes(
    *,
    filename: str,
    raw_bytes: bytes,
    max_rows: int = HARD_MAX_ROWS,
) -> tuple[list[str], list[dict[str, str]], bool]:
    """Parse `.xlsx` or `.csv` bytes into `(headers, rows, truncated)`."""
    parsed = parse_tabular_bytes_detailed(filename=filename, raw_bytes=raw_bytes, max_rows=max_rows)
    return parsed["headers"], parsed["rows"], parsed["truncated"]


def _trim_trailing_empty(row: list[Any]) -> list[Any]:
    end = len(row)
    while end > 0 and not _normalize_cell(row[end - 1]):
        end -= 1
    return row[:end]


def _build_unique_headers_and_columns(raw_headers: list[Any]) -> tuple[list[str], list[dict[str, Any]]]:
    trimmed = _trim_trailing_empty(list(raw_headers))
    if not trimmed:
        raise WorkbenchError(400, "WORKBENCH_DATASET_EMPTY", "数据表头为空")
    if len(trimmed) > MAX_DATASET_COLUMNS:
        raise WorkbenchError(
            400,
            "WORKBENCH_DATASET_TOO_WIDE",
            f"数据表有效列数（{len(trimmed)}）超过 {MAX_DATASET_COLUMNS} 列上限，请精简列后重新导入",
        )

    entries: list[dict[str, Any]] = []
    raw_counts: dict[str, int] = {}
    reserved_native: set[str] = set()
    for idx, cell in enumerate(trimmed, 1):
        raw_title = re.sub(r"\s+", " ", _normalize_cell(cell))
        empty_header = not raw_title
        truncated_header = len(raw_title) > MAX_HEADER_KEY_LEN
        norm_base = raw_title[:MAX_HEADER_KEY_LEN] if raw_title else f"列{idx}"
        if not empty_header:
            raw_counts[norm_base] = raw_counts.get(norm_base, 0) + 1
            reserved_native.add(norm_base)
        entries.append({
            "source_index": idx,
            "col_letter": _col_index_to_letter(idx),
            "raw_header": raw_title[:120],
            "normalized_header": norm_base,
            "empty_header": empty_header,
            "truncated_header": truncated_header,
        })

    headers: list[str] = []
    columns: list[dict[str, Any]] = []
    used: set[str] = set()
    for item in entries:
        base = item["normalized_header"]
        if not item["empty_header"] and base not in used:
            key = base
        else:
            if item["empty_header"] and base not in used and base not in reserved_native:
                key = base
            else:
                suffix = 2
                while True:
                    suffix_str = f"_{suffix}"
                    prefix_cap = MAX_HEADER_KEY_LEN - len(suffix_str)
                    candidate = f"{base[:prefix_cap]}{suffix_str}"
                    if candidate not in used and candidate not in reserved_native:
                        key = candidate
                        break
                    suffix += 1
        used.add(key)
        headers.append(key)
        columns.append({
            "source_index": item["source_index"],
            "col_letter": item["col_letter"],
            "raw_header": item["raw_header"],
            "normalized_header": base,
            "storage_key": key,
            "duplicate_header": bool(not item["empty_header"] and raw_counts.get(base, 0) > 1),
            "truncated_header": item["truncated_header"],
            "empty_header": item["empty_header"],
        })

    if len(used) != len(headers):
        raise WorkbenchError(400, "WORKBENCH_DATASET_INVALID", "无法为所有列生成唯一标识")
    return headers, columns


def _build_unique_headers(raw_headers: list[Any]) -> list[str]:
    headers, _ = _build_unique_headers_and_columns(raw_headers)
    return headers


def _check_xlsx_uncompressed_limit(raw_bytes: bytes) -> None:
    try:
        with zipfile.ZipFile(BytesIO(raw_bytes), "r") as zf:
            total_uncompressed = 0
            for info in zf.infolist():
                total_uncompressed += max(0, int(info.file_size))
                if total_uncompressed > MAX_XLSX_UNCOMPRESSED_BYTES:
                    raise WorkbenchError(
                        413,
                        "WORKBENCH_DATASET_TOO_LARGE",
                        "Excel 解压后内容超过 100 MB 安全上限，请拆分后重新导入",
                    )
    except WorkbenchError:
        raise
    except zipfile.BadZipFile as exc:
        raise WorkbenchError(400, "WORKBENCH_DATASET_PARSE_ERROR", "无法解析 Excel (.xlsx) 文件") from exc


def _row_to_lossless_dict(row: list[Any], headers: list[str], row_no: int) -> dict[str, str]:
    col_count = len(headers)
    if len(row) > col_count:
        for extra_idx in range(col_count, len(row)):
            if _normalize_cell(row[extra_idx]):
                raise WorkbenchError(
                    400,
                    "WORKBENCH_DATASET_TOO_WIDE",
                    f"第 {row_no} 行第 {extra_idx + 1} 列存在超出表头范围的非空数据，请补齐表头后重新导入",
                )
    return {
        headers[i]: _normalize_cell(row[i] if i < len(row) else "")
        for i in range(col_count)
    }


def _parse_xlsx(raw_bytes: bytes, cap: int) -> tuple[list[str], list[dict[str, Any]], list[dict[str, str]], bool]:
    _check_xlsx_uncompressed_limit(raw_bytes)
    try:
        wb = openpyxl.load_workbook(BytesIO(raw_bytes), read_only=True, data_only=True)
    except Exception as exc:
        raise WorkbenchError(400, "WORKBENCH_DATASET_PARSE_ERROR", "无法解析 Excel (.xlsx) 文件") from exc
    try:
        ws = wb.active
        row_iter = ws.iter_rows(values_only=True)
        header_row = None
        physical_row = 0
        for row in row_iter:
            physical_row += 1
            if row and any(_normalize_cell(v) for v in row):
                header_row = list(row)
                break
        if not header_row:
            raise WorkbenchError(400, "WORKBENCH_DATASET_EMPTY", "Excel 表头为空")
        headers, columns = _build_unique_headers_and_columns(header_row)
        rows: list[dict[str, str]] = []
        truncated = False
        for row in row_iter:
            physical_row += 1
            if not row or not any(_normalize_cell(v) for v in row):
                continue
            if len(rows) >= cap:
                truncated = True
                break
            rows.append(_row_to_lossless_dict(list(row), headers, physical_row))
        return headers, columns, rows, truncated
    finally:
        wb.close()


def _parse_csv(raw_bytes: bytes, cap: int) -> tuple[list[str], list[dict[str, Any]], list[dict[str, str]], bool]:
    text: str | None = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise WorkbenchError(400, "WORKBENCH_DATASET_PARSE_ERROR", "CSV 文件编码无法识别（支持 UTF-8 / GB18030）")

    reader = csv.reader(StringIO(text))
    header_row: list[str] | None = None
    physical_row = 0
    for row in reader:
        physical_row += 1
        if row and any(c.strip() for c in row):
            header_row = row
            break
    if not header_row:
        raise WorkbenchError(400, "WORKBENCH_DATASET_EMPTY", "CSV 表头为空")
    headers, columns = _build_unique_headers_and_columns(header_row)
    rows: list[dict[str, str]] = []
    truncated = False
    for row in reader:
        physical_row += 1
        if not row or not any(c.strip() for c in row):
            continue
        if len(rows) >= cap:
            truncated = True
            break
        rows.append(_row_to_lossless_dict(row, headers, physical_row))
    return headers, columns, rows, truncated


class AutomationDatasetStore:
    """Namespace-isolated tabular dataset storage for `dataset.for_each` batch entry flows."""

    def __init__(self, workspace: Path, namespace: str) -> None:
        if not _SAFE_NS_RE.fullmatch(namespace):
            raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "Invalid namespace")
        self.namespace = namespace
        self.root = (
            workspace.resolve()
            / "workbench_skills"
            / "task_drafts"
            / namespace[:32]
            / "automation_datasets"
        )
        if self.root.resolve() != self.root:
            raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "Invalid dataset path")

    def _meta_path(self, dataset_id: str) -> Path:
        if not _DATASET_ID_RE.fullmatch(dataset_id):
            raise WorkbenchError(400, "WORKBENCH_DATASET_INVALID", "Invalid dataset id")
        path = self.root / f"{dataset_id}.meta.json"
        if path.resolve() != path:
            raise WorkbenchError(400, "WORKBENCH_DATASET_INVALID", "Invalid dataset path")
        return path

    def _rows_path(self, dataset_id: str) -> Path:
        if not _DATASET_ID_RE.fullmatch(dataset_id):
            raise WorkbenchError(400, "WORKBENCH_DATASET_INVALID", "Invalid dataset id")
        path = self.root / f"{dataset_id}.jsonl"
        if path.resolve() != path:
            raise WorkbenchError(400, "WORKBENCH_DATASET_INVALID", "Invalid dataset path")
        return path

    def save_uploaded(
        self,
        *,
        filename: str,
        content_base64: str,
        max_rows: int = HARD_MAX_ROWS,
    ) -> dict[str, Any]:
        if len(content_base64) > (MAX_DATASET_FILE_BYTES * 4 // 3) + 16:
            raise WorkbenchError(413, "WORKBENCH_DATASET_TOO_LARGE", "数据文件超过 10 MB 上限")
        try:
            raw = base64.b64decode(content_base64, validate=True)
        except Exception as exc:
            raise WorkbenchError(400, "WORKBENCH_DATASET_INVALID", "上传文件内容 Base64 编码无效") from exc
        return self.save_bytes(filename=filename, raw_bytes=raw, max_rows=max_rows)

    def save_bytes(
        self,
        *,
        filename: str,
        raw_bytes: bytes,
        max_rows: int = HARD_MAX_ROWS,
    ) -> dict[str, Any]:
        parsed = parse_tabular_bytes_detailed(
            filename=filename,
            raw_bytes=raw_bytes,
            max_rows=max_rows,
        )
        headers = parsed["headers"]
        columns = parsed["columns"]
        columns_digest = parsed["columns_digest"]
        rows = parsed["rows"]
        truncated = parsed["truncated"]
        if not rows:
            raise WorkbenchError(400, "WORKBENCH_DATASET_EMPTY", "数据文件中没有可录入的数据行")

        self.root.mkdir(parents=True, exist_ok=True)
        dataset_id = "ds_" + uuid4().hex[:24]
        safe_name = Path(filename or "dataset.xlsx").name[:80]
        jsonl_bytes = "".join(
            json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n"
            for r in rows
        ).encode("utf-8")
        rows_sha256 = sha256(jsonl_bytes).hexdigest()
        meta = {
            "dataset_id": dataset_id,
            "namespace": self.namespace,
            "filename": safe_name,
            "headers": headers,
            "columns": columns,
            "columns_digest": columns_digest,
            "rows_sha256": rows_sha256,
            "row_count": len(rows),
            "truncated": truncated,
            "created_at": _utc_now(),
        }
        # Publish order: rows file first, then meta file as commit point.
        atomic(self._rows_path(dataset_id), jsonl_bytes)
        atomic(self._meta_path(dataset_id), json.dumps(meta, ensure_ascii=False, sort_keys=True).encode("utf-8"))

        preview_rows = [
            {k: _mask_preview_val(v) for k, v in row.items()}
            for row in rows[:5]
        ]
        return {
            **meta,
            "preview_rows": preview_rows,
        }

    def get_meta(self, dataset_id: str) -> dict[str, Any]:
        meta_path = self._meta_path(dataset_id)
        if not meta_path.is_file():
            raise WorkbenchError(404, "WORKBENCH_DATASET_NOT_FOUND", "未找到对应的批量数据源文件")
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkbenchError(404, "WORKBENCH_DATASET_NOT_FOUND", "数据源元数据已损坏") from exc
        if meta.get("namespace") != self.namespace:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权访问其他账号或应用的数据源文件")
        headers = meta.get("headers")
        if (
            not isinstance(headers, list)
            or not headers
            or not all(isinstance(h, str) and h for h in headers)
            or len(set(headers)) != len(headers)
        ):
            raise WorkbenchError(
                409,
                "WORKBENCH_DATASET_INVALID",
                "数据源表头存在重复列或结构损坏，请重新导入原文件",
            )
        return meta

    def iter_rows(self, dataset_id: str) -> Iterator[tuple[int, dict[str, str]]]:
        """Stream `(1-based row_index, row_dict)` from disk without loading huge files twice."""
        meta = self.get_meta(dataset_id)
        rows_path = self._rows_path(dataset_id)
        if not rows_path.is_file():
            raise WorkbenchError(404, "WORKBENCH_DATASET_NOT_FOUND", "未找到对应的数据源内容")
        expected_sha = meta.get("rows_sha256")
        if isinstance(expected_sha, str) and expected_sha:
            raw_bytes = rows_path.read_bytes()
            if sha256(raw_bytes).hexdigest() != expected_sha:
                raise WorkbenchError(
                    409,
                    "WORKBENCH_DATASET_INVALID",
                    "数据源内容摘要校验失败，请重新导入原文件",
                )
            idx = 0
            for raw_line in raw_bytes.decode("utf-8").split("\n"):
                cleaned = raw_line.strip()
                if not cleaned:
                    continue
                idx += 1
                yield idx, json.loads(cleaned)
            return
        with rows_path.open("r", encoding="utf-8") as fh:
            idx = 0
            for line in fh:
                cleaned = line.strip()
                if not cleaned:
                    continue
                idx += 1
                yield idx, json.loads(cleaned)


def export_extracted_xlsx(
    *,
    run_id: str,
    records: list[dict[str, Any]],
) -> bytes:
    """Export `data.extract_fields` collected records (v2 alias-keyed and/or v1 legacy) to formula-safe Excel (G1-11/14/18)."""
    from .extraction_contract import disambiguate_export_headers

    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid")
    header_font = Font(bold=True, color="1E293B")

    v2_records = [r for r in records if r.get("schema_version") == 2]
    v1_records = [r for r in records if r.get("schema_version", 1) != 2]

    def _style_sheet(ws: Any, headers: list[str]) -> None:
        ws.append(headers)
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
        for col_idx in range(1, len(headers) + 1):
            letter = openpyxl.utils.get_column_letter(col_idx)
            ws.column_dimensions[letter].width = 22 if col_idx > 4 else 18

    def _format_cell_value(val: Any) -> Any:
        if val is None:
            return ""
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, (int, float)):
            return val
        return _safe_excel_cell(str(val))

    gap_notes: list[list[Any]] = []

    if v2_records:
        ws = wb.active
        ws.title = "详情抽取结果"
        col_specs: list[dict[str, Any]] = []
        seen_col_ids: set[tuple[str, str]] = set()
        for rec in v2_records:
            step_id = str(rec.get("step_id") or "")
            for col in rec.get("columns") or []:
                if not isinstance(col, dict):
                    continue
                alias = str(col.get("alias") or "")
                cid = (step_id, alias)
                if alias and cid not in seen_col_ids:
                    seen_col_ids.add(cid)
                    col_specs.append({
                        "step_id": step_id,
                        "alias": alias,
                        "label": col.get("label") or alias,
                        "source_label": col.get("source_label") or "",
                    })
        disambiguated = disambiguate_export_headers(col_specs)
        col_order = [cid for cid, _ in disambiguated]
        col_headers = [hdr for _, hdr in disambiguated]
        header_by_cid = dict(disambiguated)
        headers = ["序号", "步骤 ID", "来源行摘要", "时间(UTC)", *col_headers]
        _style_sheet(ws, headers)

        for idx, rec in enumerate(v2_records, 1):
            step_id = str(rec.get("step_id") or "")
            vals = rec.get("values_by_alias") or {}
            miss_reasons = rec.get("missing_reasons") or {}
            row_cells: list[Any] = [
                idx,
                _safe_excel_cell(step_id),
                _safe_excel_cell(str(rec.get("display_label") or "")),
                _safe_excel_cell(str(rec.get("ts") or "")),
            ]
            for cid in col_order:
                c_step, c_alias = cid
                if c_step == step_id and c_alias in vals:
                    row_cells.append(_format_cell_value(vals[c_alias]))
                else:
                    row_cells.append("")
            ws.append(row_cells)
            for m_alias in rec.get("missing") or []:
                gap_notes.append([
                    idx,
                    _safe_excel_cell(step_id),
                    _safe_excel_cell(header_by_cid.get((step_id, m_alias), m_alias)),
                    _safe_excel_cell(str(miss_reasons.get(m_alias, "missing"))),
                ])

        if v1_records:
            ws_legacy = wb.create_sheet("历史格式记录")
            legacy_specs: list[dict[str, Any]] = []
            seen_legacy: set[str] = set()
            for rec in v1_records:
                for k in (rec.get("fields") or {}).keys():
                    if k not in seen_legacy:
                        seen_legacy.add(k)
                        legacy_specs.append({"step_id": "v1", "alias": k, "label": k, "source_label": ""})
            legacy_dis = disambiguate_export_headers(legacy_specs)
            legacy_keys = [alias for (_, alias), _ in legacy_dis]
            legacy_headers = ["序号", "步骤 ID", "来源行摘要", "时间(UTC)", *[h for _, h in legacy_dis]]
            _style_sheet(ws_legacy, legacy_headers)
            for idx, rec in enumerate(v1_records, 1):
                fields = rec.get("fields") or {}
                ws_legacy.append([
                    idx,
                    _safe_excel_cell(str(rec.get("step_id") or "")),
                    _safe_excel_cell(str(rec.get("display_label") or "")),
                    _safe_excel_cell(str(rec.get("ts") or "")),
                    *[_format_cell_value(fields[k]) if k in fields else "" for k in legacy_keys],
                ])
    else:
        ws = wb.active
        ws.title = "详情抽取结果"
        legacy_specs = []
        seen_legacy = set()
        for rec in v1_records:
            for k in (rec.get("fields") or {}).keys():
                if k not in seen_legacy:
                    seen_legacy.add(k)
                    legacy_specs.append({"step_id": "v1", "alias": k, "label": k, "source_label": ""})
        legacy_dis = disambiguate_export_headers(legacy_specs)
        legacy_keys = [alias for (_, alias), _ in legacy_dis]
        headers = ["序号", "步骤 ID", "来源行摘要", "时间(UTC)", *[h for _, h in legacy_dis]]
        _style_sheet(ws, headers)
        for idx, rec in enumerate(v1_records, 1):
            fields = rec.get("fields") or {}
            ws.append([
                idx,
                _safe_excel_cell(str(rec.get("step_id") or "")),
                _safe_excel_cell(str(rec.get("display_label") or "")),
                _safe_excel_cell(str(rec.get("ts") or "")),
                *[_format_cell_value(fields[k]) if k in fields else "" for k in legacy_keys],
            ])

    if gap_notes:
        ws_gaps = wb.create_sheet("缺失与异常说明")
        _style_sheet(ws_gaps, ["记录序号", "步骤 ID", "字段", "缺失原因"])
        for note_row in gap_notes:
            ws_gaps.append(note_row)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
