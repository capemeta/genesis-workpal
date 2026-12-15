"""Tests for Phase 2B read-only PDF Study & Citation engine, router endpoints, and feature flag."""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from PIL import Image
import pytest

from jiuwenswarm.genesis_office.contract import OfficeContractError
from jiuwenswarm.genesis_office.feature_flags import set_office_flag_overrides_for_testing
from jiuwenswarm.genesis_office.pdf_package import (
    extract_pdf_page_text_spans,
    extract_pdf_region,
    inspect_pdf_document,
    render_pdf_page_png,
    search_pdf_document,
)
from jiuwenswarm.genesis_office.router import (
    dispatch_genesis_office_request,
    reset_office_services_for_testing,
)


def _build_two_page_pdf_bytes() -> bytes:
    """Build a valid, self-contained 2-page PDF with distinct top/bottom lines per page."""
    objs: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    # 1: Catalog, 2: Pages
    add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")
    add_obj(b"<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>")

    # Page 1: top headline at y=720, bottom footnote at y=120
    stream1 = b"BT /F1 18 Tf 72 720 Td (Revenue Growth Summary 2026) Tj 0 -600 Td (Confidential Footer Page One) Tj ET"
    add_obj(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>")
    add_obj(f"<< /Length {len(stream1)} >>\nstream\n".encode("ascii") + stream1 + b"\nendstream")
    add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    # Page 2: rotated 90 degrees with distinct keyword
    stream2 = b"BT /F1 16 Tf 72 700 Td (Second Page Risk Analysis Matrix) Tj ET"
    add_obj(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Rotate 90 /Contents 7 0 R /Resources << /Font << /F1 5 0 R >> >> >>")
    add_obj(f"<< /Length {len(stream2)} >>\nstream\n".encode("ascii") + stream2 + b"\nendstream")

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def test_pdf_inspect_render_spans_bounded_region_and_search() -> None:
    pdf_bytes = _build_two_page_pdf_bytes()

    report, meta = inspect_pdf_document(pdf_bytes)
    assert report.editable is False
    assert report.page_count == 2
    assert report.searchable is True
    assert meta["pageCount"] == 2
    assert len(meta["pages"]) == 2
    # Page 2 has /Rotate 90 so display width/height swap (792 x 612)
    assert meta["pages"][0]["widthPt"] == pytest.approx(612.0)
    assert meta["pages"][1]["widthPt"] == pytest.approx(792.0)

    # Render page 1 to PNG
    png = render_pdf_page_png(pdf_bytes, 1, scale=1.0)
    assert png.startswith(b"\x89PNG")
    img = Image.open(io.BytesIO(png))
    assert img.size == (612, 792)

    # Positioned text spans on page 1
    spans_res = extract_pdf_page_text_spans(pdf_bytes, 1)
    assert spans_res["page"] == 1
    assert spans_res["spanCount"] >= 2
    joined = " ".join(sp["text"] for sp in spans_res["spans"])
    assert "Revenue Growth Summary 2026" in joined
    assert "Confidential Footer Page One" in joined

    # Strictly bounded top-band region extraction MUST NOT include the bottom footer of page 1
    top_region = extract_pdf_region(pdf_bytes, 1, [0.05, 0.02, 0.95, 0.22], include_image=True, render_scale=1.5)
    assert top_region["page"] == 1
    assert "Revenue Growth Summary 2026" in top_region["text"]
    assert "Confidential Footer" not in top_region["text"]
    assert top_region["isLikelyImageOnly"] is False
    assert top_region["cropDataUrl"].startswith("data:image/png;base64,")
    cropped_bytes = base64.b64decode(top_region["cropBase64"])
    assert cropped_bytes.startswith(b"\x89PNG")

    # Empty middle margin -> image-only indicator
    empty_region = extract_pdf_region(pdf_bytes, 1, [0.1, 0.4, 0.4, 0.55], include_image=False)
    assert empty_region["text"] == ""
    assert empty_region["isLikelyImageOnly"] is True
    assert "cropBase64" not in empty_region

    # Rotated page 2 span extraction & search
    p2_spans = extract_pdf_page_text_spans(pdf_bytes, 2)
    assert any("Risk Analysis" in sp["text"] for sp in p2_spans["spans"])

    search_res = search_pdf_document(pdf_bytes, "Risk Analysis")
    assert search_res["totalHits"] == 1
    assert search_res["hits"][0]["page"] == 2
    assert len(search_res["hits"][0]["rects"]) >= 1

    # Corrupt bytes & invalid page/box rejected cleanly
    with pytest.raises(OfficeContractError) as exc_corrupt:
        inspect_pdf_document(b"not a pdf")
    assert exc_corrupt.value.problem.code == "UNSUPPORTED"

    with pytest.raises(OfficeContractError) as exc_page:
        render_pdf_page_png(pdf_bytes, 99)
    assert exc_page.value.problem.code == "INVALID_REQUEST"

    with pytest.raises(OfficeContractError) as exc_box:
        extract_pdf_region(pdf_bytes, 1, [0.8, 0.2, 0.2, 0.5])
    assert exc_box.value.problem.code == "INVALID_REQUEST"


def test_pdf_study_http_endpoints_readonly_enforcement_and_feature_flag(tmp_path: Path) -> None:
    reset_office_services_for_testing()
    set_office_flag_overrides_for_testing({"office.pdfStudy": True, "office.editor": True, "office.sheet": True})

    pdf_file = tmp_path / "quarterly_report.pdf"
    pdf_file.write_bytes(_build_two_page_pdf_bytes())

    class _Handler(BaseHTTPRequestHandler):
        project_root = tmp_path

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _handle(self) -> None:
            parsed = urlparse(self.path)
            if not dispatch_genesis_office_request(self, parsed):
                self.send_error(404)

        do_GET = _handle
        do_POST = _handle
        do_PUT = _handle
        do_DELETE = _handle

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _req(method: str, path: str, body: dict | None = None, headers: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req_headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
        if headers:
            req_headers.update(headers)
        req = Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=req_headers)
        with urlopen(req, timeout=5) as resp:
            return resp.status, resp.headers, resp.read()

    try:
        # 1. Open read-only PDF study session
        status, _hdrs, raw = _req(
            "POST",
            "/api/genesis/office/sessions",
            {"path": "quarterly_report.pdf", "source": "workspace", "associationId": "chat_pdf_1"},
        )
        assert status == 200
        opened = json.loads(raw.decode("utf-8"))
        assert opened["session"]["format"] == "pdf"
        assert opened["session"]["scopes"] == ["read", "render"]
        assert opened["session"]["actions"] == []
        assert opened["pdf"]["pageCount"] == 2
        doc_id = opened["session"]["binding"]["documentId"]

        # 2. Fetch rendered page PNG
        st_img, hdr_img, png_bytes = _req(
            "GET",
            f"/api/genesis/office/documents/{doc_id}/pdf/pages/1/image?scale=1.2",
        )
        assert st_img == 200
        assert hdr_img.get("Content-Type") == "image/png"
        assert png_bytes.startswith(b"\x89PNG")

        # 3. Fetch positioned text layer for page 1
        st_txt, _, txt_raw = _req("GET", f"/api/genesis/office/documents/{doc_id}/pdf/pages/1/text")
        assert st_txt == 200
        txt_data = json.loads(txt_raw.decode("utf-8"))
        assert txt_data["spanCount"] >= 2

        # 4. Extract strictly bounded region (top band only)
        st_reg, _, reg_raw = _req(
            "POST",
            f"/api/genesis/office/documents/{doc_id}/pdf/region",
            {"page": 1, "box": [0.05, 0.02, 0.95, 0.22], "includeImage": True},
        )
        assert st_reg == 200
        reg_data = json.loads(reg_raw.decode("utf-8"))["region"]
        assert "Revenue Growth Summary 2026" in reg_data["text"]
        assert "Confidential Footer" not in reg_data["text"]

        # 5. Search across pages
        st_q, _, q_raw = _req("GET", f"/api/genesis/office/documents/{doc_id}/pdf/search?q=Revenue")
        assert st_q == 200
        q_data = json.loads(q_raw.decode("utf-8"))
        assert q_data["totalHits"] == 1
        assert q_data["hits"][0]["page"] == 1

        # 6. Pure read-only invariant: write/save must fail with 403 NOT_ALLOWED
        with pytest.raises(HTTPError) as exc_save:
            _req(
                "POST",
                f"/api/genesis/office/documents/{doc_id}/save",
                {
                    "binding": opened["session"]["binding"],
                    "operationId": "op_illegal_pdf_save",
                    "snapshotRevision": 1,
                    "baseFileVersion": "v1",
                    "changes": [],
                },
                headers={"If-Match": opened["etag"]},
            )
        assert exc_save.value.code == 403

        # 7. Feature flag gate: disabling office.pdfStudy blocks opening new PDF study sessions
        set_office_flag_overrides_for_testing({"office.pdfStudy": False})
        with pytest.raises(HTTPError) as exc_flag:
            _req(
                "POST",
                "/api/genesis/office/sessions",
                {"path": "quarterly_report.pdf", "source": "workspace"},
            )
        assert exc_flag.value.code == 403
        err_body = json.loads(exc_flag.value.read().decode("utf-8"))
        assert err_body["error"]["detail_key"] == "office.error.featureDisabled"
    finally:
        server.shutdown()
        set_office_flag_overrides_for_testing(None)
        reset_office_services_for_testing()
