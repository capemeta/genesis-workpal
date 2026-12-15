"""10-fixture OOXML (.xlsx) round-trip fidelity, security, and performance gate tests."""

from __future__ import annotations

import io
import time
import zipfile

from lxml import etree
import openpyxl
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
import pytest
import xlsxwriter

from jiuwenswarm.genesis_office.contract import OfficeContractError
from jiuwenswarm.genesis_office.xlsx_package import (
    CALC_CHAIN_PART,
    OLE2_MAGIC,
    diff_xlsx_packages,
    inspect_xlsx_package,
    patch_xlsx_bytes,
)


def _wb_to_bytes(wb: openpyxl.Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_fixture_1_hero_regional_report() -> bytes:
    """Fixture 1: East China regional operations table (Hero scenario)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "华东区"

    header_fill = PatternFill(start_color="EFF4FF", end_color="EFF4FF", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="0F172A")
    thin = Side(border_style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws["A1"] = "2026 Q3 华东区经营分析表"
    ws["A1"].font = Font(size=14, bold=True)

    headers = ["编号", "城市", "Q2 营收(万)", "Q3 营收(万)", "环比增长率"]
    for col_idx, text in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=col_idx, value=text)
        cell.fill = header_fill
        cell.font = header_font
        cell.border = border
        cell.alignment = Alignment(horizontal="center")

    rows = [
        ("EC-01", "上海", 400, 480, None),
        ("EC-02", "杭州", 320, 368, None),
        ("EC-03", "南京", 280, 294, None),
        ("EC-04", "苏州", 0, 150, None),
    ]
    for offset, row_vals in enumerate(rows):
        row_num = 4 + offset
        for col_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(row=row_num, column=col_idx, value=val)
            cell.border = border
            if col_idx in (3, 4):
                cell.number_format = "¥#,##0"
            elif col_idx == 5:
                cell.number_format = "0.0%"

    ws["B8"] = "合计"
    ws["C8"] = "=SUM(C4:C7)"
    ws["D8"] = "=SUM(D4:D7)"
    ws["C8"].number_format = "¥#,##0"
    ws["D8"].number_format = "¥#,##0"
    return _wb_to_bytes(wb)


def _inject_cached_value_and_calc_chain(xlsx_bytes: bytes, cell_ref: str, cached_v: str) -> bytes:
    """Inject a cached <v> into a formula cell and add a realistic xl/calcChain.xml."""
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zin:
        entries = {name: zin.read(name) for name in zin.namelist()}

    ws_xml = etree.fromstring(entries["xl/worksheets/sheet1.xml"])
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    for cell_el in ws_xml.xpath(f"//m:c[@r='{cell_ref}']", namespaces=ns):
        for old_v in list(cell_el.findall("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v")):
            cell_el.remove(old_v)
        v_el = etree.SubElement(cell_el, "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v")
        v_el.text = cached_v
    entries["xl/worksheets/sheet1.xml"] = etree.tostring(
        ws_xml,
        xml_declaration=True,
        encoding="UTF-8",
        standalone=True,
    )

    entries[CALC_CHAIN_PART] = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<calcChain xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b'<c r="C8" i="1"/><c r="D8" i="1"/></calcChain>'
    )
    ct_root = etree.fromstring(entries["[Content_Types].xml"])
    etree.SubElement(
        ct_root,
        "{http://schemas.openxmlformats.org/package/2006/content-types}Override",
        PartName="/xl/calcChain.xml",
        ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.calcChain+xml",
    )
    entries["[Content_Types].xml"] = etree.tostring(
        ct_root,
        xml_declaration=True,
        encoding="UTF-8",
        standalone=True,
    )

    rels_root = etree.fromstring(entries["xl/_rels/workbook.xml.rels"])
    etree.SubElement(
        rels_root,
        "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship",
        Id="rIdCalcChain",
        Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/calcChain",
        Target="calcChain.xml",
    )
    entries["xl/_rels/workbook.xml.rels"] = etree.tostring(
        rels_root,
        xml_declaration=True,
        encoding="UTF-8",
        standalone=True,
    )

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name, data in entries.items():
            zout.writestr(name, data)
    return buf.getvalue()


def test_fixture_1_hero_open_export_and_d4_formula_roundtrip() -> None:
    """Fixture 1: Experiment 1 (open-and-export zero drift) + Experiment 2 (D4 + 4 formulas)."""
    raw = _inject_cached_value_and_calc_chain(_build_fixture_1_hero_regional_report(), "D8", "1292")
    report = inspect_xlsx_package(raw)
    assert report.editable is True
    assert report.has_calc_chain is True
    assert report.sheets[0].name == "华东区"

    # Experiment 1: Open and export with zero edits -> 0 part changes
    noop_exported = patch_xlsx_bytes(raw, [])
    noop_diff = diff_xlsx_packages(raw, noop_exported)
    assert noop_diff.added_parts == []
    assert noop_diff.removed_parts == []
    assert noop_diff.modified_parts == []

    # Experiment 2: Edit D4 (480 -> 440) and fill E4:E7 growth-rate formulas
    changes = [
        {
            "action": "xlsx.set_values",
            "range": {"sheetId": "华东区", "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
            "values": [[440]],
        },
        *[
            {
                "action": "xlsx.set_formula",
                "range": {
                    "sheetId": "华东区",
                    "rowStart": row_zero,
                    "rowEnd": row_zero + 1,
                    "colStart": 4,
                    "colEnd": 5,
                },
                "formula": f'=IF(C{row_zero + 1}=0,"",(D{row_zero + 1}-C{row_zero + 1})/C{row_zero + 1})',
            }
            for row_zero in range(3, 7)
        ],
    ]
    exported = patch_xlsx_bytes(raw, changes)
    diff = diff_xlsx_packages(raw, exported)

    assert diff.preserved_styles is True
    assert diff.style_regressions == []
    assert CALC_CHAIN_PART in diff.removed_parts

    # Independent re-read with openpyxl
    reloaded = openpyxl.load_workbook(io.BytesIO(exported), data_only=False)
    ws = reloaded["华东区"]
    assert ws["D4"].value == 440
    assert ws["D4"].number_format == "¥#,##0"
    assert ws["E4"].value == '=IF(C4=0,"",(D4-C4)/C4)'
    assert ws["E7"].value == '=IF(C7=0,"",(D7-C7)/C7)'
    assert ws["E4"].number_format == "0.0%"
    assert ws["E7"].number_format == "0.0%"
    assert ws["D8"].value == "=SUM(D4:D7)"

    # Verify stale cached value on D8 was cleared and fullCalcOnLoad="1" is set
    reloaded_values = openpyxl.load_workbook(io.BytesIO(exported), data_only=True)
    assert reloaded_values["华东区"]["D8"].value is None
    assert reloaded.calculation.fullCalcOnLoad is True


def test_fixture_2_shared_strings_chinese_and_leading_zero_text() -> None:
    """Fixture 2: xlsxwriter sharedStrings preserved & leading-zero string never coerced."""
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet("产品台账")
    ws.write("A1", "商品编码")
    ws.write("B1", "名称")
    ws.write_string("A2", "001234")
    ws.write("B2", "华东定制款\n含税")
    wb.close()
    raw = buf.getvalue()

    report = inspect_xlsx_package(raw)
    assert report.has_shared_strings is True

    exported = patch_xlsx_bytes(
        raw,
        [
            {
                "action": "xlsx.set_values",
                "range": {"sheetId": "产品台账", "rowStart": 1, "rowEnd": 2, "colStart": 0, "colEnd": 1},
                "values": [["009876"]],
            }
        ],
    )
    diff = diff_xlsx_packages(raw, exported)
    assert diff.preserved_shared_strings is True
    assert diff.preserved_styles is True

    reloaded = openpyxl.load_workbook(io.BytesIO(exported))
    assert reloaded["产品台账"]["A2"].value == "009876"
    assert isinstance(reloaded["产品台账"]["A2"].value, str)
    assert reloaded["产品台账"]["B2"].value == "华东定制款\n含税"


def test_fixture_3_number_formats_and_date1904_system() -> None:
    """Fixture 3: Complex number formats and 1904 date system preserved accurately."""
    wb = openpyxl.Workbook()
    wb.epoch = openpyxl.utils.datetime.CALENDAR_MAC_1904
    ws = wb.active
    assert ws is not None
    ws.title = "财务指标"
    ws["A1"] = 12345.67
    ws["A1"].number_format = "¥#,##0.00;[Red]-¥#,##0.00"
    ws["B1"] = -0.125
    ws["B1"].number_format = "0.00%"
    ws["C1"] = 45678
    ws["C1"].number_format = "yyyy-mm-dd"
    raw = _wb_to_bytes(wb)

    report = inspect_xlsx_package(raw)
    assert report.date1904 is True

    exported = patch_xlsx_bytes(
        raw,
        [
            {
                "action": "xlsx.set_values",
                "range": {"sheetId": "财务指标", "rowStart": 0, "rowEnd": 1, "colStart": 0, "colEnd": 1},
                "values": [[-9876.54]],
            }
        ],
    )
    assert inspect_xlsx_package(exported).date1904 is True
    reloaded = openpyxl.load_workbook(io.BytesIO(exported))
    assert reloaded["财务指标"]["A1"].value == -9876.54
    assert reloaded["财务指标"]["A1"].number_format == "¥#,##0.00;[Red]-¥#,##0.00"
    assert reloaded["财务指标"]["B1"].number_format == "0.00%"
    assert reloaded["财务指标"]["C1"].number_format == "yyyy-mm-dd"


def test_fixture_4_multisheet_and_untouched_sheet_byte_identical() -> None:
    """Fixture 4: Multi-sheet edit leaves untouched worksheet XML byte-for-byte identical."""
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "华东区"
    ws1["A1"] = 100
    ws2 = wb.create_sheet("汇总表")
    ws2["A1"] = "=华东区!A1*2"
    raw = _inject_cached_value_and_calc_chain(_wb_to_bytes(wb), "A1", "100")

    exported = patch_xlsx_bytes(
        raw,
        [
            {
                "action": "xlsx.set_values",
                "range": {"sheetId": "华东区", "rowStart": 0, "rowEnd": 1, "colStart": 0, "colEnd": 1},
                "values": [[250]],
            }
        ],
    )
    diff = diff_xlsx_packages(raw, exported)
    assert "xl/worksheets/sheet2.xml" in diff.unchanged_parts
    assert CALC_CHAIN_PART in diff.removed_parts

    # Ensure workbook.xml.rels no longer points to removed calcChain.xml
    with zipfile.ZipFile(io.BytesIO(exported), "r") as zf:
        rels_text = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8")
        ct_text = zf.read("[Content_Types].xml").decode("utf-8")
    assert "calcChain" not in rels_text
    assert "calcChain" not in ct_text


def test_fixture_5_merged_cells_and_hidden_rows_protected() -> None:
    """Fixture 5: Writes hitting merged cells or hidden rows/cols are rejected; safe writes keep them."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "排班表"
    ws["A1"] = "标题合并区"
    ws.merge_cells("A1:E1")
    ws["A4"] = "正常单元格"
    ws["A6"] = "隐藏行"
    ws.row_dimensions[6].hidden = True
    ws.column_dimensions["F"].hidden = True
    raw = _wb_to_bytes(wb)

    # Attempt write inside merged A1:E1 -> NOT_ALLOWED
    with pytest.raises(OfficeContractError) as merged_exc:
        patch_xlsx_bytes(
            raw,
            [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": "排班表", "rowStart": 0, "rowEnd": 1, "colStart": 2, "colEnd": 3},
                    "values": [["bad"]],
                }
            ],
        )
    assert merged_exc.value.problem.code == "NOT_ALLOWED"

    # Attempt write inside hidden row 6 (0-based 5) -> NOT_ALLOWED
    with pytest.raises(OfficeContractError) as hidden_row_exc:
        patch_xlsx_bytes(
            raw,
            [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": "排班表", "rowStart": 5, "rowEnd": 6, "colStart": 0, "colEnd": 1},
                    "values": [["bad"]],
                }
            ],
        )
    assert hidden_row_exc.value.problem.code == "NOT_ALLOWED"

    # Attempt write inside hidden column F (0-based 5) -> NOT_ALLOWED
    with pytest.raises(OfficeContractError) as hidden_col_exc:
        patch_xlsx_bytes(
            raw,
            [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": "排班表", "rowStart": 3, "rowEnd": 4, "colStart": 5, "colEnd": 6},
                    "values": [["bad"]],
                }
            ],
        )
    assert hidden_col_exc.value.problem.code == "NOT_ALLOWED"

    # Safe edit to A4 preserves merged cells and hidden dimensions
    exported = patch_xlsx_bytes(
        raw,
        [
            {
                "action": "xlsx.set_values",
                "range": {"sheetId": "排班表", "rowStart": 3, "rowEnd": 4, "colStart": 0, "colEnd": 1},
                "values": [["已更新"]],
            }
        ],
    )
    reloaded = openpyxl.load_workbook(io.BytesIO(exported))
    rws = reloaded["排班表"]
    assert rws["A4"].value == "已更新"
    assert "A1:E1" in {str(rng) for rng in rws.merged_cells.ranges}
    assert rws.row_dimensions[6].hidden is True
    assert rws.column_dimensions["F"].hidden is True


