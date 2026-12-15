"""Tests for Phase 2A DOCX OOXML engine, lossless patching, Word Agent tools, and AI Collab toggle."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import threading
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import zipfile

import docx
import pytest

from jiuwenswarm.genesis_office.agent_tools import (
    GenesisOfficeToolkit,
    is_ai_collab_enabled_for_session,
    resolve_active_office_format,
)
from jiuwenswarm.genesis_office.contract import OfficeContractError
from jiuwenswarm.genesis_office.docx_package import (
    compare_docx_versions,
    hydrate_docx_document,
    inspect_docx_package,
    patch_docx_bytes,
    text_digest,
    utf16_len,
)
from jiuwenswarm.genesis_office.feature_flags import set_office_flag_overrides_for_testing
from jiuwenswarm.genesis_office.router import (
    dispatch_genesis_office_request,
    reset_office_services_for_testing,
    write_ai_collab_preference,
)


def _build_sample_docx_bytes() -> bytes:
    document = docx.Document()
    document.sections[0].header.paragraphs[0].text = "启元 WorkPal 机密页眉"
    document.add_heading("项目实施方案", level=1)
    document.add_paragraph("本项目计划在第三季度完成核心平台上线，覆盖五个业务部门。")
    document.add_heading("风险与应对", level=2)
    document.add_paragraph("主要风险包括第三方接口稳定性与数据迁移窗口期紧张。")
    tbl = document.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "阶段"
    tbl.cell(0, 1).text = "交付物"
    tbl.cell(1, 0).text = "阶段一"
    tbl.cell(1, 1).text = "需求确认书"
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _inject_zip_entry(raw_bytes: bytes, entry_name: str, entry_bytes: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info.filename))
        zout.writestr(entry_name, entry_bytes)
    return out.getvalue()


def _replace_document_xml(raw_bytes: bytes, replacer) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "word/document.xml":
                data = replacer(data)
            zout.writestr(info, data)
    return out.getvalue()


def test_docx_inspection_and_security_read_only_gates() -> None:
    sample = _build_sample_docx_bytes()
    rep = inspect_docx_package(sample)
    assert rep.editable is True
    assert rep.read_only_reasons == ()
    assert rep.table_count == 1
    assert rep.has_headers_footers is True

    # Native Track Changes (<w:ins>) -> read-only
    tracked = _replace_document_xml(
        sample,
        lambda b: b.replace(
            b"</w:p>",
            '<w:ins w:id="1" w:author="legal"><w:r><w:t>修订</w:t></w:r></w:ins></w:p>'.encode("utf-8"),
            1,
        ),
    )
    rep_tracked = inspect_docx_package(tracked)
    assert rep_tracked.editable is False
    assert "track_changes" in rep_tracked.read_only_reasons

    # VBA Macro -> read-only
    macro = _inject_zip_entry(sample, "word/vbaProject.bin", b"FAKE_VBA")
    rep_macro = inspect_docx_package(macro)
    assert rep_macro.editable is False
    assert "vba_macro" in rep_macro.read_only_reasons

    # XXE DOCTYPE -> rejected immediately
    xxe = _replace_document_xml(sample, lambda b: b'<!DOCTYPE foo [<!ENTITY xxe "bad">]>' + b)
    with pytest.raises(OfficeContractError) as exc_info:
        inspect_docx_package(xxe)
    assert exc_info.value.problem.code == "INVALID_REQUEST"


def test_docx_lossless_patch_preserves_headers_tables_and_roundtrips_with_python_docx() -> None:
    sample = _build_sample_docx_bytes()
    hydrated = hydrate_docx_document(sample)
    assert len(hydrated["outline"]) == 2
    assert hydrated["outline"][0]["text"] == "项目实施方案"
    assert hydrated["wordCount"] > 20

    # Locate paragraph p_1 and table cell tbl_0_r1_c1_p0
    p1 = next(b for b in hydrated["blocks"] if b["kind"] == "paragraph" and b["id"] == "p_1")
    tbl = next(b for b in hydrated["blocks"] if b["kind"] == "table")
    cell_p = tbl["rows"][1][1]["paragraphs"][0]
    assert cell_p["id"] == "tbl_0_r1_c1_p0"

    # Extract original header bytes to verify byte-for-byte preservation
    with zipfile.ZipFile(io.BytesIO(sample), "r") as zf:
        orig_header = zf.read("word/header1.xml")

    patched = patch_docx_bytes(
        sample,
        [
            {
                "action": "docx.replace_text",
                "span": {
                    "partId": "document",
                    "paragraphId": "p_1",
                    "startUtf16": 0,
                    "endUtf16": p1["utf16Length"],
                    "textDigest": p1["textDigest"],
                },
                "text": "本项目计划在第四季度完成核心平台全面上线，覆盖全部八个业务部门。",
            },
            {
                "action": "docx.replace_text",
                "span": {
                    "partId": "document",
                    "paragraphId": "tbl_0_r1_c1_p0",
                    "startUtf16": 0,
                    "endUtf16": cell_p["utf16Length"],
                    "textDigest": cell_p["textDigest"],
                },
                "text": "需求确认书与架构基线",
            },
        ],
        style_updates=[
            {"paragraphId": "p_1", "bold": True, "textColor": "#2563EB", "align": "justify"},
        ],
        block_ops=[
            {
                "op": "insert_after",
                "afterParagraphId": "p_3",
                "newParagraphId": "p_new_1",
                "text": "补充：已建立双活演练与应急回滚预案。",
            }
        ],
    )

    # Header XML must be byte-for-byte identical
    with zipfile.ZipFile(io.BytesIO(patched), "r") as zf:
        assert zf.read("word/header1.xml") == orig_header

    # Re-open with independent python-docx parser to verify Word compatibility
    reopened = docx.Document(io.BytesIO(patched))
    texts = [p.text for p in reopened.paragraphs]
    assert "本项目计划在第四季度完成核心平台全面上线，覆盖全部八个业务部门。" in texts
    assert "补充：已建立双活演练与应急回滚预案。" in texts
    assert reopened.tables[0].cell(1, 1).text == "需求确认书与架构基线"
    assert reopened.sections[0].header.paragraphs[0].text == "启元 WorkPal 机密页眉"

    # Compare versions (text + style changes)
    cmp = compare_docx_versions(sample, patched)
    assert cmp["diffCount"] >= 2

    # Style-only changes (e.g. highlightColor / textColor without changing text) must also be detected
    styled_only = patch_docx_bytes(
        sample,
        [],
        style_updates=[
            {"paragraphId": "p_1", "textColor": "#D97706", "highlightColor": "#FEF08A"},
        ],
    )
    cmp_style = compare_docx_versions(sample, styled_only)
    assert cmp_style["diffCount"] == 1
    assert cmp_style["diffs"][0]["paragraphId"] == "p_1"
    assert cmp_style["diffs"][0]["styleOnly"] is True


def test_docx_hydrates_embedded_images_and_table_cell_shading_and_preserves_media_on_patch() -> None:
    """Embedded DrawingML images and table cell fill colors render in edit/compare and survive patching."""
    import base64

    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    from docx.shared import Inches

    # Valid 1x1 transparent PNG
    tiny_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
    )
    document = docx.Document()
    document.add_heading("带图分析报告", level=1)
    p_img = document.add_paragraph()
    p_img.add_run().add_picture(io.BytesIO(tiny_png), width=Inches(2.5))
    document.add_paragraph("图 1 功率分布")
    tbl = document.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "类别"
    tbl.cell(0, 1).text = "数量"
    # Apply dark blue header shading to cell (0,0)
    tbl.cell(0, 0)._tc.get_or_add_tcPr().append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="1D4ED8"/>'))
    tbl.cell(1, 0).text = "电机"
    tbl.cell(1, 1).text = "51"
    buf = io.BytesIO()
    document.save(buf)
    raw = buf.getvalue()

    hydrated = hydrate_docx_document(raw)
    img_para = next(b for b in hydrated["blocks"] if b["kind"] == "paragraph" and b.get("images"))
    assert img_para["images"][0]["dataUrl"].startswith("data:image/png;base64,")
    assert img_para["images"][0]["widthPx"] is not None and img_para["images"][0]["widthPx"] > 100

    tbl_block = next(b for b in hydrated["blocks"] if b["kind"] == "table")
    assert tbl_block["rows"][0][0]["bgColor"] == "#1D4ED8"

    # Patch caption text and confirm embedded image & media bytes are preserved intact
    cap_para = next(b for b in hydrated["blocks"] if b["kind"] == "paragraph" and b["text"] == "图 1 功率分布")
    patched = patch_docx_bytes(
        raw,
        [
            {
                "action": "docx.replace_text",
                "span": {
                    "partId": "document",
                    "paragraphId": cap_para["id"],
                    "startUtf16": 0,
                    "endUtf16": cap_para["utf16Length"],
                    "textDigest": cap_para["textDigest"],
                },
                "text": "图 1 功率分布（修订版）",
            }
        ],
    )
    rehydrated = hydrate_docx_document(patched)
    assert any(b.get("images") for b in rehydrated["blocks"] if b["kind"] == "paragraph")
    with zipfile.ZipFile(io.BytesIO(patched), "r") as zf:
        media_files = [n for n in zf.namelist() if n.startswith("word/media/")]
        assert len(media_files) == 1
        assert zf.read(media_files[0]) == tiny_png

    # Stale textDigest must be rejected with STALE_REVISION
    with pytest.raises(OfficeContractError) as stale_exc:
        patch_docx_bytes(
            patched,
            [
                {
                    "action": "docx.replace_text",
                    "span": {
                        "partId": "document",
                        "paragraphId": "p_1",
                        "startUtf16": 0,
                        "endUtf16": utf16_len("old"),
                        "textDigest": text_digest("mismatched text"),
                    },
                    "text": "should fail",
                }
            ],
        )
    assert stale_exc.value.problem.code == "STALE_REVISION"


@pytest.mark.asyncio
async def test_docx_http_lifecycle_word_tools_and_dynamic_ai_collab_toggle(tmp_path: Path) -> None:
    """End-to-end DOCX HTTP lifecycle, word_read/word_edit loopback tools, and left-side AI collab switch."""
    reset_office_services_for_testing()
    set_office_flag_overrides_for_testing(None)

    docx_path = tmp_path / "plan.docx"
    docx_path.write_bytes(_build_sample_docx_bytes())

    class _Handler(BaseHTTPRequestHandler):
        project_root = tmp_path

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            del format, args

        def _dispatch(self) -> None:
            if not dispatch_genesis_office_request(self, urlparse(self.path)):
                self.send_response(404)
                self.end_headers()

        def do_GET(self) -> None:
            self._dispatch()

        def do_POST(self) -> None:
            self._dispatch()

        def do_PUT(self) -> None:
            self._dispatch()

        def do_DELETE(self) -> None:
            self._dispatch()

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Origin": base,
            "Sec-Fetch-Site": "same-origin",
            "Content-Type": "application/json",
            "X-WorkPal-Principal": "carol",
        }

        def _http(method: str, path: str, body: dict | None = None, extra: dict | None = None) -> tuple[int, dict]:
            h = dict(headers)
            if extra:
                h.update(extra)
            data = json.dumps(body).encode("utf-8") if body is not None else None
            req = Request(f"{base}{path}", data=data, headers=h, method=method)
            try:
                with urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except Exception as exc:
                code = getattr(exc, "code", 500)
                raw = exc.read().decode("utf-8") if hasattr(exc, "read") else "{}"
                return code, json.loads(raw)

        # 1. Open DOCX editing session
        st, opened = _http(
            "POST",
            "/api/genesis/office/sessions",
            {"path": "plan.docx", "associationId": "chat_word_1"},
        )
        assert st == 200
        assert opened["session"]["format"] == "docx"
        assert opened["document"]["paragraphCount"] >= 4
        binding = opened["session"]["binding"]

        # 2. Verify dynamic AI collab toggle gates tool injection cleanly
        write_ai_collab_preference(tmp_path, "chat_word_1", True)
        assert is_ai_collab_enabled_for_session("chat_word_1", tmp_path) is True
        assert resolve_active_office_format("chat_word_1", project_dir=tmp_path, user_id="carol") == "docx"

        toolkit = GenesisOfficeToolkit(session_id="chat_word_1", user_id="carol", project_dir=tmp_path)
        docx_tools = {t.card.name: t for t in toolkit.get_tools("docx")}
        assert set(docx_tools.keys()) == {"office_get_state", "word_read", "word_edit"}

        # Force loopback HTTP transport to test cross-process AgentServer path
        toolkit._ctx._find_in_process_service = lambda: None  # type: ignore[method-assign]

        # 3. word_read returns paragraphs & outline
        read_res = await docx_tools["word_read"].invoke({"startIndex": "0", "maxParagraphs": "10"})
        assert read_res["totalParagraphs"] >= 4
        assert any(p["paragraphId"] == "p_1" for p in read_res["paragraphs"])

        # 4. word_edit submits proposal (accepting multiple oldText substrings in same paragraph + stringified expectedRevision)
        prop_res = await docx_tools["word_edit"].invoke(
            {
                "expectedRevision": "0",
                "summary": "调整上线季度与覆盖部门数",
                "changes": [
                    {"paragraphId": "p_1", "oldText": "第三季度", "text": "第四季度"},
                    {"paragraphId": "p_1", "oldText": "五个业务部门", "text": "八个业务部门"},
                ],
            }
        )
        assert prop_res["status"] == "pending_user_confirmation"
        assert prop_res["nextAction"] == "STOP_AND_REPLY_TO_USER"
        assert len(prop_res["changesPreview"]) == 1
        assert "第四季度" in prop_res["changesPreview"][0]["afterText"]
        assert "八个业务部门" in prop_res["changesPreview"][0]["afterText"]

        # 5. Grant, Ack, Save, Compare, Restore
        st_grant, granted = _http(
            "POST",
            f"/api/genesis/office/documents/{binding['documentId']}/apply",
            {
                "schemaVersion": 1,
                "type": "office.apply",
                "binding": binding,
                "operationId": "op_word_apply_1",
                "expectedRevision": 0,
                "proposalId": prop_res["proposalId"],
                "proposalDigest": prop_res["proposalDigest"],
            },
        )
        assert st_grant == 200
        st_ack, _ = _http(
            "POST",
            f"/api/genesis/office/proposals/{prop_res['proposalId']}/ack",
            {
                "ticket": granted["granted"]["ticket"],
                "receipt": {
                    "schemaVersion": 1,
                    "type": "office.applied",
                    "binding": binding,
                    "operationId": "op_word_apply_1",
                    "revision": 1,
                    "undoable": True,
                },
            },
        )
        assert st_ack == 200

        p1_item = next(p for p in read_res["paragraphs"] if p["paragraphId"] == "p_1")
        st_save, saved = _http(
            "POST",
            f"/api/genesis/office/documents/{binding['documentId']}/save",
            {
                "binding": binding,
                "operationId": "op_word_save_1",
                "snapshotRevision": 1,
                "baseFileVersion": "v1",
                "changes": [
                    {
                        "action": "docx.replace_text",
                        "span": {
                            "partId": "document",
                            "paragraphId": "p_1",
                            "startUtf16": 0,
                            "endUtf16": p1_item["utf16Length"],
                            "textDigest": p1_item["textDigest"],
                        },
                        "text": p1_item["text"].replace("第三季度", "第四季度"),
                    }
                ],
            },
            extra={"If-Match": '"v1"'},
        )
        assert st_save == 200
        assert saved["saved"]["fileVersion"] == "v2"

        st_cmp, cmp_res = _http(
            "GET",
            f"/api/genesis/office/documents/{binding['documentId']}/versions/v1/compare?against=current",
        )
        assert st_cmp == 200
        assert cmp_res["format"] == "docx"
        assert cmp_res["diffCount"] == 1

        # 6. Turning OFF the left-side AI Collab toggle via HTTP immediately disables tool injection
        st_off, off_res = _http(
            "PUT",
            "/api/genesis/office/ai-collab",
            {"associationId": "chat_word_1", "enabled": False},
        )
        assert st_off == 200
        assert off_res["enabled"] is False
        assert is_ai_collab_enabled_for_session("chat_word_1", tmp_path) is False
        assert resolve_active_office_format("chat_word_1", project_dir=tmp_path, user_id="carol") is None
    finally:
        write_ai_collab_preference(tmp_path, "chat_word_1", True)
        set_office_flag_overrides_for_testing(None)
        server.shutdown()
        server.server_close()
