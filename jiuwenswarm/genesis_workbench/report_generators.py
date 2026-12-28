"""Executive PowerPoint (.pptx) and multi-sheet Excel (.xlsx) report generators for Workbench."""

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

from .analysis import build_chart_spec, read_calculation
from .batch_store import before_publish, check_export, desktop_job
from .datasets import is_exhausted_observed_api_capture, load_dataset
from .errors import WorkbenchError
from .measurement import as_decimal, format_percent, resolve_metadata_percent_decimals
from .session_storage import check_storage_growth
from .word_report import (
    _CN_NUMERALS,
    _SAFE_FILENAME_RE,
    _WIN_RESERVED_NAMES,
    _extract_table_for_dataset,
    _format_num,
    _resolve_cjk_font,
    _sanitize_xml_text,
    render_chart_spec_to_png,
)

_EXCEL_SHEET_ILLEGAL_RE = re.compile(r"[\[\]:*?/\\]+")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_METRIC_CN = {
    "count": "计数",
    "sum": "求和",
    "avg": "平均值",
    "min": "最小值",
    "max": "最大值",
    "ratio": "比率",
}


def _safe_report_filename(raw_name: str | None, fallback_title: str, ext: str) -> str:
    base = (raw_name or "").strip()
    if not base:
        base = fallback_title.strip() or "数据统计分析报告"
    if base.lower().endswith(ext):
        base = base[: -len(ext)]
    base = _SAFE_FILENAME_RE.sub("_", base).strip(" ._")
    if not base or base.upper() in _WIN_RESERVED_NAMES:
        base = "数据统计分析报告"
    return f"{base[:72]}{ext}"


def _safe_excel_cell(val: Any, *, numeric: bool = False) -> Any:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return val
    text = _sanitize_xml_text("" if val is None else val)
    if numeric and text:
        compact = text.replace(",", "").strip()
        if re.fullmatch(r"-?\d+", compact):
            return int(compact)
        if re.fullmatch(r"-?\d+\.\d+", compact):
            return float(compact)
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _safe_sheet_name(raw: str, used: set[str]) -> str:
    cleaned = _EXCEL_SHEET_ILLEGAL_RE.sub("_", _sanitize_xml_text(raw or "统计明细")).strip(" '")
    cleaned = cleaned[:31] or "统计明细"
    candidate = cleaned
    suffix = 2
    while candidate.casefold() in used:
        tag = f"_{suffix}"
        candidate = f"{cleaned[: 31 - len(tag)]}{tag}"
        suffix += 1
    used.add(candidate.casefold())
    return candidate


def _human_section_title(metadata: dict[str, Any], labels_map: dict[str, str], index: int) -> str:
    derivation = metadata.get("derivation") or {}
    defn = derivation.get("definition") or {}
    metric = str(defn.get("metric") or "count")
    metric_label = _METRIC_CN.get(metric, metric)
    grp_col = defn.get("group_column")
    val_col = defn.get("value_column")
    time_bucket = defn.get("time_bucket")
    grp_label = labels_map.get(str(grp_col), str(grp_col)) if grp_col else ""
    val_label = labels_map.get(str(val_col), str(val_col)) if val_col else ""
    if grp_label:
        return f"按「{grp_label}」分组统计（{metric_label}）"
    if time_bucket:
        return f"按时间维度趋势统计（{metric_label}）"
    if val_label:
        return f"「{val_label}」{metric_label}汇总"
    name = str(metadata.get("name") or "").strip()
    return name or f"统计维度 {index}"