def test_fixture_6_embedded_chart_and_drawing_preserved_byte_for_byte() -> None:
    """Fixture 6: Embedded BarChart & drawing XML parts are 100% preserved after data edit."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "图表页"
    ws.append(["城市", "Q2", "Q3"])
    ws.append(["上海", 400, 480])
    ws.append(["杭州", 320, 368])

    chart = BarChart()
    chart.title = "营收对比"
    data = Reference(ws, min_col=2, max_col=3, min_row=1, max_row=3)
    cats = Reference(ws, min_col=1, min_row=2, max_row=3)
    chart.add_data(data, titles_from_data=True)
    chart.set_categories(cats)
    ws.add_chart(chart, "E2")
    raw = _wb_to_bytes(wb)

    report = inspect_xlsx_package(raw)
    assert len(report.chart_parts) == 1
    assert len(report.drawing_parts) == 1

    exported = patch_xlsx_bytes(
        raw,
        [
            {
                "action": "xlsx.set_values",
                "range": {"sheetId": "图表页", "rowStart": 1, "rowEnd": 2, "colStart": 2, "colEnd": 3},
                "values": [[440]],
            }
        ],
    )
    diff = diff_xlsx_packages(raw, exported)
    assert diff.preserved_chart_parts is True
    assert diff.preserved_drawing_parts is True

    reloaded = openpyxl.load_workbook(io.BytesIO(exported))
    assert reloaded["图表页"]["C2"].value == 440
    assert len(reloaded["图表页"]._charts) == 1


def test_fixture_7_comments_freeze_panes_widths_and_conditional_formatting() -> None:
    """Fixture 7: Comments, freeze panes, column widths, row heights, and conditional formatting survive."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "审阅表"
    ws["A1"] = "指标"
    ws["B1"] = "数值"
    ws["A2"] = "毛利率"
    ws["B2"] = 0.25
    ws["B2"].comment = Comment("审计批注：请核对", "Reviewer")
    ws.freeze_panes = "B2"
    ws.column_dimensions["A"].width = 24.5
    ws.row_dimensions[2].height = 28.0
    red_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
    ws.conditional_formatting.add("B2:B10", CellIsRule(operator="lessThan", formula=["0.2"], fill=red_fill))
    raw = _wb_to_bytes(wb)

    exported = patch_xlsx_bytes(
        raw,
        [
            {
                "action": "xlsx.set_values",
                "range": {"sheetId": "审阅表", "rowStart": 1, "rowEnd": 2, "colStart": 1, "colEnd": 2},
                "values": [[0.18]],
            }
        ],
    )
    diff = diff_xlsx_packages(raw, exported)
    assert diff.preserved_comments is True

    reloaded = openpyxl.load_workbook(io.BytesIO(exported))
    rws = reloaded["审阅表"]
    assert rws["B2"].value == 0.18
    assert rws["B2"].comment is not None
    assert "审计批注" in rws["B2"].comment.text
    assert rws.freeze_panes == "B2"
    assert rws.column_dimensions["A"].width == pytest.approx(24.5, rel=1e-2)
    assert rws.row_dimensions[2].height == pytest.approx(28.0, rel=1e-2)
    assert len(list(rws.conditional_formatting)) == 1


