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
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
from typing import Any, Iterator
from uuid import uuid4

import openpyxl
from openpyxl.styles import Font, PatternFill

from .automation_flow import DEFAULT_MAX_ROWS, HARD_MAX_ROWS
from .automation_safety import _safe_excel_cell
from .batch_store import atomic
from .errors import WorkbenchError

MAX_DATASET_FILE_BYTES = 10 * 1024 * 1024
MAX_DATASET_COLUMNS = 80
_SAFE_NS_RE = re.compile(r"^[0-9a-f]{64}$")
_DATASET_ID_RE = re.compile(r"^ds_[0-9a-f]{24}$")
_SENSITIVE_NUM_RE = re.compile(r"\d{7,}")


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


def parse_tabular_bytes(
    *,
    filename: str,
    raw_bytes: bytes,
    max_rows: int = HARD_MAX_ROWS,
) -> tuple[list[str], list[dict[str, str]], bool]:
    """Parse `.xlsx` or `.csv` bytes into `(headers, rows, truncated)`."""
    if not raw_bytes:
        raise WorkbenchError(400, "WORKBENCH_DATASET_EMPTY", "上传的数据文件为空")
    if len(raw_bytes) > MAX_DATASET_FILE_BYTES:
        raise WorkbenchError(413, "WORKBENCH_DATASET_TOO_LARGE", "数据文件超过 10 MB 上限")

    lower_name = (filename or "").strip().lower()
    cap = max(1, min(int(max_rows or DEFAULT_MAX_ROWS), HARD_MAX_ROWS))

    if lower_name.endswith(".xlsx"):
        return _parse_xlsx(raw_bytes, cap)
    if lower_name.endswith(".csv"):
        return _parse_csv(raw_bytes, cap)
    raise WorkbenchError(400, "WORKBENCH_DATASET_UNSUPPORTED_FORMAT", "当前仅支持 .xlsx 或 .csv 数据文件")


def _build_unique_headers(raw_headers: list[Any]) -> list[str]:
    headers: list[str] = []
    seen: dict[str, int] = {}
    for idx, cell in enumerate(raw_headers[:MAX_DATASET_COLUMNS], 1):
        base = re.sub(r"\s+", " ", _normalize_cell(cell))[:64] or f"列{idx}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        headers.append(base if count == 1 else f"{base}_{count}")
    return headers


def _parse_xlsx(raw_bytes: bytes, cap: int) -> tuple[list[str], list[dict[str, str]], bool]:
    try:
        wb = openpyxl.load_workbook(BytesIO(raw_bytes), read_only=True, data_only=True)
    except Exception as exc:
        raise WorkbenchError(400, "WORKBENCH_DATASET_PARSE_ERROR", "无法解析 Excel (.xlsx) 文件") from exc
    try:
        ws = wb.active
        row_iter = ws.iter_rows(values_only=True)
        header_row = None
        for row in row_iter:
            if row and any(_normalize_cell(v) for v in row):
                header_row = list(row)
                break
        if not header_row:
            raise WorkbenchError(400, "WORKBENCH_DATASET_EMPTY", "Excel 表头为空")
        headers = _build_unique_headers(header_row)
        rows: list[dict[str, str]] = []
        truncated = False
        for row in row_iter:
            if not row or not any(_normalize_cell(v) for v in row):
                continue
            if len(rows) >= cap:
                truncated = True
                break
            item = {
                headers[i]: _normalize_cell(row[i] if i < len(row) else "")
                for i in range(len(headers))
            }
            rows.append(item)
        return headers, rows, truncated
    finally:
        wb.close()


def _parse_csv(raw_bytes: bytes, cap: int) -> tuple[list[str], list[dict[str, str]], bool]:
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
    for row in reader:
        if row and any(c.strip() for c in row):
            header_row = row
            break
    if not header_row:
        raise WorkbenchError(400, "WORKBENCH_DATASET_EMPTY", "CSV 表头为空")
    headers = _build_unique_headers(header_row)
    rows: list[dict[str, str]] = []
    truncated = False
    for row in reader:
        if not row or not any(c.strip() for c in row):
            continue
        if len(rows) >= cap:
            truncated = True
            break
        item = {
            headers[i]: _normalize_cell(row[i] if i < len(row) else "")
            for i in range(len(headers))
        }
        rows.append(item)
    return headers, rows, truncated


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
        headers, rows, truncated = parse_tabular_bytes(
            filename=filename,
            raw_bytes=raw_bytes,
            max_rows=max_rows,
        )
        if not rows:
            raise WorkbenchError(400, "WORKBENCH_DATASET_EMPTY", "数据文件中没有可录入的数据行")

        self.root.mkdir(parents=True, exist_ok=True)
        dataset_id = "ds_" + uuid4().hex[:24]
        safe_name = Path(filename or "dataset.xlsx").name[:80]
        meta = {
            "dataset_id": dataset_id,
            "namespace": self.namespace,
            "filename": safe_name,
            "headers": headers,
            "row_count": len(rows),
            "truncated": truncated,
            "created_at": _utc_now(),
        }
        jsonl_bytes = "".join(
            json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n"
            for r in rows
        ).encode("utf-8")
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
        return meta

    def iter_rows(self, dataset_id: str) -> Iterator[tuple[int, dict[str, str]]]:
        """Stream `(1-based row_index, row_dict)` from disk without loading huge files twice."""
        self.get_meta(dataset_id)
        rows_path = self._rows_path(dataset_id)
        if not rows_path.is_file():
            raise WorkbenchError(404, "WORKBENCH_DATASET_NOT_FOUND", "未找到对应的数据源内容")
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
    """Export `data.extract_fields` collected detail records to a formula-safe Excel workbook."""
    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid")
    header_font = Font(bold=True, color="1E293B")

    ws = wb.active
    ws.title = "详情抽取结果"
    field_keys: list[str] = []
    seen: set[str] = set()
    for rec in records:
        for k in (rec.get("fields") or {}).keys():
            if k not in seen:
                seen.add(k)
                field_keys.append(k)

    headers = ["序号", "步骤 ID", "来源行摘要", "时间(UTC)", *field_keys]
    ws.append(headers)
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font

    for idx, rec in enumerate(records, 1):
        fields = rec.get("fields") or {}
        ws.append([
            idx,
            _safe_excel_cell(str(rec.get("step_id") or "")),
            _safe_excel_cell(str(rec.get("display_label") or "")),
            _safe_excel_cell(str(rec.get("ts") or "")),
            *[_safe_excel_cell(str(fields.get(k, ""))) for k in field_keys],
        ])

    for col_idx in range(1, len(headers) + 1):
        letter = openpyxl.utils.get_column_letter(col_idx)
        ws.column_dimensions[letter].width = 22 if col_idx > 4 else 18

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
