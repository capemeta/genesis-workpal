"""Unified ChartSpec-to-PNG renderer and multi-section Word report generator for Workbench."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4
from zipfile import ZipFile

from .batch_store import before_publish, check_export, desktop_job
from .session_storage import check_storage_growth
from jiuwenswarm.genesis_workbench.analysis import _extract_source_coverage, build_chart_spec, read_calculation
from jiuwenswarm.genesis_workbench.datasets import is_exhausted_observed_api_capture, load_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.measurement import (
    as_decimal,
    format_percent,
    numeric_result,
    resolve_metadata_percent_decimals,
    total_percent_label,
)

_PALETTE = [
    "#2563EB",
    "#0891B2",
    "#059669",
    "#D97706",
    "#7C3AED",
    "#DB2777",
    "#4F46E5",
    "#0D9488",
    "#EA580C",
    "#64748B",
]
_CJK_FONT_CANDIDATES = (
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "Hiragino Sans GB",
    "Noto Sans CJK SC",
    "Source Han Sans SC",
    "WenQuanYi Micro Hei",
    "Arial Unicode MS",
)
_CN_NUMERALS = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")
_SAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_MAX_SQL_TABLE_COLUMNS = 12
_MAX_TABLE_CELL_CHARS = 200
_CACHED_FONT_NAME: str | None = None


def _sanitize_xml_text(text: Any) -> str:
    return _XML_ILLEGAL_RE.sub("", str(text))


def _resolve_cjk_font() -> str:
    global _CACHED_FONT_NAME
    if _CACHED_FONT_NAME is not None:
        return _CACHED_FONT_NAME
    try:
        from matplotlib import font_manager

        available = {f.name for f in font_manager.fontManager.ttflist}
        for candidate in _CJK_FONT_CANDIDATES:
            if candidate in available:
                _CACHED_FONT_NAME = candidate
                return candidate
    except Exception:
        pass
    _CACHED_FONT_NAME = "DejaVu Sans"
    return _CACHED_FONT_NAME


def _format_num(val: Any) -> str:
    if val is None:
        return "-"
    if isinstance(val, int):
        return f"{val:,}"
    if isinstance(val, float):
        if val.is_integer():
            return f"{int(val):,}"
        return str(val)
    return _sanitize_xml_text(val)


def _truncate_label(text: Any, max_len: int = 18) -> str:
    s = _sanitize_xml_text(text if text is not None and str(text).strip() else "未填写").strip()
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


def render_chart_spec_to_png(chart_spec: dict[str, Any], *, dpi: int = 180) -> bytes:
    """Render a Workbench ChartSpec into a high-DPI PNG byte buffer using thread-safe OO matplotlib."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.font_manager import FontProperties

    font_name = _resolve_cjk_font()
    fp_title = FontProperties(family=font_name, size=12, weight="bold")
    fp_label = FontProperties(family=font_name, size=9.5)
    fp_small = FontProperties(family=font_name, size=8.5)
    fp_center = FontProperties(family=font_name, size=14, weight="bold")

    chart_type = str(chart_spec.get("chartType") or "horizontal_bar").lower()
    title = _sanitize_xml_text(chart_spec.get("title") or "统计图表")
    categories = chart_spec.get("categories") or []
    points = chart_spec.get("points") or []
    grouping = chart_spec.get("grouping") or {}
    pct_decimals = resolve_metadata_percent_decimals(chart_spec)

    # Degrade all-zero or negative donut/pie specs safely to horizontal_bar so matplotlib never throws.
    if chart_type in {"donut", "pie"} and categories:
        raw_cat_vals = [float(c.get("value", c.get("count", 0)) or 0) for c in categories]
        if any(v < 0 for v in raw_cat_vals) or sum(raw_cat_vals) <= 0:
            chart_type = "horizontal_bar"

    if chart_type in {"donut", "pie"} and categories:
        fig_h = max(4.4, min(7.6, 0.34 * len(categories) + 1.8))
        fig = Figure(figsize=(7.6, fig_h), dpi=dpi, facecolor="white")
        FigureCanvasAgg(fig)
        ax = fig.add_axes([0.04, 0.08, 0.46, 0.78])
        values = [max(0.0, float(c.get("value", c.get("count", 0)) or 0)) for c in categories]
        total = sum(values) or 1.0
        colors = [_PALETTE[i % len(_PALETTE)] for i in range(len(categories))]
        wedge_kwargs = (
            {"width": 0.42, "edgecolor": "white", "linewidth": 1.8}
            if chart_type == "donut"
            else {"edgecolor": "white", "linewidth": 1.4}
        )
        wedges, _ = ax.pie(
            values,
            colors=colors,
            startangle=90,
            counterclock=False,
            wedgeprops=wedge_kwargs,
        )
        if chart_type == "donut":
            total_val = chart_spec.get("total", total)
            ax.text(0, 0.06, _format_num(total_val), ha="center", va="center", fontproperties=fp_center, color="#0F172A")
            ax.text(0, -0.16, "总计", ha="center", va="center", fontproperties=fp_small, color="#64748B")
        legend_labels = []
        for c in categories:
            lbl = _truncate_label(c.get("label"), 14)
            val = c.get("value", c.get("count", 0))
            pct = c.get("percent")
            pct_str = (
                f" ({format_percent(pct, pct_decimals)})"
                if isinstance(pct, (int, float)) and not isinstance(pct, bool)
                else ""
            )
            legend_labels.append(f"{lbl}：{_format_num(val)}{pct_str}")
        ax.legend(
            wedges,
            legend_labels,
            loc="center left",
            bbox_to_anchor=(1.02, 0.5),
            frameon=False,
            prop=fp_label,
        )
        fig.suptitle(title, x=0.04, y=0.96, ha="left", fontproperties=fp_title, color="#0F172A")

    elif chart_type == "horizontal_bar" and categories:
        n = len(categories)
        height = max(3.6, min(8.5, 0.46 * n + 1.5))
        fig = Figure(figsize=(7.6, height), dpi=dpi, facecolor="white")
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        labels = [_truncate_label(c.get("label"), 16) for c in categories][::-1]
        values = [float(c.get("value", c.get("count", 0)) or 0) for c in categories][::-1]
        percents = [c.get("percent") for c in categories][::-1]
        y_pos = list(range(n))
        colors = [_PALETTE[(n - 1 - i) % len(_PALETTE)] for i in range(n)]
        bars = ax.barh(y_pos, values, height=0.62, color=colors, edgecolor="none")
        ax.set_yticks(y_pos)
        ax.set_yticklabels(labels, fontproperties=fp_label, color="#1E293B")
        min_v = min(0.0, min(values) if values else 0.0)
        max_v = max(0.0, max(values) if values else 0.0)
        span = max(abs(max_v - min_v), 1.0)
        x_lo = min_v - span * 0.24 if min_v < 0 else 0.0
        x_hi = max_v + span * 0.28 if max_v > 0 or min_v == 0 else span * 0.08
        ax.set_xlim(x_lo, x_hi)
        if min_v < 0:
            ax.axvline(0, color="#94A3B8", linewidth=1.0)
        ax.xaxis.grid(True, linestyle="--", alpha=0.35, color="#CBD5E1")
        ax.set_axisbelow(True)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color("#CBD5E1")
        ax.spines["bottom"].set_color("#CBD5E1")
        for tick in ax.get_xticklabels():
            tick.set_fontproperties(fp_small)
            tick.set_color("#64748B")
        for bar, val, pct in zip(bars, values, percents):
            pct_str = (
                f" ({format_percent(pct, pct_decimals)})"
                if isinstance(pct, (int, float)) and not isinstance(pct, bool)
                else ""
            )
            if val < 0:
                ax.text(
                    val - span * 0.02,
                    bar.get_y() + bar.get_height() / 2.0,
                    f"{_format_num(val)}{pct_str}",
                    va="center",
                    ha="right",
                    fontproperties=fp_small,
                    color="#0F172A",
                )
            else:
                ax.text(
                    val + span * 0.02,
                    bar.get_y() + bar.get_height() / 2.0,
                    f"{_format_num(val)}{pct_str}",
                    va="center",
                    ha="left",
                    fontproperties=fp_small,
                    color="#0F172A",
                )
        ax.set_title(title, loc="left", pad=12, fontproperties=fp_title, color="#0F172A")
        fig.tight_layout()

    elif chart_type == "bar" and (categories or points):
        fig = Figure(figsize=(7.6, 4.3), dpi=dpi, facecolor="white")
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        if categories:
            labels = [_truncate_label(c.get("label"), 12) for c in categories]
            values = [float(c.get("value", c.get("count", 0)) or 0) for c in categories]
        else:
            labels = [_sanitize_xml_text(p.get("period") or "") for p in points]
            values = [float(p.get("count", 0) or 0) for p in points]
        x_pos = list(range(len(labels)))
        colors = [_PALETTE[i % len(_PALETTE)] for i in range(len(labels))] if categories else ["#2563EB"] * len(labels)
        bars = ax.bar(x_pos, values, width=0.58, color=colors, edgecolor="none")
        step = max(1, len(labels) // 10) if len(labels) > 15 else 1
        ax.set_xticks(x_pos[::step])
        rotate = 28 if len(labels) > 6 or any(len(lbl) > 6 for lbl in labels[::step]) else 0
        ax.set_xticklabels(
            labels[::step],
            fontproperties=fp_small,
            rotation=rotate,
            ha="right" if rotate else "center",
            color="#1E293B",
        )
        min_v = min(0.0, min(values) if values else 0.0)
        max_v = max(0.0, max(values) if values else 0.0)
        span = max(abs(max_v - min_v), 1.0)
        y_lo = min_v - span * 0.16 if min_v < 0 else 0.0
        y_hi = max_v + span * 0.18 if max_v > 0 or min_v == 0 else span * 0.08
        ax.set_ylim(y_lo, y_hi)
        if min_v < 0:
            ax.axhline(0, color="#94A3B8", linewidth=1.0)
        ax.yaxis.grid(True, linestyle="--", alpha=0.35, color="#CBD5E1")
        ax.set_axisbelow(True)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        for tick in ax.get_yticklabels():
            tick.set_fontproperties(fp_small)
            tick.set_color("#64748B")
        if len(labels) <= 15:
            for bar, val in zip(bars, values):
                if val < 0:
                    ax.text(
                        bar.get_x() + bar.get_width() / 2.0,
                        val - span * 0.025,
                        _format_num(val),
                        ha="center",
                        va="top",
                        fontproperties=fp_small,
                        color="#0F172A",
                    )
                else:
                    ax.text(
                        bar.get_x() + bar.get_width() / 2.0,
                        val + span * 0.02,
                        _format_num(val),
                        ha="center",
                        va="bottom",
                        fontproperties=fp_small,
                        color="#0F172A",
                    )
        ax.set_title(title, loc="left", pad=12, fontproperties=fp_title, color="#0F172A")
        fig.tight_layout()

    elif chart_type == "stacked_bar" and points and grouping.get("series"):
        fig = Figure(figsize=(7.6, 4.5), dpi=dpi, facecolor="white")
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        periods = [_sanitize_xml_text(p.get("period") or "") for p in points]
        x_pos = list(range(len(periods)))
        pos_bottom = [0.0] * len(periods)
        neg_bottom = [0.0] * len(periods)
        for idx, ser in enumerate(grouping["series"]):
            counts = [float(v or 0) for v in ser.get("counts") or []]
            if len(counts) != len(periods):
                continue
            bottoms = [pos_bottom[i] if counts[i] >= 0 else neg_bottom[i] for i in range(len(periods))]
            ax.bar(
                x_pos,
                counts,
                bottom=bottoms,
                width=0.6,
                label=_truncate_label(ser.get("label"), 12),
                color=_PALETTE[idx % len(_PALETTE)],
            )
            for i, c in enumerate(counts):
                if c >= 0:
                    pos_bottom[i] += c
                else:
                    neg_bottom[i] += c
        if any(v < 0 for v in neg_bottom):
            ax.axhline(0, color="#94A3B8", linewidth=1.0)
        step = max(1, len(periods) // 10)
        ax.set_xticks(x_pos[::step])
        ax.set_xticklabels(periods[::step], fontproperties=fp_small, rotation=25, ha="right", color="#1E293B")
        ax.yaxis.grid(True, linestyle="--", alpha=0.35, color="#CBD5E1")
        ax.set_axisbelow(True)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        for tick in ax.get_yticklabels():
            tick.set_fontproperties(fp_small)
            tick.set_color("#64748B")
        ax.legend(frameon=False, prop=fp_small, ncol=min(4, len(grouping["series"])), loc="upper right")
        ax.set_title(title, loc="left", pad=12, fontproperties=fp_title, color="#0F172A")
        fig.tight_layout()

    else:
        fig = Figure(figsize=(7.6, 4.2), dpi=dpi, facecolor="white")
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        periods = [_sanitize_xml_text(p.get("period") or "") for p in points]
        x_pos = list(range(len(periods)))
        series_list = grouping.get("series") or []
        if series_list:
            for idx, ser in enumerate(series_list):
                counts = [float(v) if v is not None else float("nan") for v in ser.get("counts") or []]
                if len(counts) != len(periods):
                    continue
                ax.plot(
                    x_pos,
                    counts,
                    marker="o",
                    markersize=4,
                    linewidth=2.0,
                    label=_truncate_label(ser.get("label"), 12),
                    color=_PALETTE[idx % len(_PALETTE)],
                )
            ax.legend(frameon=False, prop=fp_small, ncol=min(4, len(series_list)), loc="upper right")
        else:
            vals = [float(p.get("count", 0) or 0) for p in points]
            ax.plot(x_pos, vals, marker="o", markersize=4.5, linewidth=2.2, color="#2563EB")
            if vals and min(vals) >= 0:
                ax.fill_between(x_pos, vals, alpha=0.10, color="#2563EB")
            if vals and len(vals) <= 14:
                span = max(abs(max(vals) - min(vals)), max(abs(max(vals)), 1.0))
                for xi, yi in zip(x_pos, vals):
                    ax.text(xi, yi + span * 0.03, _format_num(yi), ha="center", va="bottom", fontproperties=fp_small, color="#1E293B")
        if periods:
            step = max(1, len(periods) // 10)
            ax.set_xticks(x_pos[::step])
            ax.set_xticklabels(periods[::step], fontproperties=fp_small, rotation=25, ha="right", color="#1E293B")
        ax.yaxis.grid(True, linestyle="--", alpha=0.35, color="#CBD5E1")
        ax.set_axisbelow(True)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        for tick in ax.get_yticklabels():
            tick.set_fontproperties(fp_small)
            tick.set_color("#64748B")
        ax.set_title(title, loc="left", pad=12, fontproperties=fp_title, color="#0F172A")
        fig.tight_layout()

    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, facecolor="white")
    return buf.getvalue()


def _set_cell_shading(cell: Any, fill_hex: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def _apply_east_asia_font(run: Any, font_name: str = "Microsoft YaHei") -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run.font.name = font_name
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:eastAsia"), font_name)


def _format_coverage_line(coverage: dict[str, Any]) -> str:
    status = str(coverage.get("status") or "unknown")
    pages = coverage.get("capturedPages")
    rows = coverage.get("capturedRows")
    expected = coverage.get("expectedRows")
    reason = _sanitize_xml_text(coverage.get("reason") or "")
    if status == "complete":
        extra = f"（共 {pages} 页，{rows} 条记录）" if pages and rows is not None else ""
        return f"数据覆盖口径：来源查询范围内已核对{extra}。"
    if status == "partial":
        exp_text = f" / 预期总计 {expected} 条" if isinstance(expected, int) else ""
        reason_text = f"（{reason}）" if reason else ""
        return f"数据覆盖口径：部分覆盖（已采 {pages or 1} 页，{rows or 0} 条{exp_text}）{reason_text}。"
    if coverage.get("sourceKind") == "vision_extract":
        return "数据覆盖口径：来自页面视觉识别，建议结合原系统页面核对关键数字。"
    return f"数据覆盖口径：已纳入 {rows or 0} 条记录，无法确认覆盖本次业务要求的完整范围。"


def _sanitize_docx_filename(raw_name: str | None, fallback_title: str) -> str:
    base = _sanitize_xml_text(raw_name or fallback_title or "工作台统计分析报告").strip()
    if base.lower().endswith(".docx"):
        base = base[:-5]
    base = _SAFE_FILENAME_RE.sub("_", base).strip(" ._")
    if not base:
        base = "工作台统计分析报告"
    if base.upper() in _WIN_RESERVED_NAMES:
        base = f"report_{base}"
    return f"{base[:80]}.docx"


def _add_styled_table(
    doc: Any,
    headers: list[str],
    rows_data: list[list[str]],
    *,
    right_align_cols: set[int] | None = None,
    has_total_row: bool = False,
) -> None:
    if not headers:
        return
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor

    right_cols = right_align_cols or set()
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    header_cells = table.rows[0].cells
    for idx, text in enumerate(headers):
        _set_cell_shading(header_cells[idx], "1E3A5F")
        p = header_cells[idx].paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if idx in right_cols else WD_ALIGN_PARAGRAPH.LEFT
        run = p.add_run(_sanitize_xml_text(text)[:80])
        run.bold = True
        run.font.size = Pt(9.5)
        run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        _apply_east_asia_font(run)

    for row_idx, row_vals in enumerate(rows_data):
        cells = table.add_row().cells
        is_total = has_total_row and row_idx == len(rows_data) - 1
        bg = "E2E8F0" if is_total else ("F8FAFC" if row_idx % 2 == 1 else None)
        for col_idx, val_text in enumerate(row_vals):
            if bg:
                _set_cell_shading(cells[col_idx], bg)
            p = cells[col_idx].paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if col_idx in right_cols else WD_ALIGN_PARAGRAPH.LEFT
            clean_cell = _sanitize_xml_text(val_text)
            if len(clean_cell) > _MAX_TABLE_CELL_CHARS:
                clean_cell = clean_cell[: _MAX_TABLE_CELL_CHARS - 1] + "…"
            run = p.add_run(clean_cell)
            run.bold = is_total
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)
            _apply_east_asia_font(run)


def _extract_table_for_dataset(
    metadata: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    max_table_rows: int = 200,
    field_labels: dict[str, str] | None = None,
) -> tuple[list[str], list[list[str]], set[int], bool, int]:
    """Build clean printable table headers, rows, right-aligned cols, has_total, and omitted_col_count."""
    labels_map = field_labels or {}
    if metadata.get("source_kind") == "aggregation":
        details = metadata["aggregation"]
        metric = str(details.get("metric") or "count")
        value_col = details.get("value_column")
        value_label = labels_map.get(str(value_col or ""), str(value_col or ""))
        metric_labels = {"count": "记录数", "sum": "合计", "avg": "均值", "min": "最小值", "max": "最大值", "ratio": "比率 (%)"}
        fields: list[tuple[str, str, bool]] = []
        if details.get("unit"):
            fields.append(("period", "时间段", False))
        if details.get("group_column"):
            grp_raw = str(details["group_column"])
            fields.append(("group", labels_map.get(grp_raw, grp_raw), False))
        if metric == "count":
            fields.append(("count", "记录数", True))
        else:
            fields.append(("value", f"{value_label}({metric_labels.get(metric, metric)})", True))
            fields.append(("count", "样本数", True))
        if metric == "ratio":
            fields.extend([("numerator", "分子", True), ("denominator", "分母", True)])
        has_pct = any(r.get("percent") is not None for r in rows)
        pct_decimals = resolve_metadata_percent_decimals(metadata)
        if has_pct:
            fields.append(("percent", "占比", True))

        headers = [label for _, label, _ in fields]
        right_cols = {idx for idx, (_, _, is_num) in enumerate(fields) if is_num}
        display_rows = (
            sorted(
                rows,
                key=lambda r: (r.get("value", 0) is None, -Fraction(as_decimal(r.get("value", r.get("count"))) or 0),
                               str(r.get("group") or r.get("period") or "")),
            )
            if not details.get("unit")
            else list(rows)
        )
        table_rows: list[list[str]] = []
        for r in display_rows[:max_table_rows]:
            line: list[str] = []
            for key, _, is_num in fields:
                val = r.get(key)
                if key == "percent" and val is not None:
                    line.append(format_percent(val, pct_decimals))
                elif is_num:
                    line.append(_format_num(val))
                else:
                    line.append(_sanitize_xml_text(val) if val is not None and str(val).strip() else "未填写")
            table_rows.append(line)
        has_total = False
        if metric in {"count", "sum"} and len(display_rows) > 1 and not details.get("unit"):
            evidence = metadata.get("derivation") or {}
            total_val = evidence["total"] if "total" in evidence else numeric_result(
                sum(Fraction(as_decimal(r.get("value", r.get("count"))) or 0) for r in display_rows)
            )
            total_cnt = sum(int(r.get("count", 0) or 0) for r in display_rows)
            total_line: list[str] = []
            for idx, (key, _, _) in enumerate(fields):
                if idx == 0:
                    total_line.append("合计")
                elif key == "count":
                    total_line.append(_format_num(total_cnt))
                elif key == "value":
                    total_line.append(_format_num(total_val))
                elif key == "percent":
                    total_line.append(total_percent_label(pct_decimals))
                else:
                    total_line.append("")
            table_rows.append(total_line)
            has_total = True
        return headers, table_rows, right_cols, has_total, 0

    # General SQL query dataset table: omit _raw_json and cap printable columns to avoid OOXML corruption.
    all_cols = [k for k in dict.fromkeys(k for r in rows[:50] for k in r.keys()) if k.casefold() != "_raw_json"]
    if not all_cols:
        return ["说明"], [["无数据"]], set(), False, 0
    cols = all_cols[:_MAX_SQL_TABLE_COLUMNS]
    omitted_cols = max(0, len(all_cols) - len(cols))
    right_cols = set()
    for idx, col in enumerate(cols):
        sample_vals = [r.get(col) for r in rows[:20] if r.get(col) is not None]
        if sample_vals and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in sample_vals):
            right_cols.add(idx)
    table_rows = []
    for r in rows[:max_table_rows]:
        line = []
        for idx, col in enumerate(cols):
            val = r.get(col)
            if val is None or (isinstance(val, str) and not val.strip()):
                line.append("未填写")
            elif idx in right_cols:
                line.append(_format_num(val))
            else:
                line.append(_sanitize_xml_text(val))
        table_rows.append(line)
    return cols, table_rows, right_cols, False, omitted_cols


@desktop_job
def generate_word_report(
    session_dir: Path,
    *,
    title: str,
    sections: list[dict[str, Any]],
    summary_points: list[str] | None = None,
    filename: str | None = None,
    overview_dataset_id: str | None = None,
    field_labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Generate a multi-section executive Word (.docx) report with embedded high-DPI charts and tables."""
    from docx import Document
    from docx.shared import Inches, Pt, RGBColor

    labels_map = {
        str(k).strip(): str(v).strip()
        for k, v in (field_labels or {}).items()
        if isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
    }
    clean_title = _sanitize_xml_text(title or "").strip()[:120]
    if not clean_title:
        raise WorkbenchError(400, "REPORT_TITLE_REQUIRED", "请提供 Word 报告标题")
    if not isinstance(sections, list) or not 1 <= len(sections) <= 10:
        raise WorkbenchError(400, "INVALID_REPORT_SECTIONS", "请提供 1 至 10 个统计章节（sections）")

    # Pre-validate and prepare all sections before writing to disk.
    prepared_sections: list[dict[str, Any]] = []
    charts_embedded = 0
    for idx, sec in enumerate(sections):
        if not isinstance(sec, dict) or not isinstance(sec.get("dataset_id"), str) or not sec["dataset_id"].strip():
            raise WorkbenchError(400, "INVALID_REPORT_SECTION", f"第 {idx + 1} 个章节缺少有效的 dataset_id")
        ds_id = sec["dataset_id"].strip()
        metadata, rows = load_dataset(session_dir, ds_id)
        if metadata.get("source_kind") not in {"aggregation", "sql_query"}:
            raise WorkbenchError(
                400,
                "AGGREGATION_REQUIRED",
                f"章节 '{ds_id}' 不是统计或 SQL 汇总数据集，请先统计后再生成报告",
            )
        evidence = read_calculation(session_dir, metadata, rows)
        chart_type = str(sec.get("chart_type") or "auto").strip().lower()
        top_n = sec.get("top_n", 12)
        if type(top_n) is not int or not 2 <= top_n <= 20:
            top_n = 12
        chart_spec: dict[str, Any] | None = None
        chart_png: bytes | None = None
        if chart_type != "none":
            try:
                chart_spec = build_chart_spec(
                    session_dir, ds_id, chart_type=chart_type, top_n=top_n,
                    label_column=sec.get("label_column"), value_column=sec.get("value_column"),
                    period_column=sec.get("period_column"),
                )
            except WorkbenchError as exc:
                if chart_type != "auto" or exc.code not in {"CHART_DIMENSION_REQUIRED", "CHART_VALUES_REQUIRE_TABLE", "EMPTY_DATASET"}:
                    raise
            if chart_spec:
                if labels_map and metadata.get("source_kind") == "aggregation":
                    agg = metadata.get("aggregation") or {}
                    grp_raw = str(agg.get("group_column") or "")
                    val_raw = str(agg.get("value_column") or "")
                    grp_cn = labels_map.get(grp_raw, grp_raw)
                    val_cn = labels_map.get(val_raw, val_raw)
                    if grp_cn and val_cn:
                        chart_spec["title"] = f"按「{grp_cn}」统计「{val_cn}」"
                    elif grp_cn:
                        chart_spec["title"] = f"按「{grp_cn}」分布统计"
                chart_png = render_chart_spec_to_png(chart_spec)
                charts_embedded += 1
        coverage = _extract_source_coverage(session_dir, metadata)
        prepared_sections.append(
            {
                "dataset_id": ds_id,
                "metadata": metadata,
                "rows": rows,
                "heading": _sanitize_xml_text(sec.get("heading") or metadata["name"]).strip()[:120],
                "narrative": _sanitize_xml_text(sec.get("narrative") or "").strip()[:1200],
                "include_table": bool(sec.get("include_table", True)),
                "chart_spec": chart_spec,
                "chart_png": chart_png,
                "coverage": coverage,
                "evidence": evidence,
            },
        )

    verified = all((sec["evidence"] or {}).get("status") == "verified" for sec in prepared_sections)
    inputs = {tuple(sec["metadata"].get("input_dataset_ids") or []) for sec in prepared_sections}
    if overview_dataset_id and any(overview_dataset_id.strip() not in ids for ids in inputs):
        raise WorkbenchError(400, "REPORT_SCOPE_MISMATCH", "报告概览与章节的来源不一致")
    if verified:
        clean_title = "数据统计报告"
        summary_points = None
        for section in prepared_sections:
            definition = section["evidence"]["definition"]
            section["heading"] = " · ".join(
                _sanitize_xml_text(definition[key]) for key in (
                    "metric", "value_column", "denominator_column", "group_column", "date_column",
                    "time_bucket", "from_date", "until_date",
                ) if definition.get(key)
            )
            section["narrative"] = ""
            section["include_table"] = True

    overview_meta: dict[str, Any] | None = None
    overview_coverage: dict[str, Any] | None = None
    if overview_dataset_id:
        overview_meta, _ = load_dataset(session_dir, str(overview_dataset_id).strip())
        overview_coverage = _extract_source_coverage(session_dir, overview_meta)
    elif len(inputs) == 1:
        first_meta = prepared_sections[0]["metadata"]
        if first_meta.get("input_dataset_ids"):
            try:
                overview_meta, _ = load_dataset(session_dir, first_meta["input_dataset_ids"][0])
                overview_coverage = _extract_source_coverage(session_dir, overview_meta)
            except WorkbenchError:
                overview_meta = None
        if overview_coverage is None:
            overview_coverage = prepared_sections[0]["coverage"]

    observed_exhausted = (
        not verified
        and bool(overview_meta and is_exhausted_observed_api_capture(overview_meta))
        and all((sec["evidence"] or {}).get("status") != "conflict" for sec in prepared_sections)
    )
    if observed_exhausted:
        if clean_title == "WorkPal":
            clean_title = "数据统计分析报告"
        metric_cn = {"count": "计数", "sum": "求和", "avg": "平均值", "min": "最小值", "max": "最大值", "ratio": "比率"}
        for section in prepared_sections:
            ev = section.get("evidence") or {}
            definition = ev.get("definition") if isinstance(ev.get("definition"), dict) else {}
            raw_heading = str(section.get("heading") or "")
            if definition and (
                re.fullmatch(r"Analysis\s+\d+", raw_heading)
                or any(raw_col and raw_col in raw_heading for raw_col in labels_map)
            ):
                m_label = metric_cn.get(str(definition.get("metric") or ""), str(definition.get("metric") or "统计"))
                grp_raw = str(definition.get("group_column") or "").strip()
                val_raw = str(definition.get("value_column") or "").strip()
                grp = labels_map.get(grp_raw, grp_raw)
                val = labels_map.get(val_raw, val_raw)
                if grp and val:
                    section["heading"] = _sanitize_xml_text(f"按「{grp}」统计「{val}」（{m_label}）")
                elif grp:
                    section["heading"] = _sanitize_xml_text(f"按「{grp}」分组统计（{m_label}）")
                elif val:
                    section["heading"] = _sanitize_xml_text(f"「{val}」汇总（{m_label}）")
                else:
                    section["heading"] = _sanitize_xml_text(f"全部记录汇总（{m_label}）")

    doc = Document()
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Microsoft YaHei"
    normal_style.font.size = Pt(10.5)

    # Title
    title_p = doc.add_heading(clean_title, level=0)
    for run in title_p.runs:
        run.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)
        _apply_east_asia_font(run)

    # Metadata & provenance banner
    meta_lines = [f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"]
    if overview_meta:
        if observed_exhausted:
            src_title = _sanitize_xml_text(str(overview_meta.get("name") or "").strip())
            if src_title:
                meta_lines.append(f"数据来源：{src_title}")
        else:
            meta_lines.append(
                _sanitize_xml_text(
                    f"源数据集（{overview_meta['dataset_id']}，共 {overview_meta['total_records']} 条记录）",
                ),
            )
        if overview_meta.get("source_url"):
            meta_lines.append(_sanitize_xml_text(f"来源页面：{overview_meta['source_url']}"))
    if verified:
        if overview_coverage:
            meta_lines.append(_format_coverage_line(overview_coverage))
        meta_lines.append("核验状态：已核验计算（通过源系统快照核验与本地确定性复算）")
    elif observed_exhausted and overview_meta:
        pages = int(overview_meta.get("pages_fetched") or 1)
        rows = int(overview_meta.get("total_records") or 0)
        meta_lines.append(
            f"数据获取方式：基于业务页面实时接口自动翻页采集（共 {pages} 页、{rows:,} 条记录），由本地统计引擎计算生成。",
        )
        meta_lines.append(
            "复核提示：未包含源系统导出签名，若采集期间页面数据有新增或修改可能存在轻微差异；正式上报前建议与系统导出核对。",
        )
    else:
        if overview_coverage:
            meta_lines.append(_format_coverage_line(overview_coverage))
        meta_lines.append("核验状态：证据不足 · 仅供复核（请对照业务系统确认）")
    meta_p = doc.add_paragraph()
    meta_run = meta_p.add_run("\n".join(meta_lines))
    meta_run.font.size = Pt(9.5)
    meta_run.font.color.rgb = RGBColor(0x47, 0x55, 0x69)
    _apply_east_asia_font(meta_run)

    # Executive summary bullets
    raw_points = [summary_points] if isinstance(summary_points, str) else list(summary_points or [])
    clean_points = [_sanitize_xml_text(pt).strip()[:400] for pt in raw_points if str(pt or "").strip()]
    if clean_points:
        sum_h = doc.add_heading("核心结论摘要", level=1)
        for run in sum_h.runs:
            run.font.color.rgb = RGBColor(0x1E, 0x3A, 0x5F)
            _apply_east_asia_font(run)
        for pt in clean_points[:12]:
            bp = doc.add_paragraph(style="List Bullet")
            run = bp.add_run(pt)
            run.font.size = Pt(10.5)
            _apply_east_asia_font(run)

    # Sections
    for idx, sec in enumerate(prepared_sections):
        prefix = f"{_CN_NUMERALS[idx]}、" if idx < len(_CN_NUMERALS) else f"{idx + 1}. "
        h = doc.add_heading(f"{prefix}{sec['heading']}", level=1)
        for run in h.runs:
            run.font.color.rgb = RGBColor(0x1E, 0x3A, 0x5F)
            _apply_east_asia_font(run)

        if sec["narrative"]:
            np = doc.add_paragraph()
            nr = np.add_run(sec["narrative"])
            nr.font.size = Pt(10.5)
            _apply_east_asia_font(nr)

        evidence = sec["evidence"]
        if observed_exhausted and evidence:
            total_in = int(evidence.get("included_rows") or 0)
            grp_count = len(sec["rows"])
            definition = evidence.get("definition") if isinstance(evidence.get("definition"), dict) else {}
            is_grouped_sec = bool(definition.get("group_column") or definition.get("time_bucket"))
            scope_line = (
                f"统计范围：覆盖全部已采集的 {total_in:,} 条记录，共分为 {grp_count} 项。"
                if is_grouped_sec
                else f"统计范围：覆盖全部已采集的 {total_in:,} 条记录。"
            )
            cap_p = doc.add_paragraph()
            cap_r = cap_p.add_run(scope_line)
            cap_r.font.size = Pt(9.5)
            cap_r.font.color.rgb = RGBColor(0x47, 0x55, 0x69)
            _apply_east_asia_font(cap_r)
            unit_suffix = f" {evidence['measure_unit']}" if evidence.get("measure_unit") else ""
            sum_p = doc.add_paragraph()
            sum_r = sum_p.add_run(f"统计汇总：{_format_num(evidence['total'])}{unit_suffix}（纳入 {total_in:,} 条有效记录）")
            sum_r.font.size = Pt(10)
            sum_r.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)
            _apply_east_asia_font(sum_r)
            if "denominator" in evidence:
                doc.add_paragraph(f"分子 {_format_num(evidence['numerator'])} / 分母 {_format_num(evidence['denominator'])}")
        else:
            cap_p = doc.add_paragraph()
            cap_r = cap_p.add_run(
                f"统计数据集：{sec['dataset_id']}（共 {len(sec['rows'])} 项明细） · {_format_coverage_line(sec['coverage'])}",
            )
            cap_r.font.size = Pt(9)
            cap_r.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)
            _apply_east_asia_font(cap_r)
            if evidence:
                doc.add_paragraph(
                    f"核验值：{_format_num(evidence['total'])} {evidence['measure_unit'] or ''} · "
                    f"纳入 {evidence['included_rows']} 条 · 来源摘要 {evidence['input_digests'][0] or '未记录'}",
                )
                if "denominator" in evidence:
                    doc.add_paragraph(f"分子 {_format_num(evidence['numerator'])} / 分母 {_format_num(evidence['denominator'])}")
                if sec["chart_spec"] is None and sec["include_table"]:
                    doc.add_paragraph("请在核验表格中查看精确数值。")

        if sec["chart_png"]:
            img_p = doc.add_paragraph()
            img_run = img_p.add_run()
            img_run.add_picture(BytesIO(sec["chart_png"]), width=Inches(6.0))

        if sec["include_table"]:
            headers, table_rows, right_cols, has_total, omitted_cols = _extract_table_for_dataset(
                sec["metadata"],
                sec["rows"],
                field_labels=labels_map,
            )
            _add_styled_table(doc, headers, table_rows, right_align_cols=right_cols, has_total_row=has_total)
            notes: list[str] = []
            if len(sec["rows"]) > 200:
                notes.append(f"该维度共有 {len(sec['rows'])} 项，上表展示前 200 项")
            if omitted_cols > 0:
                notes.append(f"原结果另有 {omitted_cols} 列未在 Word 宽表中展开")
            if notes:
                trunc_p = doc.add_paragraph()
                trunc_r = trunc_p.add_run("注：" + "；".join(notes) + "。")
                trunc_r.font.size = Pt(8.5)
                trunc_r.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)
                _apply_east_asia_font(trunc_r)

    if observed_exhausted and overview_meta:
        app_h = doc.add_heading("附录：数据溯源与复核信息", level=2)
        for run in app_h.runs:
            run.font.color.rgb = RGBColor(0x47, 0x55, 0x69)
            _apply_east_asia_font(run)
        short_digest = str(overview_meta.get("records_sha256") or "")[:12] or "未记录"
        app_lines = [
            f"源数据集：{overview_meta['dataset_id']}（共 {int(overview_meta.get('pages_fetched') or 1)} 页，{int(overview_meta.get('total_records') or 0):,} 条记录）",
            f"内容指纹：{short_digest}（用于复核原始采集快照一致性）",
        ]
        if overview_meta.get("source_url"):
            app_lines.append(_sanitize_xml_text(f"数据来源：{overview_meta['source_url']}"))
        app_p = doc.add_paragraph()
        app_r = app_p.add_run("\n".join(app_lines))
        app_r.font.size = Pt(8.5)
        app_r.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)
        _apply_east_asia_font(app_r)

    report_id = f"rpt_{uuid4().hex[:10]}"
    folder = session_dir.resolve() / "outputs" / "reports" / report_id
    if folder.resolve() != folder:
        raise WorkbenchError(403, "INVALID_OUTPUT_PATH", "工作台交付文件路径无效")
    folder.mkdir(parents=True, exist_ok=True)
    safe_filename = _sanitize_docx_filename(filename, clean_title)
    output = folder / safe_filename

    with TemporaryDirectory(prefix=".pending-", dir=folder) as temp_dir:
        staged = Path(temp_dir) / safe_filename
        expected_tables = [[tuple(cell.text for cell in row.cells) for row in tab.rows] for tab in doc.tables]
        expected_paragraphs = [paragraph.text for paragraph in doc.paragraphs]
        doc.save(staged)
        check_export(0, 0, staged.stat().st_size)
        with ZipFile(staged) as archive:
            names = archive.namelist()
            if "word/document.xml" not in names or archive.testzip() is not None:
                raise WorkbenchError(500, "INVALID_REPORT", "Word 报告文件校验失败")
            media = {sha256(archive.read(name)).digest() for name in names if name.startswith("word/media/")}
            if media != {sha256(sec["chart_png"]).digest() for sec in prepared_sections if sec["chart_png"]}:
                raise WorkbenchError(500, "INVALID_REPORT", "Word 报告图表嵌入校验失败")
        checked = Document(staged)
        from docx.oxml.ns import qn

        actual_images = [
            sha256(checked.part.related_parts[shape._inline.graphic.graphicData.pic.blipFill.blip.get(qn("r:embed"))].blob).digest()
            for shape in checked.inline_shapes
        ]
        expected_images = [sha256(sec["chart_png"]).digest() for sec in prepared_sections if sec["chart_png"]]
        if (
            [paragraph.text for paragraph in checked.paragraphs] != expected_paragraphs
            or [[tuple(cell.text for cell in row.cells) for row in tab.rows] for tab in checked.tables] != expected_tables
            or actual_images != expected_images
        ):
            raise WorkbenchError(500, "INVALID_REPORT", "Word 回读内容、表格或图表链接与核验结果不一致")
        check_storage_growth(session_dir, 0)
        before_publish()
        staged.replace(output)

    return {
        "file_path": str(output),
        "filename": safe_filename,
        "size_bytes": int(output.stat().st_size),
        "sections_count": len(prepared_sections),
        "charts_embedded": charts_embedded,
        "embedded_dataset_ids": [sec["dataset_id"] for sec in prepared_sections if sec["chart_png"]],
        "verification": "verified" if verified else "unverified",
        "chart_types": [
            sec["chart_spec"]["chartType"] if sec["chart_spec"] else "none"
            for sec in prepared_sections
        ],
    }
