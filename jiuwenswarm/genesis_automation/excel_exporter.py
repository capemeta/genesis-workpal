"""Deterministic Python/openpyxl statistics & Excel report exporter for workbench automation."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any
import uuid

from openpyxl import Workbook, load_workbook
from openpyxl.cell import Cell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9\u4e00-\u9fff._-]+")
_SECRET_KEY_RE = re.compile(
    r"(password|passwd|pwd|secret|token|cookie|authorization|api_?key|private_?key|cvv|pin|口令|密码)",
    re.IGNORECASE,
)
_MAX_EXPORT_RECORDS = 10_000
_MAX_COLUMNS = 40


def _runs_root(base_dir: Path | None = None) -> Path:
    root = (base_dir if base_dir is not None else (get_workspace_root_dir() / "workbench" / "runs")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _sanitize_filename(raw_name: str, default_stem: str = "workpal_report") -> str:
    cleaned = _SAFE_FILENAME_RE.sub("_", str(raw_name or "").strip()).strip("._")
    if not cleaned:
        cleaned = default_stem
    if not cleaned.lower().endswith(".xlsx"):
        cleaned = f"{cleaned}.xlsx"
    if ".." in cleaned or "/" in cleaned or "\\" in cleaned:
        raise WorkbenchError(400, "INVALID_FILENAME", "导出文件名不合法")
    return cleaned[:120]


def _to_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("¥", "").replace("$", "").replace("%", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _flatten_record(rec: dict[str, Any]) -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for k, v in rec.items():
        key = str(k).strip()
        if not key or _SECRET_KEY_RE.search(key):
            continue
        if isinstance(v, (str, int, float, bool)) or v is None:
            flat[key] = v
        elif isinstance(v, dict):
            # Keep compact string summary for nested objects.
            safe_sub = {sk: sv for sk, sv in v.items() if not _SECRET_KEY_RE.search(str(sk))}
            flat[key] = json.dumps(safe_sub, ensure_ascii=False)[:300]
        elif isinstance(v, list):
            flat[key] = ", ".join(str(x) for x in v[:10])[:300]
        else:
            flat[key] = str(v)[:300]
    return flat


def compute_deterministic_summary(
    records: list[dict[str, Any]],
    *,
    group_by: str | None = None,
    sum_fields: list[str] | None = None,
) -> dict[str, Any]:
    """Compute exact, zero-hallucination counts and numeric aggregations in Python."""
    total_records = len(records)
    sums: dict[str, float] = {}
    avgs: dict[str, float] = {}
    for field in sum_fields or []:
        nums = [n for n in (_to_number(r.get(field)) for r in records) if n is not None]
        if nums:
            sums[field] = round(sum(nums), 4)
            avgs[field] = round(sum(nums) / len(nums), 4)

    groups: list[dict[str, Any]] = []
    clean_group = str(group_by or "").strip()
    if clean_group:
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for rec in records:
            raw_val = rec.get(clean_group)
            label = str(raw_val).strip() if raw_val not in (None, "") else "未分类"
            buckets[label].append(rec)
        for label, items in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            row: dict[str, Any] = {
                clean_group: label,
                "count": len(items),
                "ratio": f"{(len(items) / total_records * 100):.1f}%" if total_records else "0.0%",
            }
            for field in sum_fields or []:
                nums = [n for n in (_to_number(r.get(field)) for r in items) if n is not None]
                row[f"{field}_sum"] = round(sum(nums), 4) if nums else 0
            groups.append(row)

    return {
        "total_records": total_records,
        "group_by": clean_group or None,
        "groups": groups,
        "sums": sums,
        "avgs": avgs,
    }


def _append_row(sheet: Worksheet, values: list[Any], *, literal_text: bool) -> None:
    if not literal_text:
        sheet.append(values)
        return
    cells = []
    for value in values:
        cell = Cell(sheet, value=value)
        if isinstance(value, str):
            cell.data_type = "s"
        cells.append(cell)
    sheet.append(cells)


def export_records_to_excel(
    records: list[dict[str, Any]],
    *,
    filename: str = "工作台统计台账.xlsx",
    title: str = "WorkPal 数据统计报表",
    sheet_name: str = "明细数据",
    group_by: str | None = None,
    sum_fields: list[str] | None = None,
    columns: list[str] | None = None,
    source_channel: str = "api",
    source_url: str = "",
    pages_fetched: int = 1,
    run_id: str | None = None,
    template_path: Path | None = None,
    runs_base_dir: Path | None = None,
    source_dataset_id: str = "",
    literal_text: bool = False,
) -> dict[str, Any]:
    """Deterministically aggregate records and write a styled Excel workbook under runs/<run_id>/artifacts/."""
    if not isinstance(records, list):
        raise WorkbenchError(400, "INVALID_RECORDS", "导出数据必须是记录数组")
    if len(records) > _MAX_EXPORT_RECORDS:
        raise WorkbenchError(413, "TOO_MANY_RECORDS", f"单次导出记录上限为 {_MAX_EXPORT_RECORDS} 条")

    flat_records = [_flatten_record(r) for r in records if isinstance(r, dict)]
    summary = compute_deterministic_summary(flat_records, group_by=group_by, sum_fields=sum_fields)

    # Resolve column order deterministically.
    if columns:
        ordered_cols = [str(c).strip() for c in columns if str(c).strip() and not _SECRET_KEY_RE.search(str(c))][:_MAX_COLUMNS]
    else:
        seen_cols: list[str] = []
        seen_set: set[str] = set()
        for rec in flat_records[:200]:
            for k in rec.keys():
                if k not in seen_set:
                    seen_set.add(k)
                    seen_cols.append(k)
                    if len(seen_cols) >= _MAX_COLUMNS:
                        break
            if len(seen_cols) >= _MAX_COLUMNS:
                break
        ordered_cols = seen_cols or ["说明"]

    clean_run_id = re.sub(r"[^A-Za-z0-9_-]+", "", str(run_id or "")) or f"run_{uuid.uuid4().hex[:10]}"
    base = _runs_root(runs_base_dir)
    run_dir = (base / clean_run_id).resolve()
    if not run_dir.is_relative_to(base):
        raise WorkbenchError(400, "INVALID_RUN_ID", "运行标识路径非法")
    artifacts_dir = run_dir / "artifacts"
    data_dir = run_dir / "data"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    # Save raw sanitized JSON snapshot alongside workbook for reproducibility and skill compilation.
    raw_json_path = data_dir / "raw_records.json"
    raw_json_bytes = json.dumps(flat_records, ensure_ascii=False, indent=2).encode("utf-8")
    raw_json_path.write_bytes(raw_json_bytes)
    checksum = hashlib.sha256(raw_json_bytes).hexdigest()[:16]

    safe_name = _sanitize_filename(filename)
    out_path = (artifacts_dir / safe_name).resolve()
    if not out_path.is_relative_to(artifacts_dir):
        raise WorkbenchError(400, "INVALID_FILENAME", "导出路径非法")

    if template_path is not None and template_path.is_file() and template_path.suffix.lower() == ".xlsx":
        wb = load_workbook(str(template_path))
        ws_detail = wb.active
    else:
        wb = Workbook()
        ws_detail = wb.active
        ws_detail.title = str(sheet_name or "明细数据")[:31]

    header_fill = PatternFill(start_color="2563EB", end_color="2563EB", fill_type="solid")
    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    zebra_fill = PatternFill(start_color="F8FAFD", end_color="F8FAFD", fill_type="solid")
    body_font = Font(name="Microsoft YaHei", size=10, color="1E293B")
    thin_side = Side(border_style="thin", color="E2E8F0")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    if template_path is None:
        _append_row(ws_detail, ordered_cols, literal_text=literal_text)
        for col_idx in range(1, len(ordered_cols) + 1):
            c = ws_detail.cell(row=1, column=col_idx)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="left", vertical="center")
            c.border = cell_border
        ws_detail.freeze_panes = "A2"

    start_row = ws_detail.max_row + 1
    for idx, rec in enumerate(flat_records):
        row_values = [rec.get(col, "") for col in ordered_cols]
        _append_row(ws_detail, row_values, literal_text=literal_text)
        row_num = start_row + idx
        for col_idx in range(1, len(ordered_cols) + 1):
            c = ws_detail.cell(row=row_num, column=col_idx)
            c.font = body_font
            c.border = cell_border
            if idx % 2 == 1:
                c.fill = zebra_fill

    for col_idx, col_name in enumerate(ordered_cols, start=1):
        max_len = len(str(col_name))
        for rec in flat_records[:200]:
            val_len = len(str(rec.get(col_name, "")))
            if val_len > max_len:
                max_len = val_len
        ws_detail.column_dimensions[get_column_letter(col_idx)].width = min(44, max(12, max_len + 4))

    # Add deterministic summary sheet.
    summary_sheet_name = "汇总统计"
    if summary_sheet_name in wb.sheetnames:
        ws_sum = wb[summary_sheet_name]
    else:
        ws_sum = wb.create_sheet(title=summary_sheet_name, index=0)

    _append_row(ws_sum, ["报表标题", title], literal_text=literal_text)
    ws_sum.append(["记录总数", summary["total_records"]])
    ws_sum.append(["数据来源通道", "接口精准抓取 (API)" if source_channel == "api" else "页面识别提取 (UI)"])
    ws_sum.append(["抓取页数", int(pages_fetched or 1)])
    ws_sum.append(["来源地址", source_url[:240]])
    if source_dataset_id:
        ws_sum.append(["工作台数据集 ID", source_dataset_id])
    ws_sum.append(["生成时间 (UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")])
    ws_sum.append(["数据校验指纹", checksum])
    ws_sum.append([])

    if summary["groups"]:
        group_headers = list(summary["groups"][0].keys())
        _append_row(ws_sum, group_headers, literal_text=literal_text)
        hdr_row = ws_sum.max_row
        for col_idx in range(1, len(group_headers) + 1):
            c = ws_sum.cell(row=hdr_row, column=col_idx)
            c.fill = header_fill
            c.font = header_font
            c.border = cell_border
        for g_row in summary["groups"]:
            _append_row(ws_sum, [g_row.get(h, "") for h in group_headers], literal_text=literal_text)

    for col_idx in range(1, 6):
        ws_sum.column_dimensions[get_column_letter(col_idx)].width = 24

    wb.save(str(out_path))

    return {
        "run_id": clean_run_id,
        "filename": safe_name,
        "file_path": str(out_path),
        "size_bytes": int(out_path.stat().st_size) if out_path.is_file() else 0,
        "raw_json_path": str(raw_json_path),
        "checksum": checksum,
        "source_channel": "api" if source_channel == "api" else "ui",
        "pages_fetched": int(pages_fetched or 1),
        "columns": ordered_cols,
        "summary": summary,
        "preview_rows": flat_records[:10],
    }



_ALLOWED_ARCHIVE_SUFFIXES = frozenset({
    ".xlsx", ".xls", ".csv", ".json", ".docx", ".pptx", ".pdf",
    ".md", ".txt", ".png", ".jpg", ".jpeg", ".webp",
})


def _is_owned_workbench_session_artifact(src: Path, owner_key: str) -> bool:
    """Return True if `src` resides inside an active owner's workbench_sessions/<sid>/(artifacts|work|uploads|screenshots)."""
    from jiuwenswarm.common.paths import get_workspace_root_dir

    sessions_root = (get_workspace_root_dir() / "workbench_sessions").resolve()
    if not src.is_relative_to(sessions_root):
        return False
    try:
        rel_parts = src.relative_to(sessions_root).parts
    except ValueError:
        return False
    if len(rel_parts) < 3:
        return False
    session_dir = (sessions_root / rel_parts[0]).resolve()
    if session_dir.parent != sessions_root or rel_parts[1] not in {"artifacts", "work", "uploads", "screenshots"}:
        return False
    binding_path = session_dir / "binding.json"
    try:
        if not binding_path.is_file() or binding_path.resolve(strict=True) != binding_path:
            return False
        parsed = json.loads(binding_path.read_text(encoding="utf-8"))
        return isinstance(parsed, dict) and str(parsed.get("owner") or "").strip() == owner_key
    except (OSError, ValueError, RuntimeError):
        return False


