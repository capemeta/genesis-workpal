"""JSON-serializable XLSX grid hydration and safe restricted formula evaluator."""

from __future__ import annotations

import io
import math
from typing import Any

import openpyxl

from jiuwenswarm.genesis_office.contract import OfficeContractError, OfficeProblem
from jiuwenswarm.genesis_office.formula_guard import (
    CellRect,
    analyze_restricted_formula,
    index_to_col_letters,
    parse_a1_cell,
)
from jiuwenswarm.genesis_office.xlsx_package import inspect_xlsx_package

MAX_HYDRATE_ROWS = 15000
MAX_HYDRATE_COLS = 64
MAX_HYDRATE_CELLS = 50000


def format_cell_display(value: Any, number_format: str | None) -> str:
    """Format a scalar cell value using common Excel number format patterns."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            return "#NUM!"
        fmt = (number_format or "General").split(";", 1)[0]
        if "%" in fmt:
            decimals = 0
            if "." in fmt:
                after_dot = fmt.split(".", 1)[1]
                decimals = sum(1 for ch in after_dot if ch in ("0", "#"))
            return f"{float(value) * 100:.{decimals}f}%"
        if "¥" in fmt or "￥" in fmt:
            decimals = 2 if ".00" in fmt else (1 if ".0" in fmt else 0)
            return f"¥{float(value):,.{decimals}f}"
        if "$" in fmt:
            decimals = 2 if ".00" in fmt else 0
            return f"${float(value):,.{decimals}f}"
        if "#,##0" in fmt:
            decimals = 2 if ".00" in fmt else (1 if ".0" in fmt else 0)
            return f"{float(value):,.{decimals}f}"
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return f"{value:g}" if isinstance(value, float) else str(value)
    return str(value)


def _normalize_excel_rgb(color_obj: Any) -> str | None:
    """Convert openpyxl Color object into '#RRGGBB' when explicit RGB is present."""
    if color_obj is None:
        return None
    if getattr(color_obj, "type", None) != "rgb":
        return None
    rgb = getattr(color_obj, "rgb", None)
    if not isinstance(rgb, str):
        return None
    cleaned = rgb.strip().upper()
    if len(cleaned) == 8:
        # ARGB: ignore transparent '00000000'
        if cleaned == "00000000":
            return None
        cleaned = cleaned[2:]
    if len(cleaned) == 6 and all(ch in "0123456789ABCDEF" for ch in cleaned):
        return f"#{cleaned}"
    return None


def hydrate_xlsx_workbook(xlsx_bytes: bytes) -> dict[str, Any]:
    """Parse an .xlsx archive into a lightweight JSON workbook model for the Web Studio.

    Returns both security/read-only inspection metadata and bounded grid cells with
    values, formulas, styles, merged ranges, and hidden row/column indices.
    """
    report = inspect_xlsx_package(xlsx_bytes)
    report_dict: dict[str, Any] = {
        "editable": report.editable,
        "readOnlyReasons": list(report.read_only_reasons),
        "date1904": report.date1904,
        "hasSharedStrings": report.has_shared_strings,
        "hasStyles": report.has_styles,
        "hasCalcChain": report.has_calc_chain,
        "chartCount": len(report.chart_parts),
        "drawingCount": len(report.drawing_parts),
        "commentCount": len(report.comment_parts),
        "totalUncompressedBytes": report.total_uncompressed_bytes,
    }

    if not report.sheets:
        return {"report": report_dict, "sheets": []}

    wb_formulas = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    wb_cached = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)

    sheets_out: list[dict[str, Any]] = []
    for idx, summary in enumerate(report.sheets):
        if summary.name not in wb_formulas.sheetnames:
            continue
        ws_f = wb_formulas[summary.name]
        ws_v = wb_cached[summary.name]
        safe_sheet_id = (
            summary.sheet_id
            if summary.sheet_id and all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in summary.sheet_id)
            else f"sheet_{idx + 1}"
        )

        max_row = min(max(ws_f.max_row or 1, 12), MAX_HYDRATE_ROWS)
        max_col = min(max(ws_f.max_column or 1, 8), MAX_HYDRATE_COLS)
        truncated = (ws_f.max_row or 0) > MAX_HYDRATE_ROWS or (ws_f.max_column or 0) > MAX_HYDRATE_COLS

        cells: dict[str, dict[str, Any]] = {}
        # Iterate sparse populated cells directly instead of O(max_row * max_col) dense ws.cell() lookups
        # so 10,000+ row workbooks hydrate in milliseconds without instantiating empty cells.
        sparse_f = getattr(ws_f, "_cells", None)
        sparse_v = getattr(ws_v, "_cells", None) or {}
        if isinstance(sparse_f, dict):
            populated_coords = sorted(
                (r, c)
                for (r, c) in sparse_f.keys()
                if 1 <= r <= max_row and 1 <= c <= max_col
            )
        else:
            populated_coords = [
                (r, c)
                for r in range(1, max_row + 1)
                for c in range(1, max_col + 1)
            ]

        for r, c in populated_coords:
            if len(cells) >= MAX_HYDRATE_CELLS:
                truncated = True
                break
            cell_f = sparse_f[(r, c)] if isinstance(sparse_f, dict) else ws_f.cell(row=r, column=c)
            cell_v = sparse_v.get((r, c)) if isinstance(sparse_v, dict) else ws_v.cell(row=r, column=c)
            raw_val = cell_f.value
            cached_val = cell_v.value if cell_v is not None else None
            num_fmt = cell_f.number_format or "General"
            is_bold = bool(cell_f.font and cell_f.font.bold)
            is_italic = bool(cell_f.font and cell_f.font.italic)
            font_family = str(cell_f.font.name).strip() if (cell_f.font and cell_f.font.name) else None
            font_size = float(cell_f.font.size) if (cell_f.font and cell_f.font.size) else None
            text_color = _normalize_excel_rgb(cell_f.font.color) if cell_f.font else None
            bg_color = (
                _normalize_excel_rgb(cell_f.fill.fgColor)
                if (cell_f.fill and getattr(cell_f.fill, "fill_type", None) == "solid")
                else None
            )
            align = cell_f.alignment.horizontal if cell_f.alignment else None
            wrap_text = bool(cell_f.alignment and cell_f.alignment.wrap_text)

            has_content = (
                raw_val is not None
                or is_bold
                or is_italic
                or text_color is not None
                or bg_color is not None
                or wrap_text
                or num_fmt != "General"
            )
            if not has_content:
                continue

            ref = f"{index_to_col_letters(c - 1)}{r}"
            if isinstance(raw_val, str) and raw_val.startswith("="):
                formula_str: str | None = raw_val
                scalar_val = cached_val if not (isinstance(cached_val, str) and cached_val.startswith("=")) else None
            else:
                formula_str = None
                scalar_val = raw_val

            # Normalize non-JSON scalars (e.g. datetime) to ISO string.
            if scalar_val is not None and not isinstance(scalar_val, (str, int, float, bool)):
                scalar_val = str(scalar_val)

            cells[ref] = {
                "row": r - 1,
                "col": c - 1,
                "ref": ref,
                "value": scalar_val,
                "formula": formula_str,
                "display": format_cell_display(scalar_val, num_fmt) if scalar_val is not None else (formula_str or ""),
                "numberFormat": num_fmt,
                "bold": is_bold,
                "italic": is_italic,
                "fontFamily": font_family,
                "fontSize": font_size,
                "textColor": text_color,
                "bgColor": bg_color,
                "wrapText": wrap_text,
                "align": align or ("right" if isinstance(scalar_val, (int, float)) and not isinstance(scalar_val, bool) else "left"),
            }

        col_widths: dict[str, float] = {}
        for col_idx in range(max_col):
            letter = index_to_col_letters(col_idx)
            dim = ws_f.column_dimensions.get(letter)
            if dim is not None and dim.width is not None:
                col_widths[letter] = round(float(dim.width), 2)

        sheets_out.append(
            {
                "sheetId": safe_sheet_id,
                "name": summary.name,
                "rowCount": max_row,
                "colCount": max_col,
                "truncated": truncated,
                "cells": cells,
                "colWidths": col_widths,
                "mergedRanges": [
                    {
                        "rowStart": mr.row_start,
                        "rowEnd": mr.row_end,
                        "colStart": mr.col_start,
                        "colEnd": mr.col_end,
                    }
                    for mr in summary.merged_ranges
                ],
                "hiddenRows": sorted(summary.hidden_rows),
                "hiddenCols": sorted(summary.hidden_cols),
                "freezePane": ws_f.freeze_panes,
            }
        )

    return {"report": report_dict, "sheets": sheets_out}


def read_sheet_range_matrix(
    xlsx_bytes: bytes,
    sheet_id: str,
    target_rect: CellRect,
) -> dict[str, Any]:
    """Read a strictly bounded cell matrix from an .xlsx workbook."""
    hydrated = hydrate_xlsx_workbook(xlsx_bytes)
    sheet = next(
        (s for s in hydrated["sheets"] if s["sheetId"] == sheet_id or s["name"] == sheet_id),
        None,
    )
    if sheet is None:
        raise OfficeContractError(
            f"Worksheet not found: {sheet_id!r}",
            OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.sheetNotFound", retryable=False),
        )

    rows_out: list[list[dict[str, Any]]] = []
    cells_map = sheet["cells"]
    for r in range(target_rect.row_start, target_rect.row_end):
        row_items: list[dict[str, Any]] = []
        for c in range(target_rect.col_start, target_rect.col_end):
            ref = f"{index_to_col_letters(c)}{r + 1}"
            cell = cells_map.get(ref)
            row_items.append(
                {
                    "ref": ref,
                    "value": cell["value"] if cell else None,
                    "formula": cell["formula"] if cell else None,
                    "display": cell["display"] if cell else "",
                    "numberFormat": cell["numberFormat"] if cell else "General",
                }
            )
        rows_out.append(row_items)

    return {
        "sheetId": sheet["sheetId"],
        "sheetName": sheet["name"],
        "range": {
            "sheetId": sheet["sheetId"],
            "rowStart": target_rect.row_start,
            "rowEnd": target_rect.row_end,
            "colStart": target_rect.col_start,
            "colEnd": target_rect.col_end,
        },
        "cells": rows_out,
    }


def extract_formula_dependencies(formula: str) -> list[str]:
    """Return sorted A1 references/ranges read by a validated restricted formula."""
    analysis = analyze_restricted_formula(formula)
    refs: list[str] = []
    for rect in analysis.referenced_rects:
        start = f"{index_to_col_letters(rect.col_start)}{rect.row_start + 1}"
        if rect.row_end - rect.row_start == 1 and rect.col_end - rect.col_start == 1:
            refs.append(start)
        else:
            end = f"{index_to_col_letters(rect.col_end - 1)}{rect.row_end}"
            refs.append(f"{start}:{end}")
    return list(dict.fromkeys(refs))


def compare_hydrated_workbooks(
    left_wb: dict[str, Any],
    right_wb: dict[str, Any],
) -> list[dict[str, Any]]:
    """Compute structured cell-level diffs between two hydrated workbooks."""
    left_by_name = {s["name"]: s for s in left_wb.get("sheets", [])}
    right_by_name = {s["name"]: s for s in right_wb.get("sheets", [])}
    all_names = list(dict.fromkeys([*left_by_name.keys(), *right_by_name.keys()]))

    diffs: list[dict[str, Any]] = []
    for sheet_name in all_names:
        ls = left_by_name.get(sheet_name)
        rs = right_by_name.get(sheet_name)
        l_cells = ls["cells"] if ls else {}
        r_cells = rs["cells"] if rs else {}
        sheet_id = (rs or ls)["sheetId"]
        all_refs = sorted(
            set(l_cells.keys()) | set(r_cells.keys()),
            key=lambda ref: parse_a1_cell(ref),
        )
        for ref in all_refs:
            lc = l_cells.get(ref)
            rc = r_cells.get(ref)
            l_val = lc.get("formula") or lc.get("value") if lc else None
            r_val = rc.get("formula") or rc.get("value") if rc else None
            l_disp = lc.get("display", "") if lc else ""
            r_disp = rc.get("display", "") if rc else ""
            l_style = (
                (lc.get("bold"), lc.get("italic"), lc.get("fontFamily"), lc.get("fontSize"), lc.get("textColor"), lc.get("bgColor"), lc.get("wrapText"), lc.get("align"), lc.get("numberFormat"))
                if lc
                else None
            )
            r_style = (
                (rc.get("bold"), rc.get("italic"), rc.get("fontFamily"), rc.get("fontSize"), rc.get("textColor"), rc.get("bgColor"), rc.get("wrapText"), rc.get("align"), rc.get("numberFormat"))
                if rc
                else None
            )
            if l_val == r_val and l_disp == r_disp and l_style == r_style:
                continue
            row, col = parse_a1_cell(ref)
            if lc is None:
                kind = "added"
            elif rc is None:
                kind = "removed"
            else:
                kind = "changed"
            diffs.append(
                {
                    "sheetId": sheet_id,
                    "sheetName": sheet_name,
                    "ref": ref,
                    "row": row,
                    "col": col,
                    "kind": kind,
                    "leftDisplay": l_disp,
                    "rightDisplay": r_disp,
                    "leftFormula": lc.get("formula") if lc else None,
                    "rightFormula": rc.get("formula") if rc else None,
                    "styleOnly": l_val == r_val and l_disp == r_disp,
                }
            )
    return diffs
