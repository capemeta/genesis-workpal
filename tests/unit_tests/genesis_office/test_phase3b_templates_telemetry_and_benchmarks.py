"""Tests for Phase 3B (PPTX layout/slide ops & chart consistency), Blank Templates (§9),
Sanitized Telemetry (§10), and Cross-Format Large-File Benchmarks (§10-11).
"""

from __future__ import annotations

import io
import json
from pathlib import Path
import time
import zipfile
from typing import Any
from urllib.parse import urlparse

import docx
import openpyxl
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches
import pytest

from jiuwenswarm.genesis_office.contract import OfficeContractError
from jiuwenswarm.genesis_office.docx_package import (
    hydrate_docx_document,
    inspect_docx_package,
    patch_docx_bytes,
)
from jiuwenswarm.genesis_office.feature_flags import (
    set_office_flag_overrides_for_testing,
)
from jiuwenswarm.genesis_office.pdf_package import (
    extract_pdf_region,
    inspect_pdf_document,
    render_pdf_page_png,
    search_pdf_document,
)
from jiuwenswarm.genesis_office.pptx_package import (
    hydrate_pptx_presentation,
    inspect_pptx_package,
    patch_pptx_bytes,
)
from jiuwenswarm.genesis_office.router import (
    dispatch_genesis_office_request,
    reset_office_services_for_testing,
)
from jiuwenswarm.genesis_office.telemetry import get_office_telemetry
from jiuwenswarm.genesis_office.templates import generate_blank_office_bytes
from jiuwenswarm.genesis_office.workbook_model import hydrate_xlsx_workbook
from jiuwenswarm.genesis_office.xlsx_package import inspect_xlsx_package, patch_xlsx_bytes


class _FakeHttpHandler:
    """Minimal in-memory HTTP handler mirroring app_web.py RequestHandler."""

    def __init__(
        self,
        *,
        method: str,
        path: str,
        project_root: Path,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.command = method
        self.path = path
        self.project_root = project_root
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else b""
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        base_headers = {
            "Host": "127.0.0.1:19199",
            "Origin": "http://127.0.0.1:19199",
            "Content-Length": str(len(raw)),
        }
        if headers:
            base_headers.update(headers)
        self.headers = base_headers
        self.status: int | None = None
        self.resp_headers: dict[str, str] = {}

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, key: str, value: str) -> None:
        self.resp_headers[key] = value

    def end_headers(self) -> None:
        pass

    def json_body(self) -> dict[str, Any]:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


def _dispatch(
    project_root: Path,
    method: str,
    url_path: str,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    handler = _FakeHttpHandler(
        method=method,
        path=url_path,
        project_root=project_root,
        body=body,
        headers=headers,
    )
    handled = dispatch_genesis_office_request(handler, urlparse(url_path))
    assert handled is True
    assert handler.status is not None
    return handler.status, handler.json_body(), handler.resp_headers


def _build_two_slide_pptx_with_notes_and_chart() -> bytes:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    s1 = prs.slides.add_slide(blank)
    tb1 = s1.shapes.add_textbox(Inches(1.0), Inches(0.8), Inches(8.0), Inches(1.2))
    tb1.text_frame.text = "第一页标题"
    tb2 = s1.shapes.add_textbox(Inches(1.0), Inches(2.4), Inches(5.0), Inches(1.0))
    tb2.text_frame.text = "待删除文本框"
    s1.notes_slide.notes_text_frame.text = "第一页备注内容"

    s2 = prs.slides.add_slide(blank)
    tb3 = s2.shapes.add_textbox(Inches(1.0), Inches(0.8), Inches(8.0), Inches(1.0))
    tb3.text_frame.text = "第二页数据图表"
    chart_data = CategoryChartData()
    chart_data.categories = ["Q1", "Q2", "Q3"]
    chart_data.add_series("Revenue", (10, 20, 35))
    s2.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1.0), Inches(2.0), Inches(6.0), Inches(4.0), chart_data)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _build_minimal_pdf(page_count: int) -> bytes:
    """Build a valid multi-page searchable PDF without external writer dependencies."""
    objects: list[bytes] = []
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")

    page_obj_nums = [3 + i * 2 for i in range(page_count)]
    kids_str = " ".join(f"{n} 0 R" for n in page_obj_nums).encode("ascii")
    font_obj_num = 3 + page_count * 2
    objects.append(b"2 0 obj\n<< /Type /Pages /Kids [" + kids_str + f"] /Count {page_count} >>\nendobj\n".encode("ascii"))

    for i, page_num in enumerate(page_obj_nums, start=1):
        content_num = page_num + 1
        stream_text = f"BT /F1 14 Tf 72 720 Td (WorkPal Benchmark Page {i} Revenue Metric {i * 100}) Tj ET".encode("ascii")
        objects.append(
            f"{page_num} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_obj_num} 0 R >> >> /Contents {content_num} 0 R >>\nendobj\n".encode("ascii")
        )
        objects.append(
            f"{content_num} 0 obj\n<< /Length {len(stream_text)} >>\nstream\n".encode("ascii")
            + stream_text
            + b"\nendstream\nendobj\n"
        )

    objects.append(f"{font_obj_num} 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n".encode("ascii"))

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return buf.getvalue()