def test_fixture_8_large_10k_cell_workbook_benchmark() -> None:
    """Fixture 8: 10,000-cell workbook inspect + differential patch completes well under gate budget."""
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet("大表")
    for r in range(500):
        for c in range(20):
            ws.write_number(r, c, r * 20 + c)
    wb.close()
    raw = buf.getvalue()

    t0 = time.perf_counter()
    report = inspect_xlsx_package(raw)
    exported = patch_xlsx_bytes(
        raw,
        [
            {
                "action": "xlsx.set_values",
                "range": {"sheetId": "大表", "rowStart": 499, "rowEnd": 500, "colStart": 19, "colEnd": 20},
                "values": [[999999]],
            }
        ],
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert report.editable is True
    assert elapsed_ms < 3000.0, f"10k-cell inspect+patch took {elapsed_ms:.1f}ms"
    reloaded = openpyxl.load_workbook(io.BytesIO(exported))
    assert reloaded["大表"]["T500"].value == 999999
    assert reloaded["大表"]["A1"].value == 0


def _clone_zip_with_extra(base_bytes: bytes, extra: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_bytes), "r") as zin:
        entries = {name: zin.read(name) for name in zin.namelist()}
    entries.update(extra)
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name, data in entries.items():
            zout.writestr(name, data)
    return buf.getvalue()


