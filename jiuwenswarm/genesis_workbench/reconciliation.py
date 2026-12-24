"""Deterministic key reconciliation and office reports for a Workbench session."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from hashlib import sha256
from itertools import islice
import sqlite3
from tempfile import TemporaryDirectory
from .batch_store import BatchWriter, DatasetRows, before_publish, check_export, check_disk, desktop_job, encode
from .session_storage import check_storage_growth, temporary_index
import json
from pathlib import Path
import re
from typing import Any
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.cell import Cell, WriteOnlyCell
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

from jiuwenswarm.genesis_workbench.datasets import FieldBindings, is_masked, load_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.measurement import as_decimal, require_matching_inputs, result_status

_STATUSES = {
    "matched": "唯一匹配",
    "left_only": "仅左表",
    "right_only": "仅右表",
    "duplicate": "重复键",
    "invalid": "无效键",
}
_VALUE_STATUSES = {"different": "值不一致", "incomparable": "无法比较"}
REPORT_MIME_TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def _joined(session_dir, left, right, left_key, right_key, cardinality, fields, bindings):
    # Scratch space is local to this process. Never put a SQLite WAL in a shared workspace.
    with temporary_index(session_dir) as tmp, closing(sqlite3.connect(str(Path(tmp) / "join.db"))) as db:
        db.execute("PRAGMA cache_size=-8192")
        db.execute("PRAGMA temp_store=FILE")
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("CREATE TABLE pairs(k TEXT PRIMARY KEY, l INTEGER DEFAULT 0, r INTEGER DEFAULT 0, a BLOB, b BLOB) WITHOUT ROWID")
        invalid = [0, 0]
        for i, (rows, field, label, count, payload) in enumerate((
            (left, left_key, "左表", "l", "a"), (right, right_key, "右表", "r", "b"),
        )):
            found = False
            side = "left" if i == 0 else "right"
            dotted = {mapping[k] for mapping in fields for k in (side, side + "_unit")
                      if k in mapping and "." in mapping[k]}
            sql = f"""INSERT INTO pairs(k, {count}, {payload}) VALUES (?, 1, ?)
                      ON CONFLICT(k) DO UPDATE SET {count}={count}+1, {payload}=CASE WHEN {count}=0 THEN excluded.{payload} ELSE NULL END"""
            for index, row in enumerate(rows):
                if index % 4096 == 0:
                    check_disk(Path(tmp), 16 * 1024 * 1024)
                present, value = bindings[i].read(row, field)
                for path in dotted:
                    bindings[i].read(row, path)
                found |= present
                if (isinstance(value, str) and value.strip() and not is_masked(value) and len(value) <= 512) or type(value) is int:
                    # SQLite text affinity would otherwise merge 0 and "0".
                    typed_key = ("i" if type(value) is int else "s") + str(value)
                    db.execute(sql, (typed_key, encode(row) if fields else None))
                else:
                    invalid[i] += 1
            if not field.strip() or (rows and not found):
                raise WorkbenchError(400, "JOIN_KEY_NOT_FOUND", f"{label}缺少指定的关联字段")
        for key, l_count, r_count, a, b in db.execute("SELECT k,l,r,a,b FROM pairs ORDER BY k"):
            differences = []
            if r_count > 1 or (cardinality == "one_to_one" and l_count > 1):
                status = "duplicate"
            elif l_count and r_count:
                if fields:
                    differences = _compare_values(json.loads(a), json.loads(b), fields, bindings)
                status = (
                    "different" if any(diff["status"] == "different" for diff in differences)
                    else "incomparable" if differences else "matched"
                )
            else:
                status = "left_only" if l_count else "right_only"
            yield {"key": key[1:], "key_type": "integer" if key[0] == "i" else "string",
                   "left_rows": l_count, "right_rows": r_count, "status": status,
                   **({"differences": differences} if differences else {})}
        if any(invalid):
            yield {"key": "", "left_rows": invalid[0], "right_rows": invalid[1], "status": "invalid"}


def _metrics(rows, compares_values=False):
    counts = Counter()
    left = right = invalid = 0
    for row in rows:
        counts[row["status"]] += 1
        left += row["left_rows"]
        right += row["right_rows"]
        if row["status"] == "invalid":
            invalid += row["left_rows"] + row["right_rows"]
    metrics = {label: counts[status] for status, label in _STATUSES.items() if status != "invalid"}
    metrics.update({"左表记录数": left, "右表记录数": right, "无效键记录数": invalid})
    if compares_values:
        metrics.update({label: counts[status] for status, label in _VALUE_STATUSES.items()})
    return metrics


def _compare_values(
    left: dict[str, Any], right: dict[str, Any], fields: list[dict[str, str]],
    bindings: tuple[FieldBindings, FieldBindings],
) -> list[dict[str, str]]:
    differences = []
    for field in fields:
        a = bindings[0].read(left, field["left"])[1]
        b = bindings[1].read(right, field["right"])[1]
        if field["type"] == "decimal":
            units = [bindings[0].read(left, field["left_unit"])[1], bindings[1].read(right, field["right_unit"])[1]]
            valid = all(isinstance(unit, str) and unit.strip() and not is_masked(unit) for unit in units) and units[0] == units[1]
            comparable = valid and as_decimal(a) is not None and as_decimal(b) is not None
            equal = comparable and as_decimal(a) == as_decimal(b)
        else:
            comparable = all(isinstance(item, str) and item.strip() and not is_masked(item) for item in (a, b))
            equal = comparable and a == b
        if not equal:
            differences.append({
                "field": field["left"], "status": "different" if comparable else "incomparable",
                "left": str(a)[:160] if comparable else "",
                "right": str(b)[:160] if comparable else "",
            })
    return differences


@desktop_job
def reconcile_datasets(
    session_dir: Path, left_id: str, right_id: str, left_key: str, right_key: str, name: str, cardinality: str,
    *, value_fields: list[dict[str, str]] | None = None, _persist: bool = True,
) -> tuple[dict[str, Any], dict[str, int]]:
    """Compare keys and keep one row per distinct key, plus invalid-row counts."""
    if left_id == right_id:
        raise WorkbenchError(400, "SAME_INPUT_DATASET", "请选择两个不同的数据集")
    if cardinality not in {"one_to_one", "many_to_one"}:
        raise WorkbenchError(400, "INVALID_CARDINALITY", "请选择一对一或多对一核对")
    if not 0 < len(left_key) <= 120 or not 0 < len(right_key) <= 120:
        raise WorkbenchError(400, "INVALID_JOIN_KEY", "关联字段长度必须在 1 到 120 个字符之间")
    fields = value_fields or []
    if len(fields) > 10 or (fields and cardinality != "one_to_one"):
        raise WorkbenchError(400, "INVALID_VALUE_COMPARISON", "逐值核对需要一对一及最多 10 组字段")
    for field in fields:
        kind = field.get("type") if isinstance(field, dict) else None
        expected = {"left", "right", "type"} | ({"left_unit", "right_unit"} if kind == "decimal" else set())
        if kind not in {"decimal", "text"} or field.keys() != expected or any(
            not isinstance(value, str) or not value.strip() or len(value) > 120 for value in field.values()
        ):
            raise WorkbenchError(400, "INVALID_VALUE_COMPARISON", "核对字段需要明确映射，金额须同时指定单位列")
    if any(len({field[side] for field in fields}) != len(fields) for side in ("left", "right")):
        raise WorkbenchError(400, "INVALID_VALUE_COMPARISON", "同一数据字段只允许映射一次")
    left_meta, left = load_dataset(session_dir, left_id)
    right_meta, right = load_dataset(session_dir, right_id)
    with BatchWriter(session_dir) as writer:
        digest = sha256(b"[")
        observed = False
        bindings = (FieldBindings(), FieldBindings())

        def measured():
            nonlocal observed
            with closing(_joined(session_dir, left, right, left_key, right_key, cardinality, fields, bindings)) as joined:
                for index, row in enumerate(joined):
                    if row["left_rows"] and row["right_rows"] and row["status"] != "invalid":
                        observed = True
                    if _persist:
                        writer.add(row)
                    else:
                        if index:
                            digest.update(b",")
                        digest.update(encode(row))
                    yield row

        try:
            metrics = _metrics(measured(), bool(fields))
        except sqlite3.Error as exc:
            raise WorkbenchError(507, "RECONCILIATION_STORAGE_FAILED", "本地对账索引不可用，请检查磁盘空间") from exc
        resolved_fields = []
        for field in fields:
            paths = [
                bindings[i].paths.get(field[role])
                for i, role in ((0, "left"), (1, "right"), (0, "left_unit"), (1, "right_unit"))
                if role in field and "." in field[role]
            ]
            resolved_fields.append({**field, "field_paths": encode(paths).decode()} if paths else field)
        derivation = _derive(left_meta, right_meta, resolved_fields, metrics, observed, left_key, right_key)
        if not _persist:
            digest.update(b"]")
            return {"records_sha256": digest.hexdigest(), "derivation": derivation}, metrics
        metadata = writer.finish(name, "reconciliation", provenance={
            "input_dataset_ids": [left_id, right_id], "join_fields": [left_key, right_key],
            "cardinality": cardinality, "derivation": derivation,
        })
        return metadata, metrics


def _derive(left_meta, right_meta, fields, metrics, observed, left_key, right_key):
    sources = [left_meta, right_meta]
    scopes = [(source.get("collection") or {}).get("comparison_scope_digest") for source in sources]
    checks = {
        "immutable_inputs": all(source.get("records_sha256") for source in sources),
        "independent_sources": bool(left_meta["source_app_id"] and right_meta["source_app_id"]
                                    and left_meta["source_app_id"] != right_meta["source_app_id"]
                                    and left_meta["source_url"] != right_meta["source_url"]),
        "same_scope_and_time": bool(scopes[0] and scopes[0] == scopes[1]
                                    and left_meta["collection"]["scope_values"] == right_meta["collection"]["scope_values"]
                                    and left_meta["collection"]["grain"] == right_meta["collection"]["grain"]),
        "declared_keys": all((source.get("collection") or {}).get("key_path") == key
                             for source, key in zip(sources, (left_key, right_key))),
        "value_comparison": bool(fields) and not metrics.get("无法比较") and all(
            item["left"].strip() != left_key.strip() and item["right"].strip() != right_key.strip()
            and item.get("left_unit") != item["left"] and item.get("right_unit") != item["right"]
            for item in fields
        ),
        "observed_pairs": observed,
        "row_accounting": metrics["左表记录数"] == left_meta["total_records"] and metrics["右表记录数"] == right_meta["total_records"],
    }
    complete = all((source.get("coverage") or {}).get("status") == "complete" for source in sources)
    conflicts = sum(metrics.get(key, 0) for key in ("仅左表", "仅右表", "重复键", "值不一致"))
    # A missing key is conclusive only across comparable, complete extractions.
    comparable = checks["same_scope_and_time"] and checks["declared_keys"] and checks["independent_sources"]
    proven_conflicts = metrics.get("值不一致", 0) if comparable else 0
    if complete and comparable:
        proven_conflicts = conflicts
    checks["no_observed_differences"] = not conflicts and not metrics.get("无效键记录数")
    derivation = {
        "version": 1, "input_digests": [source.get("records_sha256") for source in sources],
        "definition": {"value_fields": fields}, "metrics": metrics, "checks": checks,
        "status": result_status("complete" if complete else "unknown", checks, proven_conflicts),
    }
    return derivation


def _append_text_safe(sheet: Worksheet, values: list[str | int]) -> None:
    cells = []
    for value in values:
        cell = WriteOnlyCell(sheet, value=value) if sheet.parent.write_only else Cell(sheet, value=value)
        if isinstance(value, str):
            cell.data_type = "s"
        cells.append(cell)
    sheet.append(cells)


def _write_excel(path: Path, metrics: dict[str, int], rows: list[dict[str, Any]], sources: list[tuple[str, str]]) -> None:
    stream = isinstance(rows, DatasetRows)
    check_export(len(rows), 5)
    workbook = Workbook(write_only=stream)
    summary = workbook.create_sheet("汇总") if stream else workbook.active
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
    cover = workbook.create_sheet("核验状态", index=0)
    cover.append(["核验状态", dict(sources)["核验状态"]])
    cover.append(["核对结果 ID", dict(sources)["核对结果 ID"]])
    workbook.active = cover
    detail = workbook.create_sheet("核对明细")
    detail.append(["关联键", "左表行数", "右表行数", "结果", "字段差异"])
    for row in rows:
        _append_text_safe(detail, _detail_row(row))
    detail.auto_filter.ref = f"A1:E{len(rows) + 1}"
    provenance = workbook.create_sheet("数据来源")
    provenance.append(["项目", "值"])
    for label, value in sources:
        _append_text_safe(provenance, [label, value])
    if stream:
        workbook.save(path)
        return
    for sheet, widths in ((cover, (22, 55)), (summary, (22, 14)), (detail, (28, 14, 14, 15, 48)), (provenance, (22, 68))):
        sheet.freeze_panes = "A2"
        for cell, width in zip(sheet[1], widths):
            sheet.column_dimensions[cell.column_letter].width = width
            cell.fill = PatternFill("solid", fgColor="1F4E78")
            cell.font = Font(color="FFFFFF", bold=True)
            cell.alignment = Alignment(vertical="center")
    workbook.save(path)


def _display_key(row: dict[str, Any]) -> str:
    return f"（整数）{row['key']}" if row.get("key_type") == "integer" else row["key"]


def _detail_row(row: dict[str, Any]) -> list[str | int]:
    return [
        _display_key(row), row["left_rows"], row["right_rows"], (_STATUSES | _VALUE_STATUSES)[row["status"]],
        " · ".join(
            f"{diff['field']} {diff['left']} → {diff['right']}" if diff["status"] == "different"
            else f"{diff['field']} 无法比较" for diff in row.get("differences", [])
        ),
    ]


def _word_exception(row: dict[str, Any]) -> str:
    key, left, right, label, values = _detail_row(row)
    return f"{key[:100] or '（空白或类型无效）'} · {label}（左表 {left} 行，右表 {right} 行）" + (f" · {values}" if values else "")


def _write_word(path: Path, metrics: dict[str, int], rows: list[dict[str, Any]], sources: list[tuple[str, str]]) -> None:
    from docx import Document

    document = Document()
    document.add_heading("数据核对异常说明", 0)
    document.add_paragraph(f"核验状态　{dict(sources)['核验状态']}")
    document.add_paragraph("匹配和差异均按不同关联键计数。无效键按原始记录数计数，重复键单独列出。")
    table = document.add_table(rows=1, cols=2)
    table.style = "Light Shading Accent 1"
    table.rows[0].cells[0].text = "指标"
    table.rows[0].cells[1].text = "数量"
    for name, count in metrics.items():
        cells = table.add_row().cells
        cells[0].text, cells[1].text = name, str(count)
    document.add_heading("差异样例", level=1)
    exceptions = list(islice((row for row in rows if row["status"] != "matched"), 13))
    if not exceptions:
        document.add_paragraph("已读取记录中未发现键差异。结论以核验状态为准。")
    for row in exceptions[:12]:
        document.add_paragraph(_word_exception(row))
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

    exception_rows = list(islice((row for row in rows if row["status"] != "matched"), 13))
    detail = add_slide("差异明细", f"本页展示 {min(len(exception_rows), 8)} 项。完整记录见 Excel 核对明细。")
    detail_data = [
        [_display_key(row)[:48] or "空白或类型无效", str(row["left_rows"]), str(row["right_rows"]),
         (_STATUSES | _VALUE_STATUSES)[row["status"]]]
        for row in exception_rows[:8]
    ]
    add_table(detail, ["关联键", "左表行数", "右表行数", "结果"], detail_data or [["未观察到键差异", "—", "—", "—"]], [6.1, 1.85, 1.85, 1.85])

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


def _report_data(session_dir: Path, dataset_id: str) -> tuple[dict[str, int], list[dict[str, Any]], list[tuple[str, str]]]:
    metadata, records = load_dataset(session_dir, dataset_id)
    if metadata["source_kind"] != "reconciliation" or len(metadata["input_dataset_ids"]) != 2:
        raise WorkbenchError(400, "RECONCILIATION_REQUIRED", "请选择核对结果数据集")
    rows = records
    left, right = (load_dataset(session_dir, key)[0] for key in metadata["input_dataset_ids"])
    evidence = metadata.get("derivation")
    fields = [
        {k: v for k, v in field.items() if k != "field_paths"} for field in evidence["definition"]["value_fields"]
    ] if evidence else []
    if evidence:
        require_matching_inputs(evidence, [left, right])
        replay, _ = reconcile_datasets(
            session_dir, left["dataset_id"], right["dataset_id"], *metadata["join_fields"],
            metadata["name"], metadata["cardinality"], value_fields=fields, _persist=False,
        )
        if replay != {"records_sha256": metadata.get("records_sha256"), "derivation": evidence}:
            raise WorkbenchError(409, "CALCULATION_CHECK_FAILED", "已保存核对结果与逐键复算不一致")
    status = (evidence or {}).get("status")
    sources = [
        ("核对结果 ID", dataset_id),
        ("核验状态", {"verified": "已核验", "conflict": "数据冲突 · 差异报告"}.get(status, "证据不足 · 仅供核对")),
        ("核对口径", "多对一" if metadata["cardinality"] == "many_to_one" else "一对一"),
    ]
    for label, source, field in zip(("左表", "右表"), (left, right), metadata["join_fields"]):
        sources.extend([
            (f"{label}数据集", source["name"]),
            (f"{label}数据集 ID", source["dataset_id"]),
            (f"{label}来源", source["source_url"] or source["source_kind"]),
            (f"{label}关联字段", field),
        ])
        if source["source_kind"] == "visible_table":
            sources.append((f"{label}采集范围", "采集时页面可见的表格行"))
    for index, item in enumerate(fields, 1):
        unit = f" ({item['left_unit']} ↔ {item['right_unit']})" if item["type"] == "decimal" else ""
        sources.append((f"比较字段 {index}", f"{item['left']} ↔ {item['right']} · {item['type']}{unit}"))
    return _metrics(rows, bool(fields)), rows, sources


def _matches_stream(path, metrics, rows, sources):
    from xml.etree import ElementTree

    with ZipFile(path) as archive:
        chart = ElementTree.fromstring(archive.read("xl/charts/chart1.xml"))
        refs = {item.text for item in chart.findall(".//{*}f")}
        if refs != {"'汇总'!B1", "'汇总'!$B$2:$B$5", "'汇总'!$A$2:$A$5"} or chart.find(".//{*}numCache") is not None:
            return False
    book = load_workbook(path, read_only=True)
    try:
        if (book.active.title != "核验状态" or list(book["汇总"].values)[1:] != list(metrics.items())
                or list(book.active.values) != [("核验状态", dict(sources)["核验状态"]), sources[0]]
                or list(book["数据来源"].values)[1:] != [(key, value or None) for key, value in sources]):
            return False
        return all(
            actual == tuple(value if value != "" else None for value in _detail_row(row))
            for actual, row in zip(book["核对明细"].iter_rows(min_row=2, max_col=5, values_only=True), rows, strict=True)
        )
    finally:
        book.close()


def _matches_report(
    path: Path, file_format: str, metrics: dict[str, int], rows: list[dict[str, Any]], sources: list[tuple[str, str]],
) -> bool:
    if not _is_valid_report(path, _REPORT_WRITERS[file_format][1]):
        return False
    try:
        if file_format == "xlsx":
            if isinstance(rows, DatasetRows):
                return _matches_stream(path, metrics, rows, sources)
            book = load_workbook(path)
            try:
                summary = book["汇总"]
                detail = list(book["核对明细"].values)[1:]
                series = summary._charts[0].series[0]
                return (
                    book.active.title == "核验状态"
                    and list(book["核验状态"].values) == [("核验状态", dict(sources)["核验状态"]), sources[0]]
                    and list(summary.values)[1:] == list(metrics.items())
                    and detail == [tuple(value if value != "" else None for value in _detail_row(row)) for row in rows]
                    and list(book["数据来源"].values)[1:] == [(label, value or None) for label, value in sources]
                    and len(summary._charts) == 1
                    and series.val.numRef.f == "'汇总'!$B$2:$B$5" and series.val.numRef.numCache is None
                    and series.cat.numRef.f == "'汇总'!$A$2:$A$5" and series.cat.numRef.numCache is None
                )
            finally:
                book.close()
        if file_format == "docx":
            from docx import Document

            document = Document(path)
            paragraphs = [p.text for p in document.paragraphs]
            exceptions = list(islice((_word_exception(row) for row in rows if row["status"] != "matched"), 12))
            return (
                len(document.tables) == 1
                and len(paragraphs) >= 2 and paragraphs[1] == f"核验状态　{dict(sources)['核验状态']}"
                and [tuple(cell.text for cell in row.cells) for row in document.tables[0].rows][1:]
                == [(label, str(count)) for label, count in metrics.items()]
                and all(line in paragraphs for line in exceptions + [f"{label}　{value}" for label, value in sources])
            )
        from pptx import Presentation

        deck = Presentation(path)
        chart = next(shape.chart for shape in deck.slides[0].shapes if shape.has_chart)
        return tuple(chart.series[0].values) == tuple(list(metrics.values())[:4])
    except (OSError, ValueError, KeyError, IndexError, AttributeError, StopIteration, RuntimeError):
        return False


def find_report(session_dir: Path, dataset_id: str, file_format: str) -> Path:
    """Resolve a published file after rechecking its source and visible contents."""
    path = _report_path(session_dir, dataset_id, file_format)
    if not _matches_report(path, file_format, *_report_data(session_dir, dataset_id)):
        raise WorkbenchError(404, "REPORT_UNAVAILABLE", "所选报告不存在、已损坏或与核对结果不一致")
    return path


@desktop_job
def generate_report(session_dir: Path, dataset_id: str, file_format: str) -> Path:
    """Stage and reopen each report before publishing it atomically."""
    destination = _report_path(session_dir, dataset_id, file_format)
    metrics, rows, sources = _report_data(session_dir, dataset_id)
    folder = destination.parent
    folder.mkdir(parents=True, exist_ok=True)
    writer, _ = _REPORT_WRITERS[file_format]
    if _matches_report(destination, file_format, metrics, rows, sources):
        return destination
    with TemporaryDirectory(prefix=".pending-", dir=folder) as temp_dir:
        staged = Path(temp_dir) / destination.name
        writer(staged, metrics, rows, sources)
        check_export(0, 0, staged.stat().st_size)
        if not _matches_report(staged, file_format, metrics, rows, sources):
            raise WorkbenchError(500, "INVALID_REPORT", "报告文件校验失败")
        check_storage_growth(session_dir, 0)
        before_publish()
        staged.replace(destination)
    return destination