def test_pptx_phase3b_move_resize_add_delete_duplicate_and_delete_slide(tmp_path: Path) -> None:
    """Phase 3B full roundtrip: layoutOps + slideOps + HTTP save + python-pptx reopening."""
    reset_office_services_for_testing()
    set_office_flag_overrides_for_testing(None)
    deck_path = tmp_path / "phase3b.pptx"
    deck_path.write_bytes(_build_two_slide_pptx_with_notes_and_chart())

    status, opened, headers = _dispatch(tmp_path, "POST", "/api/genesis/office/sessions", {"path": "phase3b.pptx"})
    assert status == 200
    binding = opened["session"]["binding"]
    doc_id = binding["documentId"]
    etag = headers["ETag"]
    slides = opened["presentation"]["slides"]
    assert len(slides) == 2

    s1_shapes = slides[0]["shapes"]
    title_shape = next(s for s in s1_shapes if "第一页标题" in s["text"])
    del_shape = next(s for s in s1_shapes if "待删除文本框" in s["text"])
    chart_shape = next(s for s in slides[1]["shapes"] if s["kind"] == "chart")

    # Protected chart cannot be deleted
    with pytest.raises(OfficeContractError) as exc_info:
        patch_pptx_bytes(
            deck_path.read_bytes(),
            [],
            layout_ops=[{"op": "delete_shape", "slideId": "slide_2", "shapeId": chart_shape["shapeId"]}],
        )
    assert exc_info.value.problem.code in {"INVALID_REQUEST", "NOT_ALLOWED"}

    # Execute combined Phase 3B HTTP differential save:
    # - duplicate slide_1 -> slide_dup_1 and edit title independently on slide_dup_1
    # - move_resize title_shape on slide_1
    # - add_textbox on slide_1
    # - delete_shape del_shape on slide_1
    save_status, saved, save_headers = _dispatch(
        tmp_path,
        "POST",
        f"/api/genesis/office/documents/{doc_id}/save",
        {
            "binding": binding,
            "operationId": "op_3b_save_1",
            "snapshotRevision": 1,
            "baseFileVersion": opened["session"]["fileVersion"],
            "changes": [
                {
                    "action": "pptx.set_text",
                    "shape": {
                        "slideId": "slide_dup_1",
                        "shapeId": title_shape["shapeId"],
                        "textDigest": title_shape["textDigest"],
                    },
                    "text": "复制页独立修改标题",
                }
            ],
            "styleUpdates": [],
            "layoutOps": [
                {
                    "op": "move_resize",
                    "slideId": "slide_1",
                    "shapeId": title_shape["shapeId"],
                    "x": 0.20,
                    "y": 0.15,
                    "width": 0.60,
                    "height": 0.22,
                },
                {
                    "op": "add_textbox",
                    "slideId": "slide_1",
                    "x": 0.12,
                    "y": 0.72,
                    "width": 0.50,
                    "height": 0.15,
                    "text": "新增批注框 3B",
                    "style": {"bold": True, "fontSize": 18, "textColor": "#2563EB"},
                },
                {
                    "op": "delete_shape",
                    "slideId": "slide_1",
                    "shapeId": del_shape["shapeId"],
                },
            ],
            "slideOps": [
                {"op": "duplicate_slide", "slideId": "slide_1", "newSlideId": "slide_dup_1"},
            ],
        },
        headers={"If-Match": etag},
    )
    assert save_status == 200
    assert saved["presentation"]["slideCount"] == 3
    new_etag = save_headers["ETag"]

    # Reopen saved PPTX with python-pptx to verify 100% OOXML validity (rels, Content_Types, notesSlide stripped)
    prs = Presentation(io.BytesIO(deck_path.read_bytes()))
    assert len(prs.slides) == 3

    # Verify slide 1 moved/resized, added new box, deleted old box
    s1_texts = [sh.text_frame.text for sh in prs.slides[0].shapes if sh.has_text_frame]
    assert "第一页标题" in s1_texts
    assert "新增批注框 3B" in s1_texts
    assert "待删除文本框" not in s1_texts
    moved_sh = next(sh for sh in prs.slides[0].shapes if sh.has_text_frame and sh.text_frame.text == "第一页标题")
    assert abs(moved_sh.left / prs.slide_width - 0.20) < 0.01
    assert abs(moved_sh.width / prs.slide_width - 0.60) < 0.01

    # Verify duplicated slide 2 has independent edited title AND does NOT share slide 1's notesSlide rel
    s2_texts = [sh.text_frame.text for sh in prs.slides[1].shapes if sh.has_text_frame]
    assert "复制页独立修改标题" in s2_texts
    with zipfile.ZipFile(io.BytesIO(deck_path.read_bytes()), "r") as zf:
        dup_rels = zf.read("ppt/slides/_rels/slide3.xml.rels").decode("utf-8")
        assert "notesSlide" not in dup_rels

    # Verify delete_slide works and deleting the last remaining slide is rejected
    del_status, del_res, _ = _dispatch(
        tmp_path,
        "POST",
        f"/api/genesis/office/documents/{doc_id}/save",
        {
            "binding": binding,
            "operationId": "op_3b_del_slides",
            "snapshotRevision": 2,
            "baseFileVersion": saved["saved"]["fileVersion"],
            "changes": [],
            "styleUpdates": [],
            "slideOps": [
                {"op": "delete_slide", "slideId": "slide_2"},
                {"op": "delete_slide", "slideId": "slide_3"},
            ],
        },
        headers={"If-Match": new_etag},
    )
    assert del_status == 200
    assert del_res["presentation"]["slideCount"] == 1

    # Deleting the final slide must fail cleanly with office.pptx.cannotDeleteLastSlide
    with pytest.raises(OfficeContractError) as last_exc:
        patch_pptx_bytes(
            deck_path.read_bytes(),
            [],
            slide_ops=[{"op": "delete_slide", "slideId": "slide_1"}],
        )
    assert last_exc.value.problem.detail_key == "office.pptx.cannotDeleteLastSlide"