def test_fixture_9_security_and_readonly_feature_gates() -> None:
    """Fixture 9: Encrypted, macro, external links, pivot, signatures, protection, array formulas, XXE, zip bomb."""
    base = _build_fixture_1_hero_regional_report()

    # 1. Encrypted OLE2 package
    enc_report = inspect_xlsx_package(OLE2_MAGIC + b"\x00" * 512)
    assert enc_report.editable is False
    assert "encrypted_package" in enc_report.read_only_reasons

    # 2. Macro, external link, pivot table, digital signature
    for extra_part, expected_reason in [
        ("xl/vbaProject.bin", "vba_macros"),
        ("xl/externalLinks/externalLink1.xml", "external_links"),
        ("xl/pivotTables/pivotTable1.xml", "pivot_tables"),
        ("_xmlsignatures/sig1.xml", "digital_signature"),
    ]:
        mutated = _clone_zip_with_extra(base, {extra_part: b"dummy"})
        rep = inspect_xlsx_package(mutated)
        assert rep.editable is False
        assert expected_reason in rep.read_only_reasons
        with pytest.raises(OfficeContractError) as exc_info:
            patch_xlsx_bytes(
                mutated,
                [
                    {
                        "action": "xlsx.set_values",
                        "range": {"sheetId": "华东区", "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
                        "values": [[1]],
                    }
                ],
            )
        assert exc_info.value.problem.code == "UNSUPPORTED"

    # 3. Workbook protection, sheet protection & array formula
    wb_locked = openpyxl.Workbook()
    wb_locked.security.lockStructure = True
    wb_locked_rep = inspect_xlsx_package(_wb_to_bytes(wb_locked))
    assert wb_locked_rep.editable is False
    assert "workbook_protection" in wb_locked_rep.read_only_reasons

    wb_prot = openpyxl.Workbook()
    ws_prot = wb_prot.active
    assert ws_prot is not None
    ws_prot.protection.sheet = True
    prot_rep = inspect_xlsx_package(_wb_to_bytes(wb_prot))
    assert prot_rep.editable is False
    assert "sheet_protection" in prot_rep.read_only_reasons

    with zipfile.ZipFile(io.BytesIO(base), "r") as zin:
        ws_bytes = zin.read("xl/worksheets/sheet1.xml")
    array_ws = ws_bytes.replace(b"<f>SUM(C4:C7)</f>", b'<f t="array" ref="C8:C8">SUM(C4:C7)</f>')
    arr_rep = inspect_xlsx_package(_clone_zip_with_extra(base, {"xl/worksheets/sheet1.xml": array_ws}))
    assert arr_rep.editable is False
    assert "array_or_dynamic_formula" in arr_rep.read_only_reasons

    # 4. XXE / DOCTYPE injection
    xxe_wb = _clone_zip_with_extra(
        base,
        {"xl/workbook.xml": b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "pwn">]><workbook/>'},
    )
    with pytest.raises(OfficeContractError) as xxe_exc:
        inspect_xlsx_package(xxe_wb)
    assert xxe_exc.value.problem.code == "INVALID_REQUEST"

    # 5. Zip bomb (>100:1 compression ratio on >64KiB entry)
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", b"0" * (2 * 1024 * 1024))
    with pytest.raises(OfficeContractError) as bomb_exc:
        inspect_xlsx_package(bomb_buf.getvalue())
    assert bomb_exc.value.problem.code == "LIMIT_EXCEEDED"

    # 6. Path traversal inside ZIP
    trav_buf = io.BytesIO()
    with zipfile.ZipFile(trav_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("../escape.xml", b"<x/>")
    with pytest.raises(OfficeContractError) as trav_exc:
        inspect_xlsx_package(trav_buf.getvalue())
    assert trav_exc.value.problem.code == "INVALID_REQUEST"
