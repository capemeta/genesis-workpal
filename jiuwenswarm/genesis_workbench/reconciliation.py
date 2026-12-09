"""Deterministic key reconciliation and office reports for a Workbench session."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook
from openpyxl.cell import Cell
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

from jiuwenswarm.genesis_workbench.datasets import load_dataset, save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_STATUSES = {
    "matched": "唯一匹配",
    "left_only": "仅左表",
    "right_only": "仅右表",
    "duplicate": "重复键",
    "invalid": "无效键",
}
REPORT_MIME_TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def _count_keys(records: list[dict[str, Any]], key: str, side: str) -> tuple[Counter[str], int]:
    if not key.strip() or (records and not any(key in row for row in records)):
        raise WorkbenchError(400, "JOIN_KEY_NOT_FOUND", f"{side}缺少指定的关联字段")
    counts: Counter[str] = Counter()
    invalid = 0
    for row in records:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            counts[value.strip()] += 1
        elif type(value) is int:
            counts[str(value)] += 1
        else:
            invalid += 1
    return counts, invalid


def _metrics(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = Counter(row["status"] for row in rows)
    metrics = {label: counts[status] for status, label in _STATUSES.items() if status != "invalid"}
    metrics["左表记录数"] = sum(row["left_rows"] for row in rows)
    metrics["右表记录数"] = sum(row["right_rows"] for row in rows)
    metrics["无效键记录数"] = sum(row["left_rows"] + row["right_rows"] for row in rows if row["status"] == "invalid")
    return metrics


def reconcile_datasets(
    session_dir: Path, left_id: str, right_id: str, left_key: str, right_key: str, name: str, cardinality: str,
) -> tuple[dict[str, Any], dict[str, int]]:
    """Compare keys and keep one row per distinct key, plus invalid-row counts."""
    if left_id == right_id:
        raise WorkbenchError(400, "SAME_INPUT_DATASET", "请选择两个不同的数据集")
    if cardinality not in {"one_to_one", "many_to_one"}:
        raise WorkbenchError(400, "INVALID_CARDINALITY", "请选择一对一或多对一核对")
    if not 0 < len(left_key) <= 120 or not 0 < len(right_key) <= 120:
        raise WorkbenchError(400, "INVALID_JOIN_KEY", "关联字段长度必须在 1 到 120 个字符之间")
    _, left = load_dataset(session_dir, left_id)
    _, right = load_dataset(session_dir, right_id)
    left_counts, invalid_left = _count_keys(left, left_key, "左表")
    right_counts, invalid_right = _count_keys(right, right_key, "右表")
    rows = []
    for key in sorted(left_counts.keys() | right_counts.keys()):
        left_rows, right_rows = left_counts[key], right_counts[key]
        if right_rows > 1 or (cardinality == "one_to_one" and left_rows > 1):
            status = "duplicate"
        elif left_rows and right_rows:
            status = "matched"
        else:
            status = "left_only" if left_rows else "right_only"
        rows.append({"key": key, "left_rows": left_rows, "right_rows": right_rows, "status": status})
    if invalid_left or invalid_right:
        rows.append({"key": "", "left_rows": invalid_left, "right_rows": invalid_right, "status": "invalid"})
    metadata, _, _ = save_dataset(
        session_dir,
        json.dumps(rows, ensure_ascii=False),
        name=name,
        source_app_id="",
        source_url="",
        pages_fetched=1,
        source_kind="reconciliation",
        input_dataset_ids=(left_id, right_id),
        join_fields=(left_key, right_key),
        cardinality=cardinality,
    )
    return metadata, _metrics(rows)


def _append_text_safe(sheet: Worksheet, values: list[str | int]) -> None:
    cells = []
    for value in values:
        cell = Cell(sheet, value=value)
        if isinstance(value, str):
            cell.data_type = "s"
        cells.append(cell)
    sheet.append(cells)


def _write_excel(path: Path, metrics: dict[str, int], rows: list[dict[str, Any]], sources: list[tuple[str, str]]) -> None:
    workbook = Workbook()
    summary = workbook.active
    summary.title = "汇总"
    summary.append(["指标", "数量"])
    for label, count in metrics.items():
        summary.append([label, count])
    chart = BarChart()
    chart.title = "核对结果（按不同关联键）"
    chart.add_data(Reference(summary, min_col=2, min_row=1, max_row=5), titles_from_data=True)
    chart.set_categories(Reference(summary, min_col=1, min_row=2, max_row=5))
    chart.legend = None
    summary.add_chart(chart, "D2")
    detail = workbook.create_sheet("核对明细")
    detail.append(["关联键", "左表行数", "右表行数", "结果"])
    for row in rows:
        _append_text_safe(detail, [row["key"], row["left_rows"], row["right_rows"], _STATUSES[row["status"]]])
    detail.auto_filter.ref = detail.dimensions
    provenance = workbook.create_sheet("数据来源")
    provenance.append(["项目", "值"])
    for label, value in sources:
        _append_text_safe(provenance, [label, value])
    for sheet, widths in ((summary, (22, 14)), (detail, (28, 14, 14, 15)), (provenance, (22, 68))):
        sheet.freeze_panes = "A2"
        for cell, width in zip(sheet[1], widths):
            sheet.column_dimensions[cell.column_letter].width = width
            cell.fill = PatternFill("solid", fgColor="1F4E78")
            cell.font = Font(color="FFFFFF", bold=True)
            cell.alignment = Alignment(vertical="center")
    workbook.save(path)


def _write_word(path: Path, metrics: dict[str, int], rows: list[dict[str, Any]], sources: list[tuple[str, str]]) -> None:
    from docx import Document

    document = Document()
    document.add_heading("数据核对异常说明", 0)
    document.add_paragraph("匹配和差异均按不同关联键计数。无效键按原始记录数计数，重复键单独列出。")
    table = document.add_table(rows=1, cols=2)
    table.style = "Light Shading Accent 1"
    table.rows[0].cells[0].text = "指标"
    table.rows[0].cells[1].text = "数量"
    for name, count in metrics.items():
        cells = table.add_row().cells
        cells[0].text, cells[1].text = name, str(count)
    document.add_heading("差异样例", level=1)
    exceptions = [row for row in rows if row["status"] != "matched"]
    if not exceptions:
        document.add_paragraph("本次核对没有发现差异。")
    for row in exceptions[:12]:
        label = row["key"][:100] or "（空白或类型无效）"
        document.add_paragraph(f"{label} · {_STATUSES[row['status']]}（左表 {row['left_rows']} 行，右表 {row['right_rows']} 行）")
    if len(exceptions) > 12:
        document.add_paragraph("其余差异请查看 Excel 核对明细。")
    document.add_heading("数据来源", level=1)
    for label, value in sources:
        document.add_paragraph(f"{label}　{value}")
    document.save(path)


def _is_valid_report(path: Path, required_members: tuple[str, ...]) -> bool:
    try:
        with ZipFile(path) as archive:
            return all(name in archive.namelist() for name in required_members) and archive.testzip() is None
    except (OSError, BadZipFile):
        return False


def _write_powerpoint(path: Path, metrics: dict[str, int], rows: list[dict[str, Any]], sources: list[tuple[str, str]]) -> None:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches, Pt

    presentation = Presentation()
    presentation.slide_width, presentation.slide_height = Inches(13.333), Inches(7.5)
    navy, teal, gray = RGBColor(24, 45, 65), RGBColor(16, 111, 111), RGBColor(64, 78, 90)

    def add_slide(title: str, subtitle: str) -> Any:
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(0.75), Inches(0.48), Inches(11.8), Inches(1.35))
        frame = box.text_frame
        frame.paragraphs[0].text = title
        frame.paragraphs[0].font.size = Pt(32)
        frame.paragraphs[0].font.bold = True
        frame.paragraphs[0].font.color.rgb = navy
        paragraph = frame.add_paragraph()
        paragraph.text, paragraph.font.size = subtitle, Pt(15)
        paragraph.font.color.rgb = gray
        return slide

    def add_table(slide: Any, headers: list[str], data: list[list[str]], widths: list[float]) -> None:
        table = slide.shapes.add_table(
            len(data) + 1, len(headers), Inches(0.82), Inches(2.03), Inches(sum(widths)), Inches(0.42 * (len(data) + 1)),
        ).table
        for column, width in zip(table.columns, widths):
            column.width = Inches(width)
        for row_number, values in enumerate([headers, *data]):
            if any(len(value) > 100 for value in values):
                table.rows[row_number].height = Inches(0.82)
            for col_number, value in enumerate(values):
                cell = table.cell(row_number, col_number)
                cell.text = value
                cell.margin_top = cell.margin_bottom = Pt(6)
                paragraph = cell.text_frame.paragraphs[0]
                paragraph.font.size = Pt(13 if row_number else 14)
                paragraph.font.bold = row_number == 0
                paragraph.font.color.rgb = RGBColor(255, 255, 255) if not row_number else navy
                cell.fill.solid()
                cell.fill.fore_color.rgb = navy if not row_number else (
                    RGBColor(237, 245, 247) if row_number % 2 else RGBColor(250, 252, 252)
                )

    overview = add_slide("数据核对结果", "匹配、单侧缺失和重复键按不同关联键计数。")
    chart_data = CategoryChartData()
    labels = [_STATUSES[key] for key in ("matched", "left_only", "right_only", "duplicate")]
    chart_data.categories = labels
    chart_data.add_series("关联键数", [metrics[label] for label in labels])
    chart = overview.shapes.add_chart(
        XL_CHART_TYPE.BAR_CLUSTERED, Inches(0.82), Inches(1.86), Inches(8.05), Inches(4.9), chart_data,
    ).chart
    chart.plots[0].has_data_labels = True
    chart.series[0].format.fill.solid()
    chart.series[0].format.fill.fore_color.rgb = teal
    chart.category_axis.reverse_order = True
    chart.value_axis.minimum_scale = 0
    box = overview.shapes.add_textbox(Inches(9.05), Inches(2.22), Inches(3.4), Inches(3.7))
    for index, label in enumerate(("左表记录数", "右表记录数", "无效键记录数")):
        paragraph = box.text_frame.paragraphs[0] if index == 0 else box.text_frame.add_paragraph()
        paragraph.text = f"{label}  {metrics[label]}"
        paragraph.font.size = Pt(20)
        paragraph.font.color.rgb = navy
        paragraph.space_after = Pt(28)

    exception_rows = [row for row in rows if row["status"] != "matched"]
    detail = add_slide("差异明细", f"本页展示 {min(len(exception_rows), 8)} 项。完整记录见 Excel 核对明细。")
    detail_data = [
        [row["key"][:48] or "空白或类型无效", str(row["left_rows"]), str(row["right_rows"]), _STATUSES[row["status"]]]
        for row in exception_rows[:8]
    ]
    add_table(detail, ["关联键", "左表行数", "右表行数", "结果"], detail_data or [["无差异", "—", "—", "—"]], [6.1, 1.85, 1.85, 1.85])

    for title, prefix in (("数据来源及口径", "左表"), ("右表数据来源", "右表")):
        slide = add_slide(title, "追溯核对输入及筛选范围。")
        fields = [(key, value) for key, value in sources if not key.startswith(("左表", "右表")) or key.startswith(prefix)]
        add_table(slide, ["项目", "值"], [[label, value] for label, value in fields], [2.55, 9.1])
    presentation.save(path)


_REPORT_WRITERS = {
    "xlsx": (_write_excel, ("xl/workbook.xml", "xl/charts/chart1.xml")),
    "docx": (_write_word, ("word/document.xml",)),
    "pptx": (_write_powerpoint, ("ppt/presentation.xml", "ppt/charts/chart1.xml")),
}


def _report_path(session_dir: Path, dataset_id: str, file_format: str) -> Path:
    if file_format not in _REPORT_WRITERS:
        raise WorkbenchError(400, "UNSUPPORTED_REPORT_FORMAT", "请选择 xlsx、docx 或 pptx")
    if not re.fullmatch(r"ds_[a-f0-9]{32}", dataset_id):
        raise WorkbenchError(400, "INVALID_DATASET_ID", "数据集 ID 无效")
    output = session_dir.resolve() / "outputs" / dataset_id / f"数据核对.{file_format}"
    if output.resolve() != output:
        raise WorkbenchError(403, "INVALID_OUTPUT_PATH", "工作台交付文件路径无效")
    return output


def find_report(session_dir: Path, dataset_id: str, file_format: str) -> Path:
    """Resolve an already published reconciliation report without creating files."""
    path = _report_path(session_dir, dataset_id, file_format)
    metadata, _ = load_dataset(session_dir, dataset_id)
    if metadata["source_kind"] != "reconciliation" or not _is_valid_report(path, _REPORT_WRITERS[file_format][1]):
        raise WorkbenchError(404, "REPORT_UNAVAILABLE", "所选报告不存在或已损坏")
    return path


def generate_report(session_dir: Path, dataset_id: str, file_format: str) -> Path:
    """Publish a verified report from the same reconciliation dataset."""
    destination = _report_path(session_dir, dataset_id, file_format)
    metadata, records = load_dataset(session_dir, dataset_id)
    if metadata["source_kind"] != "reconciliation" or len(metadata["input_dataset_ids"]) != 2:
        raise WorkbenchError(400, "RECONCILIATION_REQUIRED", "请选择核对结果数据集")
    rows = records
    left, right = (load_dataset(session_dir, key)[0] for key in metadata["input_dataset_ids"])
    sources = [("核对结果 ID", dataset_id), ("核对口径", "多对一" if metadata["cardinality"] == "many_to_one" else "一对一")]
    for label, source, field in zip(("左表", "右表"), (left, right), metadata["join_fields"]):
        sources.extend([
            (f"{label}数据集", source["name"]),
            (f"{label}数据集 ID", source["dataset_id"]),
            (f"{label}来源", source["source_url"] or source["source_kind"]),
            (f"{label}关联字段", field),
        ])
        if source["source_kind"] == "visible_table":
            sources.append((f"{label}采集范围", "采集时页面可见的表格行"))
    folder = destination.parent
    folder.mkdir(parents=True, exist_ok=True)
    writer, members = _REPORT_WRITERS[file_format]
    if _is_valid_report(destination, members):
        return destination
    with TemporaryDirectory(prefix=".pending-", dir=folder) as temp_dir:
        staged = Path(temp_dir) / destination.name
        writer(staged, _metrics(rows), rows, sources)
        if not _is_valid_report(staged, members):
            raise WorkbenchError(500, "INVALID_REPORT", "报告文件校验失败")
        staged.replace(destination)
    return destination