def resolve_workbench_artifact_for_user(
    file_path: str,
    *,
    runs_base_dir: Path | None = None,
    owner_key: str | None = None,
) -> Path:
    """Resolve and authorize a generated workbench or automation artifact for archive/download."""
    from jiuwenswarm.genesis_workbench.history_store import resolve_active_owner_key

    runs_root = _runs_root(runs_base_dir)
    raw = str(file_path or "").strip()
    if not raw:
        raise WorkbenchError(400, "INVALID_ARTIFACT_PATH", "文件路径不能为空")
    try:
        src = Path(raw).resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as exc:
        raise WorkbenchError(404, "ARTIFACT_NOT_FOUND", "产物文件不存在或已被移动") from exc
    if not src.is_file():
        raise WorkbenchError(404, "ARTIFACT_NOT_FOUND", "产物文件不存在或已被移动")

    in_runs = src.is_relative_to(runs_root)
    in_owned_session = False
    if not in_runs:
        active_owner = owner_key if owner_key is not None else resolve_active_owner_key()
        in_owned_session = _is_owned_workbench_session_artifact(src, active_owner)
    if not in_runs and not in_owned_session:
        raise WorkbenchError(403, "ARTIFACT_PATH_NOT_ALLOWED", "仅允许访问当前工作台或自动化运行产物目录内的文件")
    if src.suffix.lower() not in _ALLOWED_ARCHIVE_SUFFIXES:
        raise WorkbenchError(403, "FORBIDDEN_FILE_TYPE", "不支持该类型的产物文件")
    return src