def _prepare_sections(
    session_dir: Path,
    sections: list[dict[str, Any]],
    *,
    labels_map: dict[str, str],
    overview_dataset_id: str | None = None,
    allow_charts: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, bool, bool]:
    prepared: list[dict[str, Any]] = []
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
        chart_type = str(sec.get("chart_type") or "auto").strip().lower() if allow_charts else "none"
        top_n = sec.get("top_n", 10)
        if type(top_n) is not int or not 2 <= top_n <= 20:
            top_n = 10
        chart_spec: dict[str, Any] | None = None
        chart_png: bytes | None = None
        defn = (metadata.get("derivation") or {}).get("definition") or {}
        is_grouped = bool(defn.get("group_column") or defn.get("time_bucket"))
        if chart_type != "none" and is_grouped:
            try:
                chart_spec = build_chart_spec(
                    session_dir,
                    ds_id,
                    chart_type=chart_type,
                    top_n=top_n,
                    label_column=sec.get("label_column"),
                    value_column=sec.get("value_column"),
                    period_column=sec.get("period_column"),
                )
                chart_spec = {**chart_spec, "title": _human_section_title(metadata, labels_map, idx + 1)}
                chart_png = render_chart_spec_to_png(chart_spec, dpi=180)
            except WorkbenchError:
                chart_spec = None
                chart_png = None
        prepared.append({
            "dataset_id": ds_id,
            "metadata": metadata,
            "rows": rows,
            "evidence": evidence,
            "is_grouped": is_grouped,
            "heading": _human_section_title(metadata, labels_map, idx + 1),
            "chart_spec": chart_spec,
            "chart_png": chart_png,
        })

    overview_meta: dict[str, Any] | None = None
    if overview_dataset_id:
        overview_meta, _ = load_dataset(session_dir, overview_dataset_id)
    else:
        for sec in prepared:
            inputs = sec["metadata"].get("input_dataset_ids") or []
            if inputs and isinstance(inputs[0], str):
                try:
                    overview_meta, _ = load_dataset(session_dir, inputs[0])
                    break
                except WorkbenchError:
                    pass

    verified = all(
        sec["evidence"] is not None and sec["evidence"].get("status") == "verified"
        for sec in prepared
    )
    observed_exhausted = bool(
        not verified
        and overview_meta is not None
        and is_exhausted_observed_api_capture(overview_meta)
    )
    return prepared, overview_meta, verified, observed_exhausted


