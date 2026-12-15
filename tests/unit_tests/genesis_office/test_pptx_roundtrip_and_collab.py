"""Tests for Phase 3 PPTX OOXML lossless engine, version compare, HTTP router, and PPTX Agent tools."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import zipfile

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches
import pytest

from jiuwenswarm.genesis_office.agent_tools import (
    GenesisOfficeToolkit,
    resolve_active_office_format,
)
from jiuwenswarm.genesis_office.contract import OfficeContractError
from jiuwenswarm.genesis_office.feature_flags import set_office_flag_overrides_for_testing
from jiuwenswarm.genesis_office.pptx_package import (
    compare_pptx_versions,
    hydrate_pptx_presentation,
    inspect_pptx_package,
    patch_pptx_bytes,
)
from jiuwenswarm.genesis_office.router import (
    dispatch_genesis_office_request,
    reset_office_services_for_testing,
)


def _build_sample_pptx_bytes() -> bytes:
    """Create a real 2-slide 16:9 PPTX with title, body, embedded PNG, table, and speaker notes."""
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Slide 1: Title + Subtitle + Speaker Notes
    slide1 = prs.slides.add_slide(prs.slide_layouts[0])
    slide1.shapes.title.text = "2026 年度业务复盘"
    slide1.placeholders[1].text = "启元 WorkPal 经营分析报告"
    slide1.notes_slide.notes_text_frame.text = "第一页演讲备注：强调同比增幅。"

    # Slide 2: Title + Embedded PNG Image + Table with shaded header
    slide2 = prs.slides.add_slide(prs.slide_layouts[5])
    slide2.shapes.title.text = "核心指标概览"

    img_buf = io.BytesIO()
    Image.new("RGB", (32, 20), color=(37, 99, 235)).save(img_buf, format="PNG")
    img_buf.seek(0)
    slide2.shapes.add_picture(img_buf, Inches(0.8), Inches(1.8), width=Inches(3.2))

    tbl_shape = slide2.shapes.add_table(2, 2, Inches(4.6), Inches(1.8), Inches(6.0), Inches(2.2))
    tbl = tbl_shape.table
    tbl.cell(0, 0).text = "指标"
    tbl.cell(0, 1).text = "数值"
    tbl.cell(0, 0).fill.solid()
    tbl.cell(0, 0).fill.fore_color.rgb = RGBColor(0x1E, 0x3A, 0x8A)
    tbl.cell(1, 0).text = "营收增长"
    tbl.cell(1, 1).text = "+28.5%"

    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def _inject_zip_entry(raw_bytes: bytes, entry_name: str, entry_bytes: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info.filename))
        zout.writestr(entry_name, entry_bytes)
    return out.getvalue()


def test_pptx_inspect_hydrate_lossless_patch_and_compare() -> None:
    sample = _build_sample_pptx_bytes()
    report = inspect_pptx_package(sample)
    assert report.editable is True
    assert report.slide_count == 2
    assert report.editable_shape_count >= 3
    assert report.image_count == 1
    assert report.table_count == 1

    # Macro-bearing PPTX is forced read-only
    macro_deck = _inject_zip_entry(sample, "ppt/vbaProject.bin", b"FAKE_VBA")
    macro_rep = inspect_pptx_package(macro_deck)
    assert macro_rep.editable is False
    assert "office.pptx.reasonMacros" in macro_rep.read_only_reasons

    # Hydrate slides, verify images, tables, cell fill colors, and speaker notes
    pres = hydrate_pptx_presentation(sample)
    assert pres["slideCount"] == 2
    s1, s2 = pres["slides"]
    assert s1["slideId"] == "slide_1"
    assert "第一页演讲备注" in s1["notes"]
    title_shape = next(sh for sh in s1["shapes"] if "2026 年度业务复盘" in sh["text"])
    assert title_shape["editable"] is True

    img_shape = next(sh for sh in s2["shapes"] if sh["kind"] == "image")
    assert img_shape["editable"] is False
    assert (img_shape.get("imageDataUrl") or "").startswith("data:image/png;base64,")

    tbl_shape = next(sh for sh in s2["shapes"] if sh["kind"] == "table")
    assert tbl_shape["editable"] is False
    assert tbl_shape["table"]["rows"][0][0]["bgColor"] == "#1E3A8A"
    assert tbl_shape["table"]["rows"][1][1]["text"] == "+28.5%"

    # Lossless differential patch: edit ONLY slide_1 title + apply style update
    patched = patch_pptx_bytes(
        sample,
        [
            {
                "action": "pptx.set_text",
                "shape": {
                    "slideId": "slide_1",
                    "shapeId": title_shape["shapeId"],
                    "textDigest": title_shape["textDigest"],
                },
                "text": "2026 年度战略经营复盘",
            }
        ],
        style_updates=[
            {
                "slideId": "slide_1",
                "shapeId": title_shape["shapeId"],
                "style": {"bold": True, "textColor": "#2563EB", "fontSize": 32},
            }
        ],
    )

    # Verify untouched slide2 XML and embedded media bytes are 100% BYTE-FOR-BYTE IDENTICAL
    with zipfile.ZipFile(io.BytesIO(sample), "r") as z_orig, zipfile.ZipFile(io.BytesIO(patched), "r") as z_new:
        assert z_orig.read("ppt/slides/slide2.xml") == z_new.read("ppt/slides/slide2.xml")
        media_entries = [n for n in z_orig.namelist() if n.startswith("ppt/media/")]
        assert len(media_entries) == 1
        for m in media_entries:
            assert z_orig.read(m) == z_new.read(m)

    # Re-open patched PPTX with independent python-pptx parser AND compare versions
    reopened = Presentation(io.BytesIO(patched))
    assert reopened.slides[0].shapes.title.text == "2026 年度战略经营复盘"
    assert reopened.slides[1].shapes.title.text == "核心指标概览"

    cmp = compare_pptx_versions(sample, patched)
    assert cmp["format"] == "pptx"
    assert cmp["diffCount"] == 1
    assert cmp["diffs"][0]["slideId"] == "slide_1"
    assert cmp["diffs"][0]["leftText"] == "2026 年度业务复盘"
    assert cmp["diffs"][0]["rightText"] == "2026 年度战略经营复盘"

    # Attempting to patch with stale textDigest must raise STALE_REVISION
    with pytest.raises(OfficeContractError) as exc_stale:
        patch_pptx_bytes(
            patched,
            [
                {
                    "action": "pptx.set_text",
                    "shape": {
                        "slideId": "slide_1",
                        "shapeId": title_shape["shapeId"],
                        "textDigest": title_shape["textDigest"],  # old digest
                    },
                    "text": "should fail",
                }
            ],
        )
    assert exc_stale.value.problem.code == "STALE_REVISION"


@pytest.mark.asyncio
async def test_pptx_http_session_agent_tools_save_compare_and_feature_flag(tmp_path: Path) -> None:
    reset_office_services_for_testing()
    set_office_flag_overrides_for_testing({"office.editor": True, "office.slides": True, "office.aiEdit": True})

    deck_file = tmp_path / "review_deck.pptx"
    deck_file.write_bytes(_build_sample_pptx_bytes())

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
        # 1. Open PPTX editing session
        st, _, raw = _req(
            "POST",
            "/api/genesis/office/sessions",
            {"path": "review_deck.pptx", "source": "workspace", "associationId": "chat_pptx_e2e"},
        )
        assert st == 200
        opened = json.loads(raw.decode("utf-8"))
        assert opened["session"]["format"] == "pptx"
        assert "pptx.set_text" in opened["session"]["actions"]
        binding = opened["session"]["binding"]
        doc_id = binding["documentId"]

        # 2. Dynamic Agent tool format resolution returns 'pptx' & mounts ONLY pptx tools
        assert resolve_active_office_format("chat_pptx_e2e", project_dir=tmp_path) == "pptx"
        toolkit = GenesisOfficeToolkit(session_id="chat_pptx_e2e", project_dir=tmp_path)
        tools = {tool.card.name: tool for tool in toolkit.get_tools("pptx")}
        assert set(tools.keys()) == {"office_get_state", "pptx_read", "pptx_edit"}

        # 3. Agent calls pptx_read and submits pptx_edit proposal (non-blocking, disk untouched)
        read_res = await tools["pptx_read"].invoke({"slideNumbers": [1]})
        assert read_res["slideCount"] == 2
        assert len(read_res["slides"]) == 1
        title_sh = next(sh for sh in read_res["slides"][0]["shapes"] if "2026 年度业务复盘" in sh["text"])

        edit_res = await tools["pptx_edit"].invoke(
            {
                "expectedRevision": 0,
                "summary": "更新封面标题",
                "edits": [
                    {
                        "slideId": "slide_1",
                        "shapeId": title_sh["shapeId"],
                        "oldText": "业务复盘",
                        "newText": "战略增长复盘",
                    }
                ],
            }
        )
        assert edit_res["status"] == "pending_user_confirmation"
        assert edit_res["nextAction"] == "STOP_AND_REPLY_TO_USER"
        # Disk must still hold original text prior to user confirmation & save
        assert Presentation(deck_file).slides[0].shapes.title.text == "2026 年度业务复盘"

        # 4. User confirms grant -> ack -> explicit differential save -> v2
        grant_st, _, grant_raw = _req(
            "POST",
            f"/api/genesis/office/documents/{doc_id}/apply",
            {
                "schemaVersion": 1,
                "type": "office.apply",
                "binding": binding,
                "operationId": "op_apply_pptx_1",
                "expectedRevision": 0,
                "proposalId": edit_res["proposalId"],
                "proposalDigest": edit_res["proposalDigest"],
            },
        )
        assert grant_st == 200
        granted = json.loads(grant_raw.decode("utf-8"))["granted"]

        save_st, _, save_raw = _req(
            "POST",
            f"/api/genesis/office/documents/{doc_id}/save",
            {
                "binding": binding,
                "operationId": "op_save_pptx_1",
                "snapshotRevision": 1,
                "baseFileVersion": "v1",
                "changes": granted["changes"],
                "styleUpdates": [],
            },
            headers={"If-Match": opened["etag"]},
        )
        assert save_st == 200
        saved = json.loads(save_raw.decode("utf-8"))
        assert saved["saved"]["fileVersion"] == "v2"
        assert Presentation(deck_file).slides[0].shapes.title.text == "2026 年度战略增长复盘"

        # 5. Version compare v1 vs current
        cmp_st, _, cmp_raw = _req(
            "GET",
            f"/api/genesis/office/documents/{doc_id}/versions/v1/compare?against=current",
        )
        assert cmp_st == 200
        cmp_data = json.loads(cmp_raw.decode("utf-8"))
        assert cmp_data["format"] == "pptx"
        assert cmp_data["diffCount"] == 1

        # 6. Feature flag gate: disabling office.slides blocks new PPTX edit sessions
        set_office_flag_overrides_for_testing({"office.editor": True, "office.slides": False})
        with pytest.raises(HTTPError) as exc_flag:
            _req(
                "POST",
                "/api/genesis/office/sessions",
                {"path": "review_deck.pptx", "source": "workspace"},
            )
        assert exc_flag.value.code == 403
    finally:
        server.shutdown()
        set_office_flag_overrides_for_testing(None)
        reset_office_services_for_testing()