def archive_run_artifact_to_library(
    *,
    file_path: str,
    target_dir: str = "工作台报表",
    app_name: str = "",
    runs_base_dir: Path | None = None,
    library_root: Path | None = None,
    owner_key: str | None = None,
) -> dict[str, Any]:
    """Safely archive a generated workbench/automation artifact into Genesis Library."""
    import shutil
    import time
    from jiuwenswarm.genesis_library.storage import (
        _entry_to_dict,
        _unique_child_path,
        _update_meta,
        get_library_root,
        library_item_key,
        normalize_abs_path,
        record_recent,
        resolve_library_path,
        validate_entry_name,
    )

    src = resolve_workbench_artifact_for_user(
        file_path,
        runs_base_dir=runs_base_dir,
        owner_key=owner_key,
    )

    lib_base = (library_root or get_library_root()).resolve()
    lib_base.mkdir(parents=True, exist_ok=True)
    clean_dir = str(target_dir or "工作台报表").strip().strip("/\\")
    dest_parent, _ = resolve_library_path(clean_dir, lib_base)
    dest_parent.mkdir(parents=True, exist_ok=True)
    clean_name = validate_entry_name(src.name)
    dest = _unique_child_path(dest_parent, clean_name)
    shutil.copy2(src, dest)

    rel = dest.relative_to(lib_base).as_posix()
    key = library_item_key(rel)
    source_title = f"工作台自动化报表 · {app_name}" if app_name else "工作台自动化报表"

    def _mutate(meta: dict[str, Any]) -> None:
        meta["archived_sources"][key] = {
            "source_path": str(src),
            "source_path_norm": normalize_abs_path(src),
            "session_id": None,
            "session_title": source_title,
            "archived_at": int(time.time() * 1000),
        }

    meta = _update_meta(_mutate, root=lib_base)
    item = _entry_to_dict(dest, lib_base, meta)
    record_recent(
        key=item["key"],
        source="library",
        path=item["path"],
        name=item["name"],
        session_id=None,
        session_title=source_title,
        root=lib_base,
    )
    return item