@desktop_job
def generate_ppt_report(
    session_dir: Path,
    *,
    title: str,
    sections: list[dict[str, Any]],
    filename: str | None = None,
    overview_dataset_id: str | None = None,
    field_labels: dict[str, str] | None = None,
    embed_charts: bool = True,
) -> dict[str, Any]:
    """Generate a clean 16:9 executive PowerPoint (.pptx) presentation from verified/observed datasets."""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    labels_map = {
        str(k).strip(): str(v).strip()
        for k, v in (field_labels or {}).items()
        if isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
    }
    clean_title = _sanitize_xml_text(title or "").strip()[:120]
    if not clean_title:
        clean_title = "数据统计分析汇报"
    if not isinstance(sections, list) or not 1 <= len(sections) <= 10:
        raise WorkbenchError(400, "INVALID_REPORT_SECTIONS", "请提供 1 至 10 个统计章节（sections）")

    prepared, overview_meta, verified, observed_exhausted = _prepare_sections(
        session_dir,
        sections,
        labels_map=labels_map,
        overview_dataset_id=overview_dataset_id,
        allow_charts=embed_charts,
    )

    cjk_font = _resolve_cjk_font()
    if cjk_font == "DejaVu Sans":
        cjk_font = "Microsoft YaHei"

    navy = RGBColor(0x1E, 0x3A, 0x8A)
    blue = RGBColor(0x25, 0x63, 0xEB)
    ink = RGBColor(0x0F, 0x17, 0x2A)
    muted = RGBColor(0x47, 0x55, 0x69)
    border_rgb = RGBColor(0xCB, 0xD5, 0xE1)
    card_bg = RGBColor(0xF8, 0xFA, 0xFC)
    white = RGBColor(0xFF, 0xFF, 0xFF)
    zebra_bg = RGBColor(0xF1, 0xF5, 0xF9)

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    def _style_run(run: Any, *, size: int, color: RGBColor, bold: bool = False) -> None:
        run.font.name = cjk_font
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = color

    def _add_header_bar(slide: Any, slide_title: str, subtitle: str = "") -> None:
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.12))
        bar.fill.solid()
        bar.fill.fore_color.rgb = blue
        bar.line.fill.background()

        tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.32), Inches(12.1), Inches(0.65))
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = _sanitize_xml_text(slide_title)
        _style_run(r, size=24, color=navy, bold=True)
        if subtitle:
            p2 = tf.add_paragraph()
            r2 = p2.add_run()
            r2.text = _sanitize_xml_text(subtitle)
            _style_run(r2, size=11, color=muted)

    # ── Slide 1: Executive Cover ──────────────────────────────────────────
    cover = prs.slides.add_slide(blank_layout)
    bg_band = cover.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(0.45), Inches(7.5))
    bg_band.fill.solid()
    bg_band.fill.fore_color.rgb = navy
    bg_band.line.fill.background()

    accent_line = cover.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.1), Inches(2.1), Inches(1.2), Inches(0.08))
    accent_line.fill.solid()
    accent_line.fill.fore_color.rgb = blue
    accent_line.line.fill.background()

    title_box = cover.shapes.add_textbox(Inches(1.1), Inches(2.4), Inches(11.2), Inches(1.4))
    tf_t = title_box.text_frame
    tf_t.word_wrap = True
    p_t = tf_t.paragraphs[0]
    r_t = p_t.add_run()
    r_t.text = clean_title
    _style_run(r_t, size=38, color=ink, bold=True)

    total_rows = int((overview_meta or {}).get("total_records") or 0)
    pages_fetched = int((overview_meta or {}).get("pages_fetched") or 1)
    scope_badge = (
        "已核验快照统计"
        if verified
        else "页面实时采集统计 · 正式上报前建议与系统导出核对"
        if observed_exhausted
        else "统计结果仅供复核"
    )
    meta_lines = [
        f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"数据规模：共纳入 {total_rows:,} 条记录（{pages_fetched} 页）" if total_rows > 0 else f"统计维度：共 {len(prepared)} 项指标",
        f"核验说明：{scope_badge}",
    ]
    sub_box = cover.shapes.add_textbox(Inches(1.1), Inches(4.1), Inches(10.8), Inches(1.8))
    tf_sub = sub_box.text_frame
    tf_sub.word_wrap = True
    for i, line in enumerate(meta_lines):
        p_s = tf_sub.paragraphs[0] if i == 0 else tf_sub.add_paragraph()
        p_s.space_after = Pt(8)
        r_s = p_s.add_run()
        r_s.text = _sanitize_xml_text(line)
        _style_run(r_s, size=15, color=muted)

    # ── Slide 2: KPI Overview & Highlights ────────────────────────────────
    overview_slide = prs.slides.add_slide(blank_layout)
    _add_header_bar(overview_slide, "核心指标概览", "以下数据均由程序基于已采集记录确定性计算生成")

    kpi_cards: list[tuple[str, str, str]] = []
    highlights: list[str] = []
    if total_rows > 0:
        kpi_cards.append(("全部记录数", f"{total_rows:,}", f"覆盖 {pages_fetched} 页实时采集记录"))
    for sec in prepared:
        ev = sec["evidence"] or {}
        if not sec["is_grouped"]:
            if not kpi_cards:
                kpi_cards.append((sec["heading"][:18], _format_num(ev.get("total")), f"纳入 {ev.get('included_rows', 0)} 条"))
            continue
        sorted_rows = sorted(
            sec["rows"],
            key=lambda r: (r.get("value", 0) is None, -Fraction(as_decimal(r.get("value", r.get("count"))) or 0)),
        )
        if sorted_rows:
            top = sorted_rows[0]
            top_name = _sanitize_xml_text(top.get("group") or top.get("period") or "未填写")
            top_val = _format_num(top.get("value", top.get("count")))
            pct_decimals = resolve_metadata_percent_decimals(sec["metadata"])
            pct = format_percent(top["percent"], pct_decimals) if top.get("percent") is not None else ""
            if len(kpi_cards) < 3:
                kpi_cards.append((sec["heading"].split("（", 1)[0][:18], f"{top_name[:12]}", f"最高项：{top_val}（{pct}）" if pct else f"最高项：{top_val}"))
            highlights.append(
                f"{sec['heading']}：共 {len(sorted_rows)} 个分类，占比最高为「{top_name}」（{top_val}{f'，占比 {pct}' if pct else ''}）。",
            )

    card_count = max(1, min(3, len(kpi_cards)))
    card_w = (12.1 - 0.35 * (card_count - 1)) / card_count
    for idx, (c_label, c_val, c_sub) in enumerate(kpi_cards[:3]):
        left = 0.6 + idx * (card_w + 0.35)
        card = overview_slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(left), Inches(1.35), Inches(card_w), Inches(1.85))
        card.fill.solid()
        card.fill.fore_color.rgb = card_bg
        card.line.color.rgb = border_rgb
        card.line.width = Pt(1)

        tb = overview_slide.shapes.add_textbox(Inches(left + 0.25), Inches(1.52), Inches(card_w - 0.5), Inches(1.55))
        tf = tb.text_frame
        tf.word_wrap = True
        p1 = tf.paragraphs[0]
        r1 = p1.add_run()
        r1.text = _sanitize_xml_text(c_label)
        _style_run(r1, size=13, color=muted, bold=True)

        p2 = tf.add_paragraph()
        p2.space_before = Pt(8)
        r2 = p2.add_run()
        r2.text = _sanitize_xml_text(c_val)
        _style_run(r2, size=28, color=navy, bold=True)

        p3 = tf.add_paragraph()
        p3.space_before = Pt(6)
        r3 = p3.add_run()
        r3.text = _sanitize_xml_text(c_sub)
        _style_run(r3, size=11, color=muted)

    bullet_box = overview_slide.shapes.add_textbox(Inches(0.6), Inches(3.6), Inches(12.1), Inches(3.2))
    tf_b = bullet_box.text_frame
    tf_b.word_wrap = True
    p_bh = tf_b.paragraphs[0]
    r_bh = p_bh.add_run()
    r_bh.text = "关键统计结论"
    _style_run(r_bh, size=16, color=ink, bold=True)
    for line in highlights or [f"本次共完成 {len(prepared)} 项统计分析，详见后续分页图表与明细表。"]:
        pb = tf_b.add_paragraph()
        pb.space_before = Pt(10)
        rb = pb.add_run()
        rb.text = "• " + _sanitize_xml_text(line)
        _style_run(rb, size=14, color=ink)

    # ── Slides 3..N: Dimension Breakdown Slides ───────────────────────────
    charts_embedded = 0
    embedded_png_digests: list[bytes] = []
    embedded_dataset_ids: list[str] = []
    dim_idx = 0
    for sec in prepared:
        if not sec["is_grouped"]:
            continue
        dim_idx += 1
        cn_no = _CN_NUMERALS[dim_idx - 1] if dim_idx <= len(_CN_NUMERALS) else str(dim_idx)
        slide = prs.slides.add_slide(blank_layout)
        ev = sec["evidence"] or {}
        sub = f"纳入 {ev.get('included_rows', len(sec['rows']))} 条记录 · 共 {len(sec['rows'])} 个分组"
        _add_header_bar(slide, f"{cn_no}、{sec['heading']}", sub)

        headers, table_rows, right_cols, has_total, _ = _extract_table_for_dataset(
            sec["metadata"],
            sec["rows"],
            field_labels=labels_map,
            max_table_rows=10,
        )
        # Keep total row if present, cap to 11 body+total rows so PPT table never overflows slide height.
        if len(table_rows) > 11:
            if has_total:
                table_rows = [*table_rows[:10], table_rows[-1]]
            else:
                table_rows = table_rows[:11]

        has_chart = bool(sec["chart_png"])
        if has_chart:
            charts_embedded += 1
            embedded_png_digests.append(sha256(sec["chart_png"]).digest())
            embedded_dataset_ids.append(sec["dataset_id"])
            slide.shapes.add_picture(BytesIO(sec["chart_png"]), Inches(0.55), Inches(1.3), width=Inches(6.3))
            tbl_left, tbl_width = Inches(7.1), Inches(5.65)
        else:
            tbl_left, tbl_width = Inches(0.6), Inches(12.1)

        n_rows = 1 + len(table_rows)
        n_cols = max(1, len(headers))
        tbl_height = Inches(min(5.2, 0.44 * n_rows))
        table_shape = slide.shapes.add_table(n_rows, n_cols, tbl_left, Inches(1.35), tbl_width, tbl_height)
        table = table_shape.table

        for col_idx, header in enumerate(headers):
            cell = table.cell(0, col_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = navy
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.RIGHT if col_idx in right_cols else PP_ALIGN.LEFT
            r = p.add_run()
            r.text = _sanitize_xml_text(header)
            _style_run(r, size=11, color=white, bold=True)

        for r_idx, row_vals in enumerate(table_rows, 1):
            is_tot = has_total and r_idx == len(table_rows)
            for col_idx, cell_val in enumerate(row_vals[:n_cols]):
                cell = table.cell(r_idx, col_idx)
                cell.fill.solid()
                cell.fill.fore_color.rgb = zebra_bg if (is_tot or r_idx % 2 == 0) else white
                p = cell.text_frame.paragraphs[0]
                p.alignment = PP_ALIGN.RIGHT if col_idx in right_cols else PP_ALIGN.LEFT
                r = p.add_run()
                r.text = _sanitize_xml_text(cell_val)[:48]
                _style_run(r, size=10, color=navy if is_tot else ink, bold=is_tot)

        if len(sec["rows"]) > 10:
            note_box = slide.shapes.add_textbox(tbl_left, Inches(6.75), tbl_width, Inches(0.4))
            p_n = note_box.text_frame.paragraphs[0]
            r_n = p_n.add_run()
            r_n.text = f"注：该维度共 {len(sec['rows'])} 项，PPT 展示前 10 项（完整明细可导出 Excel 查看）。"
            _style_run(r_n, size=9, color=muted)

    # ── Final Slide: Data Scope & Verification Summary ────────────────────
    tail = prs.slides.add_slide(blank_layout)
    _add_header_bar(tail, "数据口径与复核说明", "确保每一项数字均可溯源复核")
    tail_lines = [
        f"核验等级：{scope_badge}",
        f"统计指标数：{len(prepared)} 项",
    ]
    if overview_meta:
        short_digest = str(overview_meta.get("records_sha256") or "")[:12] or "未记录"
        tail_lines.append(
            f"源数据集：{overview_meta['dataset_id']}（共 {int(overview_meta.get('pages_fetched') or 1)} 页，"
            f"{int(overview_meta.get('total_records') or 0):,} 条记录，指纹 {short_digest}）",
        )
        if overview_meta.get("source_url"):
            tail_lines.append(f"采集接口：{overview_meta['source_url']}")
    tail_lines.append("提示：本汇报由 WorkPal 应用助理自动生成，正式汇报或对外流转前建议与源系统导出数据核对。")

    tail_box = tail.shapes.add_textbox(Inches(0.7), Inches(1.5), Inches(11.9), Inches(4.8))
    tf_tail = tail_box.text_frame
    tf_tail.word_wrap = True
    for i, line in enumerate(tail_lines):
        p = tf_tail.paragraphs[0] if i == 0 else tf_tail.add_paragraph()
        p.space_after = Pt(12)
        r = p.add_run()
        r.text = "• " + _sanitize_xml_text(line)
        _style_run(r, size=14, color=ink if i < 2 else muted)

    report_id = f"ppt_{uuid4().hex[:10]}"
    folder = session_dir.resolve() / "outputs" / "reports" / report_id
    if folder.resolve() != folder:
        raise WorkbenchError(403, "INVALID_OUTPUT_PATH", "工作台交付文件路径无效")
    folder.mkdir(parents=True, exist_ok=True)
    safe_filename = _safe_report_filename(filename, clean_title, ".pptx")
    output = folder / safe_filename

    with TemporaryDirectory(prefix=".pending-", dir=folder) as temp_dir:
        staged = Path(temp_dir) / safe_filename
        prs.save(staged)
        check_export(0, 0, staged.stat().st_size)
        with ZipFile(staged) as archive:
            names = archive.namelist()
            if "ppt/presentation.xml" not in names or archive.testzip() is not None:
                raise WorkbenchError(500, "INVALID_REPORT", "PPT 汇报文件结构校验失败")
            media = {sha256(archive.read(name)).digest() for name in names if name.startswith("ppt/media/")}
            if media != set(embedded_png_digests):
                raise WorkbenchError(500, "INVALID_REPORT", "PPT 汇报图表嵌入校验失败")
        checked = Presentation(staged)
        if len(checked.slides) != len(prs.slides):
            raise WorkbenchError(500, "INVALID_REPORT", "PPT 汇报回读页数不一致")
        check_storage_growth(session_dir, 0)
        before_publish()
        staged.replace(output)

    return {
        "file_path": str(output),
        "filename": safe_filename,
        "size_bytes": int(output.stat().st_size),
        "slides_count": len(prs.slides),
        "sections_count": len(prepared),
        "charts_embedded": charts_embedded,
        "embedded_dataset_ids": embedded_dataset_ids,
        "verification": "verified" if verified else "unverified",
    }


def _add_native_excel_chart(
    ws: Any,
    *,
    sec: dict[str, Any],
    headers: list[str],
    table_rows: list[list[Any]],
    right_cols: set[int],
    has_total: bool,
    hdr_row: int,
) -> bool:
    """Attach a native editable openpyxl chart to a grouped/time-series dimension sheet."""
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.chart.label import DataLabelList
    from openpyxl.utils import get_column_letter

    data_row_count = len(table_rows) - (1 if has_total else 0)
    if data_row_count < 1 or len(headers) < 2 or not right_cols:
        return False

    # Pick first non-numeric label column as category and first numeric column as primary metric.
    cat_cols = [idx for idx in range(len(headers)) if idx not in right_cols]
    if not cat_cols:
        return False
    cat_col_1 = cat_cols[0] + 1
    val_col_1 = min(right_cols) + 1
    if cat_col_1 == val_col_1:
        return False

    plot_rows = min(data_row_count, 20)
    first_data_row = hdr_row + 1
    last_data_row = hdr_row + plot_rows

    # Verify the target column actually holds numeric cell values (excluding bools).
    numeric_vals: list[float] = []
    for r_idx in range(first_data_row, last_data_row + 1):
        val = ws.cell(row=r_idx, column=val_col_1).value
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            numeric_vals.append(float(val))
    if not numeric_vals:
        return False

    agg = (sec.get("metadata") or {}).get("aggregation") or {}
    is_pure_time = bool(agg.get("unit")) and not bool(agg.get("group_column"))
    metric_kind = str(agg.get("metric") or "count")
    all_non_negative = all(v >= 0 for v in numeric_vals)
    has_positive = any(v > 0 for v in numeric_vals)
    y_title = _sanitize_xml_text(headers[val_col_1 - 1])[:60]
    x_title = _sanitize_xml_text(headers[cat_col_1 - 1])[:60]

    if is_pure_time and plot_rows >= 2:
        chart: Any = LineChart()
        chart.style = 10
        chart.y_axis.title = y_title
        chart.x_axis.title = x_title
        chart.legend = None
    elif (
        2 <= plot_rows <= 6
        and all_non_negative
        and has_positive
        and metric_kind not in {"avg", "min", "max", "ratio"}
    ):
        chart = PieChart()
        chart.style = 10
        chart.dataLabels = DataLabelList()
        chart.dataLabels.showVal = True
        chart.dataLabels.showPercent = True
    else:
        chart = BarChart()
        chart.type = "bar" if plot_rows > 8 else "col"
        chart.style = 10
        chart.y_axis.title = y_title
        chart.x_axis.title = x_title
        chart.legend = None

    chart.title = _sanitize_xml_text(sec.get("heading") or "统计图表")[:80]
    chart.width = 16
    chart.height = 10

    data_ref = Reference(ws, min_col=val_col_1, min_row=hdr_row, max_row=last_data_row)
    cats_ref = Reference(ws, min_col=cat_col_1, min_row=first_data_row, max_row=last_data_row)
    chart.add_data(data_ref, titles_from_data=True)
    chart.set_categories(cats_ref)

    anchor_col = get_column_letter(len(headers) + 2)
    ws.add_chart(chart, f"{anchor_col}{hdr_row}")
    return True


@desktop_job
def generate_multi_sheet_excel_report(
    session_dir: Path,
    *,
    title: str,
    dataset_ids: list[str],
    filename: str | None = None,
    overview_dataset_id: str | None = None,
    field_labels: dict[str, str] | None = None,
    embed_charts: bool = False,
) -> dict[str, Any]:
    """Generate a single clean multi-sheet Excel (.xlsx) workbook combining overview + all metric sheets."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    labels_map = {
        str(k).strip(): str(v).strip()
        for k, v in (field_labels or {}).items()
        if isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
    }
    clean_title = _sanitize_xml_text(title or "").strip()[:120] or "数据统计分析报表"
    clean_ids = [ds.strip() for ds in dataset_ids if isinstance(ds, str) and ds.strip()]
    if not clean_ids or len(clean_ids) > 12:
        raise WorkbenchError(400, "INVALID_REPORT_SECTIONS", "请提供 1 至 12 个统计数据集以生成 Excel 报表")

    sections = [{"dataset_id": ds_id, "chart_type": "none"} for ds_id in clean_ids]
    prepared, overview_meta, verified, observed_exhausted = _prepare_sections(
        session_dir,
        sections,
        labels_map=labels_map,
        overview_dataset_id=overview_dataset_id,
        allow_charts=False,
    )

    wb = Workbook()
    ws_overview = wb.active
    ws_overview.title = "统计总览"
    used_sheets = {"统计总览".casefold()}

    navy_fill = PatternFill("solid", fgColor="1E3A8A")
    sub_fill = PatternFill("solid", fgColor="EFF6FF")
    zebra_fill = PatternFill("solid", fgColor="F8FAFC")
    total_fill = PatternFill("solid", fgColor="E2E8F0")
    thin_side = Side(style="thin", color="CBD5E1")
    thin_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    title_font = Font(name="Microsoft YaHei", size=14, bold=True, color="1E3A8A")
    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    bold_font = Font(name="Microsoft YaHei", size=10, bold=True, color="0F172A")
    body_font = Font(name="Microsoft YaHei", size=10, color="0F172A")
    note_font = Font(name="Microsoft YaHei", size=9, color="475569")

    # ── Sheet 1: 统计总览 ─────────────────────────────────────────────────
    ws_overview["A1"] = _safe_excel_cell(clean_title)
    ws_overview["A1"].font = title_font
    scope_text = (
        "已核验快照统计"
        if verified
        else "页面实时采集统计 · 正式上报前建议与系统导出核对"
        if observed_exhausted
        else "统计结果仅供复核"
    )
    ws_overview["A2"] = _safe_excel_cell(f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}    核验说明：{scope_text}")
    ws_overview["A2"].font = note_font

    overview_headers = ["统计项", "核验/统计值", "纳入记录数", "明细工作表"]
    ws_overview.append([])
    header_row_idx = 4
    for col_idx, h in enumerate(overview_headers, 1):
        c = ws_overview.cell(row=header_row_idx, column=col_idx, value=_safe_excel_cell(h))
        c.fill = navy_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="center" if col_idx > 1 else "left", vertical="center")
        c.border = thin_border
    ws_overview.row_dimensions[header_row_idx].height = 24

    total_rows_written = 0
    sheet_entries: list[tuple[dict[str, Any], str]] = []
    for idx, sec in enumerate(prepared, 1):
        sheet_label = "-"
        if sec["is_grouped"] or len(sec["rows"]) > 1:
            raw_sheet = sec["heading"].split("（", 1)[0].replace("「", "").replace("」", "")
            sheet_label = _safe_sheet_name(raw_sheet, used_sheets)
            sheet_entries.append((sec, sheet_label))
        ev = sec["evidence"] or {}
        row_idx = header_row_idx + idx
        vals = [
            sec["heading"],
            ev.get("total", len(sec["rows"])),
            ev.get("included_rows", len(sec["rows"])),
            sheet_label,
        ]
        for col_idx, val in enumerate(vals, 1):
            c = ws_overview.cell(row=row_idx, column=col_idx, value=_safe_excel_cell(val, numeric=(col_idx in {2, 3})))
            c.font = bold_font if col_idx == 2 else body_font
            c.border = thin_border
            c.alignment = Alignment(horizontal="right" if col_idx in {2, 3} else "left", vertical="center")
            if idx % 2 == 0:
                c.fill = zebra_fill
        total_rows_written += 1

    if overview_meta:
        meta_start = header_row_idx + len(prepared) + 2
        short_digest = str(overview_meta.get("records_sha256") or "")[:12] or "未记录"
        ws_overview.cell(row=meta_start, column=1, value="数据溯源").font = bold_font
        ws_overview.cell(row=meta_start, column=1).fill = sub_fill
        ws_overview.cell(
            row=meta_start + 1,
            column=1,
            value=_safe_excel_cell(
                f"源数据集：{overview_meta['dataset_id']} · 共 {int(overview_meta.get('total_records') or 0):,} 条记录"
                f"（{int(overview_meta.get('pages_fetched') or 1)} 页） · 内容指纹：{short_digest}",
            ),
        ).font = note_font
        if overview_meta.get("source_url"):
            ws_overview.cell(
                row=meta_start + 2,
                column=1,
                value=_safe_excel_cell(f"数据接口：{overview_meta['source_url']}"),
            ).font = note_font

    ws_overview.freeze_panes = "A5"
    for col_idx, width in enumerate((34, 18, 16, 26), 1):
        ws_overview.column_dimensions[get_column_letter(col_idx)].width = width

    # ── Dimension Sheets ──────────────────────────────────────────────────
    embedded_dataset_ids: list[str] = []
    for sec, sheet_name in sheet_entries:
        ws = wb.create_sheet(title=sheet_name)
        ws["A1"] = _safe_excel_cell(sec["heading"])
        ws["A1"].font = title_font
        ev = sec["evidence"] or {}
        ws["A2"] = _safe_excel_cell(
            f"纳入记录数：{ev.get('included_rows', len(sec['rows']))} · 共 {len(sec['rows'])} 个分组 · {scope_text}",
        )
        ws["A2"].font = note_font

        headers, table_rows, right_cols, has_total, _ = _extract_table_for_dataset(
            sec["metadata"],
            sec["rows"],
            field_labels=labels_map,
            max_table_rows=10000,
        )
        hdr_row = 4
        col_widths = [max(14, len(str(h)) * 2 + 4) for h in headers]
        for col_idx, h in enumerate(headers, 1):
            c = ws.cell(row=hdr_row, column=col_idx, value=_safe_excel_cell(h))
            c.fill = navy_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="right" if (col_idx - 1) in right_cols else "left", vertical="center")
            c.border = thin_border
        ws.row_dimensions[hdr_row].height = 24

        for r_offset, row_vals in enumerate(table_rows, 1):
            row_idx = hdr_row + r_offset
            is_tot = has_total and r_offset == len(table_rows)
            for col_idx, raw_val in enumerate(row_vals[: len(headers)], 1):
                is_num_col = (col_idx - 1) in right_cols
                cell_val = _safe_excel_cell(raw_val, numeric=is_num_col)
                c = ws.cell(row=row_idx, column=col_idx, value=cell_val)
                if isinstance(cell_val, int) and not isinstance(cell_val, bool):
                    c.number_format = "#,##0"
                elif isinstance(cell_val, float):
                    c.number_format = "#,##0.00"
                c.font = bold_font if is_tot else body_font
                c.border = thin_border
                c.alignment = Alignment(horizontal="right" if is_num_col else "left", vertical="center")
                if is_tot:
                    c.fill = total_fill
                elif r_offset % 2 == 0:
                    c.fill = zebra_fill
                col_widths[col_idx - 1] = min(48, max(col_widths[col_idx - 1], len(str(raw_val)) * 2 + 4))
            total_rows_written += 1

        ws.freeze_panes = "A5"
        for col_idx, w in enumerate(col_widths, 1):
            ws.column_dimensions[get_column_letter(col_idx)].width = w

        if embed_charts and _add_native_excel_chart(
            ws,
            sec=sec,
            headers=headers,
            table_rows=table_rows,
            right_cols=right_cols,
            has_total=has_total,
            hdr_row=hdr_row,
        ):
            embedded_dataset_ids.append(sec["dataset_id"])

    report_id = f"xls_{uuid4().hex[:10]}"
    folder = session_dir.resolve() / "outputs" / "reports" / report_id
    if folder.resolve() != folder:
        raise WorkbenchError(403, "INVALID_OUTPUT_PATH", "工作台交付文件路径无效")
    folder.mkdir(parents=True, exist_ok=True)
    safe_filename = _safe_report_filename(filename, clean_title, ".xlsx")
    output = folder / safe_filename

    with TemporaryDirectory(prefix=".pending-", dir=folder) as temp_dir:
        staged = Path(temp_dir) / safe_filename
        wb.save(staged)
        check_export(total_rows_written, max(4, len(prepared)), staged.stat().st_size)
        with ZipFile(staged) as archive:
            if "xl/workbook.xml" not in archive.namelist() or archive.testzip() is not None:
                raise WorkbenchError(500, "INVALID_REPORT", "Excel 报表文件结构校验失败")
        check_storage_growth(session_dir, 0)
        before_publish()
        staged.replace(output)

    return {
        "file_path": str(output),
        "filename": safe_filename,
        "size_bytes": int(output.stat().st_size),
        "sheets_count": len(wb.sheetnames),
        "sheet_names": list(wb.sheetnames),
        "total_records": int((overview_meta or {}).get("total_records") or total_rows_written),
        "dataset_ids": clean_ids,
        "charts_embedded": len(embedded_dataset_ids),
        "embedded_dataset_ids": embedded_dataset_ids,
        "verification": "verified" if verified else "unverified",
    }