def test_pptx_chart_embedded_workbook_consistency_detection() -> None:
    """Detect external chart links and shared embedded workbooks across multiple charts (§8.3)."""
    base_bytes = _build_two_slide_pptx_with_notes_and_chart()

    # Baseline single chart with its own embedded workbook is consistent
    base_report = inspect_pptx_package(base_bytes)
    assert base_report.chart_count == 1
    assert base_report.chart_consistency_issues == ()
    base_pres = hydrate_pptx_presentation(base_bytes)
    chart_sh = next(sh for sh in base_pres["slides"][1]["shapes"] if sh["kind"] == "chart")
    assert chart_sh["chartMeta"]["consistent"] is True

    # Inject external workbook link relationship into chart1.xml.rels
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_bytes), "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "ppt/charts/_rels/chart1.xml.rels":
                data = data.replace(b'Target="../embeddings/', b'TargetMode="External" Target="https://example.com/')
            zout.writestr(info, data)
    ext_bytes = out.getvalue()
    ext_report = inspect_pptx_package(ext_bytes)
    assert any("external_chart_link" in issue for issue in ext_report.chart_consistency_issues)
    ext_pres = hydrate_pptx_presentation(ext_bytes)
    ext_chart = next(sh for sh in ext_pres["slides"][1]["shapes"] if sh["kind"] == "chart")
    assert ext_chart["chartMeta"]["consistent"] is False
    assert ext_chart["chartMeta"]["hasExternalLink"] is True

    # Also verify shared embedded workbook detection when two slides reference the same chart workbook
    prs2 = Presentation()
    prs2.slide_width = Inches(13.333)
    prs2.slide_height = Inches(7.5)
    blank = prs2.slide_layouts[6]
    for title_txt in ("Chart A", "Chart B"):
        sl = prs2.slides.add_slide(blank)
        cd = CategoryChartData()
        cd.categories = ["A", "B"]
        cd.add_series(title_txt, (1, 2))
        sl.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1), Inches(5), Inches(3), cd)
    buf2 = io.BytesIO()
    prs2.save(buf2)
    shared_out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf2.getvalue()), "r") as zin, zipfile.ZipFile(shared_out, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "ppt/charts/_rels/chart2.xml.rels":
                data = data.replace(b"Microsoft_Excel_Sheet2.xlsx", b"Microsoft_Excel_Sheet1.xlsx")
                data = data.replace(b"Microsoft_Excel_Worksheet2.xlsx", b"Microsoft_Excel_Worksheet1.xlsx")
            zout.writestr(info, data)
    shared_report = inspect_pptx_package(shared_out.getvalue())
    assert any("shared_embedded_workbook" in issue for issue in shared_report.chart_consistency_issues)


def test_blank_document_creation_all_formats_collision_and_flags(tmp_path: Path) -> None:
    """Create blank .xlsx / .docx / .pptx templates cleanly without overwriting existing files (§9)."""
    reset_office_services_for_testing()
    set_office_flag_overrides_for_testing(None)

    # 1. Create xlsx, docx, pptx in workspace
    for fmt, expected_ext in (("xlsx", ".xlsx"), ("docx", ".docx"), ("pptx", ".pptx")):
        status, res, _ = _dispatch(
            tmp_path,
            "POST",
            "/api/genesis/office/create",
            {"format": fmt, "source": "workspace", "folder": "docs", "name": "季度计划"},
        )
        assert status == 200
        created = res["created"]
        assert created["name"] == f"季度计划{expected_ext}"
        assert created["path"] == f"docs/季度计划{expected_ext}"
        file_bytes = (tmp_path / created["path"]).read_bytes()
        assert len(file_bytes) == created["size"]

        # Verify each template is immediately editable and opens cleanly in native parsers
        if fmt == "xlsx":
            assert inspect_xlsx_package(file_bytes).editable is True
            wb = openpyxl.load_workbook(io.BytesIO(file_bytes))
            assert "Sheet1" in wb.sheetnames
        elif fmt == "docx":
            assert inspect_docx_package(file_bytes).editable is True
            d = docx.Document(io.BytesIO(file_bytes))
            assert len(d.paragraphs) >= 1
        else:
            assert inspect_pptx_package(file_bytes).editable is True
            p = Presentation(io.BytesIO(file_bytes))
            assert len(p.slides) == 1

    # 2. Collision auto-increments without overwriting existing file
    orig_path = tmp_path / "docs/季度计划.xlsx"
    orig_marker = orig_path.read_bytes()
    s2, res2, _ = _dispatch(
        tmp_path,
        "POST",
        "/api/genesis/office/create",
        {"format": "xlsx", "source": "workspace", "folder": "docs", "name": "季度计划"},
    )
    assert s2 == 200
    assert res2["created"]["name"] == "季度计划 (2).xlsx"
    assert orig_path.read_bytes() == orig_marker

    # 3. Path traversal rejected
    s_bad, _, _ = _dispatch(
        tmp_path,
        "POST",
        "/api/genesis/office/create",
        {"format": "docx", "source": "workspace", "folder": "../escape", "name": "bad"},
    )
    assert s_bad == 403

    # 4. Feature flag gate blocks disabled format
    set_office_flag_overrides_for_testing({"office.slides": False})
    try:
        s_flag, body_flag, _ = _dispatch(
            tmp_path,
            "POST",
            "/api/genesis/office/create",
            {"format": "pptx", "source": "workspace", "name": "blocked"},
        )
        assert s_flag == 403
        assert body_flag["error"]["detail_key"] == "office.error.featureDisabled"
    finally:
        set_office_flag_overrides_for_testing(None)


def test_sanitized_telemetry_drops_pii_and_aggregates_metrics(tmp_path: Path) -> None:
    """Telemetry strictly allowlists operational metadata and NEVER stores raw PII (§10)."""
    reset_office_services_for_testing()
    telemetry = get_office_telemetry()
    telemetry.clear()

    secret_path = "/Users/alice/secret_salary_2026.xlsx"
    secret_text = "CONFIDENTIAL_BOARD_MERGER_TEXT"
    secret_formula = "=SUM(B2:B99)*0.42"
    secret_session = "ses_raw_secret_identifier_999"

    s_post, body_post, _ = _dispatch(
        tmp_path,
        "POST",
        "/api/genesis/office/telemetry",
        {
            "event": "save",
            "format": "xlsx",
            "durationMs": 42.5,
            "sizeBucket": "100KB-1MB",
            "outcome": "ok",
            "sessionId": secret_session,
            # Adversarial PII fields that MUST be stripped:
            "path": secret_path,
            "fileName": "secret_salary_2026.xlsx",
            "text": secret_text,
            "formula": secret_formula,
            "selection": "Sheet1!A1:D10",
            "summary": "Modified executive compensation",
        },
    )
    assert s_post == 200
    rec = body_post["recorded"]
    assert rec["event"] == "save"
    assert rec["format"] == "xlsx"
    assert rec["durationMs"] == 42.5
    assert rec["sessionHash"] != secret_session
    assert len(rec["sessionHash"]) == 12

    s_get, metrics_body, _ = _dispatch(tmp_path, "GET", "/api/genesis/office/metrics?includeRecent=1")
    assert s_get == 200
    serialized = json.dumps(metrics_body, ensure_ascii=False)
    for forbidden in (secret_path, secret_text, secret_formula, secret_session, "executive compensation"):
        assert forbidden not in serialized

    xlsx_metrics = metrics_body["metrics"]["byFormat"]["xlsx"]
    assert xlsx_metrics["saveCount"] >= 1
    assert xlsx_metrics["saveSuccessRate"] == 1.0
    assert xlsx_metrics["saveLatencyMs"]["p50"] == 42.5


def test_cross_format_large_file_benchmarks_section_10() -> None:
    """Verify §10 large-file performance targets across all 4 formats:
    - 10,000-cell Excel (.xlsx)
    - 50-page Word (.docx)
    - 30-page PPT (.pptx)
    - 20-page PDF (.pdf)
    """
    # 1. 10,000-cell Excel (1,000 rows x 10 cols)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bench"
    for r in range(1, 1001):
        ws.append([f"Row{r}-C{c}" if c == 1 else r * c for c in range(1, 11)])
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)
    xlsx_bytes = xlsx_buf.getvalue()

    t0 = time.perf_counter()
    hydrated_xlsx = hydrate_xlsx_workbook(xlsx_bytes)
    t_xlsx_hydrate = time.perf_counter() - t0
    assert len(hydrated_xlsx["sheets"]) == 1
    assert t_xlsx_hydrate < 8.0

    t0 = time.perf_counter()
    patched_xlsx = patch_xlsx_bytes(
        xlsx_bytes,
        [
            {
                "action": "xlsx.set_values",
                "range": {"sheetId": hydrated_xlsx["sheets"][0]["sheetId"], "rowStart": 0, "rowEnd": 1, "colStart": 0, "colEnd": 1},
                "values": [["BenchUpdated"]],
            }
        ],
    )
    t_xlsx_patch = time.perf_counter() - t0
    assert t_xlsx_patch < 8.0
    assert openpyxl.load_workbook(io.BytesIO(patched_xlsx))["Bench"]["A1"].value == "BenchUpdated"

    # 2. 50-page Word (~250 paragraphs)
    d = docx.Document()
    for i in range(250):
        if i % 5 == 0:
            d.add_heading(f"第 {i // 5 + 1} 节 业务分析", level=2)
        else:
            d.add_paragraph(f"第 {i} 段基准测试正文，包含多段业务指标数据与复核说明。")
    docx_buf = io.BytesIO()
    d.save(docx_buf)
    docx_bytes = docx_buf.getvalue()

    t0 = time.perf_counter()
    hydrated_docx = hydrate_docx_document(docx_bytes)
    t_docx_hydrate = time.perf_counter() - t0
    assert hydrated_docx["paragraphCount"] == 250
    assert t_docx_hydrate < 4.0

    first_para = hydrated_docx["blocks"][0]
    t0 = time.perf_counter()
    patched_docx = patch_docx_bytes(
        docx_bytes,
        [
            {
                "action": "docx.replace_text",
                "span": {
                    "partId": first_para["partId"],
                    "paragraphId": first_para["id"],
                    "startUtf16": 0,
                    "endUtf16": first_para["utf16Length"],
                    "textDigest": first_para["textDigest"],
                },
                "text": "第 1 节 更新后的业务分析",
            }
        ],
    )
    t_docx_patch = time.perf_counter() - t0
    assert t_docx_patch < 4.0
    assert docx.Document(io.BytesIO(patched_docx)).paragraphs[0].text == "第 1 节 更新后的业务分析"

    # 3. 30-page PPT
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    for i in range(1, 31):
        sl = prs.slides.add_slide(blank)
        tb = sl.shapes.add_textbox(Inches(0.8), Inches(0.8), Inches(10.0), Inches(1.2))
        tb.text_frame.text = f"第 {i} 页 季度复盘汇报"
        body = sl.shapes.add_textbox(Inches(0.8), Inches(2.2), Inches(10.0), Inches(3.5))
        body.text_frame.text = f"核心结论 {i}：营收与毛利稳步增长。"
    pptx_buf = io.BytesIO()
    prs.save(pptx_buf)
    pptx_bytes = pptx_buf.getvalue()

    t0 = time.perf_counter()
    hydrated_pptx = hydrate_pptx_presentation(pptx_bytes)
    t_pptx_hydrate = time.perf_counter() - t0
    assert hydrated_pptx["slideCount"] == 30
    assert t_pptx_hydrate < 4.0

    target_sh = hydrated_pptx["slides"][0]["shapes"][0]
    t0 = time.perf_counter()
    patched_pptx = patch_pptx_bytes(
        pptx_bytes,
        [
            {
                "action": "pptx.set_text",
                "shape": {
                    "slideId": "slide_1",
                    "shapeId": target_sh["shapeId"],
                    "textDigest": target_sh["textDigest"],
                },
                "text": "第 1 页 更新版季度复盘",
            }
        ],
        slide_ops=[{"op": "duplicate_slide", "slideId": "slide_30"}],
    )
    t_pptx_patch = time.perf_counter() - t0
    assert t_pptx_patch < 4.0
    reopened_prs = Presentation(io.BytesIO(patched_pptx))
    assert len(reopened_prs.slides) == 31

    # 4. 20-page PDF
    pdf_bytes = _build_minimal_pdf(20)
    t0 = time.perf_counter()
    pdf_report, pdf_meta = inspect_pdf_document(pdf_bytes)
    t_pdf_inspect = time.perf_counter() - t0
    assert pdf_report.editable is False
    assert pdf_meta["pageCount"] == 20
    assert t_pdf_inspect < 3.0

    t0 = time.perf_counter()
    png_bytes = render_pdf_page_png(pdf_bytes, 1, scale=1.5)
    t_pdf_render = time.perf_counter() - t0
    assert png_bytes.startswith(b"\x89PNG")
    assert t_pdf_render < 3.0

    region = extract_pdf_region(pdf_bytes, 1, [0.0, 0.0, 1.0, 0.3], include_image=True)
    assert "Benchmark Page 1" in region["text"]
    search_res = search_pdf_document(pdf_bytes, "Page 15")
    assert search_res["totalHits"] >= 1
