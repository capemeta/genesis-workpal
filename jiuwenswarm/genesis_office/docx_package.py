"""Lossless OOXML DOCX inspector, hydrator, differential patcher, and version comparator (§8.2).

Preserves headers, footers, themes, embedded media, numbering, styles, and untouched
paragraphs byte-for-byte. Only modifies targeted `<w:p>` nodes in `word/document.xml`.
Complex or protected contracts (existing native track changes, VBA macros, digital
signatures, embedded OLE objects, enforced document protection) degrade safely to
read-only with explicit reasons.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import io
import posixpath
import re
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from jiuwenswarm.genesis_office.contract import (
    OfficeContractError,
    OfficeProblem,
    compute_content_digest,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"
W_TAG = f"{{{W_NS}}}"
XML_SPACE = f"{{{XML_NS}}}space"

# Standard OOXML namespace prefixes registered so serialized document.xml stays clean for Word/WPS.
_OOXML_NAMESPACES: dict[str, str] = {
    "w": W_NS,
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
    "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
    "wpc": "http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "v": "urn:schemas-microsoft-com:vml",
    "o": "urn:schemas-microsoft-com:office:office",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
}
for _prefix, _uri in _OOXML_NAMESPACES.items():
    ET.register_namespace(_prefix, _uri)

MAX_DOCX_COMPRESSED_BYTES = 50 * 1024 * 1024
MAX_DOCX_UNCOMPRESSED_BYTES = 150 * 1024 * 1024
MAX_DOCX_ENTRIES = 1000
MAX_DOCX_COMPRESSION_RATIO = 120.0
MAX_HYDRATED_BLOCKS = 4000
MAX_INLINE_IMAGE_BYTES = 4 * 1024 * 1024
MAX_TOTAL_INLINE_IMAGE_BYTES = 20 * 1024 * 1024

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
V_NS = "urn:schemas-microsoft-com:vml"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

_IMAGE_MIME_BY_EXT: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}

_FORBIDDEN_XML_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_HEX_COLOR_RE = re.compile(r"^#?([0-9A-Fa-f]{6})$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")
_HEADING_RE = re.compile(r"^(?:heading|标题|title)\s*([1-6])?$", re.IGNORECASE)


@dataclass(frozen=True)
class DocxPackageReport:
    """Security and editability inspection report for a .docx OOXML archive."""

    editable: bool
    read_only_reasons: tuple[str, ...]
    paragraph_count: int
    table_count: int
    has_images: bool
    has_headers_footers: bool
    byte_size: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "editable": self.editable,
            "readOnlyReasons": list(self.read_only_reasons),
            "paragraphCount": self.paragraph_count,
            "tableCount": self.table_count,
            "hasImages": self.has_images,
            "hasHeadersFooters": self.has_headers_footers,
            "byteSize": self.byte_size,
        }


def _reject_malicious_xml(xml_bytes: bytes, part_name: str) -> None:
    if _FORBIDDEN_XML_RE.search(xml_bytes):
        raise OfficeContractError(
            f"Forbidden DTD/ENTITY declaration in DOCX part '{part_name}'",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.maliciousPackage",
                retryable=False,
            ),
        )


def _validate_zip_envelope(raw_bytes: bytes) -> zipfile.ZipFile:
    if len(raw_bytes) > MAX_DOCX_COMPRESSED_BYTES:
        raise OfficeContractError(
            "DOCX file exceeds maximum compressed size limit",
            OfficeProblem(
                code="LIMIT_EXCEEDED",
                detail_key="office.error.fileTooLarge",
                retryable=False,
                detail_params={"limit": MAX_DOCX_COMPRESSED_BYTES, "unit": "bytes"},
            ),
        )
    if raw_bytes[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise OfficeContractError(
            "Encrypted or legacy binary Word document is not supported for online editing",
            OfficeProblem(
                code="UNSUPPORTED",
                detail_key="office.error.encryptedPackage",
                retryable=False,
            ),
        )
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise OfficeContractError(
            "Invalid DOCX archive",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.corruptPackage",
                retryable=False,
            ),
        ) from exc

    infos = zf.infolist()
    if len(infos) > MAX_DOCX_ENTRIES:
        zf.close()
        raise OfficeContractError(
            "DOCX archive contains too many entries",
            OfficeProblem(
                code="LIMIT_EXCEEDED",
                detail_key="office.error.maliciousPackage",
                retryable=False,
            ),
        )

    seen_names: set[str] = set()
    total_uncompressed = 0
    for info in infos:
        name = info.filename
        if name in seen_names or name.startswith("/") or ".." in name.split("/"):
            zf.close()
            raise OfficeContractError(
                f"Unsafe or duplicate archive entry '{name}'",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.maliciousPackage",
                    retryable=False,
                ),
            )
        seen_names.add(name)
        total_uncompressed += info.file_size
        if info.compress_size > 0 and (info.file_size / info.compress_size) > MAX_DOCX_COMPRESSION_RATIO:
            zf.close()
            raise OfficeContractError(
                f"Suspicious compression ratio in DOCX entry '{name}'",
                OfficeProblem(
                    code="LIMIT_EXCEEDED",
                    detail_key="office.error.maliciousPackage",
                    retryable=False,
                ),
            )

    if total_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
        zf.close()
        raise OfficeContractError(
            "DOCX archive exceeds uncompressed size limit",
            OfficeProblem(
                code="LIMIT_EXCEEDED",
                detail_key="office.error.fileTooLarge",
                retryable=False,
                detail_params={"limit": MAX_DOCX_UNCOMPRESSED_BYTES, "unit": "bytes"},
            ),
        )
    return zf


def utf16_len(text: str) -> int:
    """Return length of a Python string in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def utf16_offset_to_py_index(text: str, utf16_offset: int) -> int:
    """Convert a UTF-16 code unit offset to a Python str index, rejecting split surrogate pairs."""
    if utf16_offset < 0:
        raise ValueError("UTF-16 offset must be non-negative")
    cur_u16 = 0
    for idx, ch in enumerate(text):
        if cur_u16 == utf16_offset:
            return idx
        step = 2 if ord(ch) > 0xFFFF else 1
        if cur_u16 + step > utf16_offset:
            raise ValueError("UTF-16 offset splits a surrogate pair")
        cur_u16 += step
    if cur_u16 == utf16_offset:
        return len(text)
    raise ValueError("UTF-16 offset exceeds paragraph length")


def text_digest(text: str) -> str:
    """Compute canonical SHA-256 base64url digest of paragraph text."""
    return compute_content_digest(text.encode("utf-8"))


def count_document_words(texts: list[str]) -> tuple[int, int]:
    """Return (word_count, char_count) supporting both CJK characters and Latin words."""
    words = 0
    chars = 0
    for txt in texts:
        stripped = txt.strip()
        if not stripped:
            continue
        chars += len(txt.replace("\r", "").replace("\n", ""))
        words += len(_CJK_RE.findall(stripped)) + len(_WORD_RE.findall(stripped))
    return words, chars


def _extract_paragraph_text(p_el: ET.Element) -> str:
    """Extract linear visible text from a `<w:p>` element preserving tabs and line breaks."""
    chunks: list[str] = []
    for child in p_el:
        tag = child.tag
        if tag == f"{W_TAG}r":
            for r_child in child:
                r_tag = r_child.tag
                if r_tag == f"{W_TAG}t":
                    chunks.append(r_child.text or "")
                elif r_tag == f"{W_TAG}tab":
                    chunks.append("\t")
                elif r_tag in {f"{W_TAG}br", f"{W_TAG}cr"}:
                    chunks.append("\n")
        elif tag == f"{W_TAG}hyperlink":
            for sub in child.findall(f"{W_TAG}r"):
                for r_child in sub:
                    if r_child.tag == f"{W_TAG}t":
                        chunks.append(r_child.text or "")
                    elif r_child.tag == f"{W_TAG}tab":
                        chunks.append("\t")
                    elif r_child.tag in {f"{W_TAG}br", f"{W_TAG}cr"}:
                        chunks.append("\n")
    return "".join(chunks)


def _is_paragraph_protected(p_el: ET.Element) -> bool:
    """Return True if a paragraph contains dynamic field codes, content controls, or embedded drawings."""
    for desc in p_el.iter():
        tag = desc.tag
        if tag in {f"{W_TAG}fldChar", f"{W_TAG}instrText", f"{W_TAG}fldSimple", f"{W_TAG}sdt"}:
            return True
    return False


def _has_paragraph_drawing(p_el: ET.Element) -> bool:
    for desc in p_el.iter():
        if desc.tag in {f"{W_TAG}drawing", f"{W_TAG}pict", f"{W_TAG}object"}:
            return True
    return False


def _parse_document_image_rels(zf: zipfile.ZipFile) -> dict[str, str]:
    """Map document relationship rId -> data:<mime>;base64,... for embedded media images."""
    rels_name = "word/_rels/document.xml.rels"
    if rels_name not in zf.namelist():
        return {}
    raw = zf.read(rels_name)
    _reject_malicious_xml(raw, rels_name)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {}

    names = set(zf.namelist())
    out: dict[str, str] = {}
    total_bytes = 0
    for rel in root.findall(f"{{{REL_NS}}}Relationship"):
        rid = rel.attrib.get("Id")
        target = rel.attrib.get("Target") or ""
        target_mode = (rel.attrib.get("TargetMode") or "").lower()
        if not rid or not target or target_mode == "external":
            continue
        resolved = posixpath.normpath(posixpath.join("word", target)).lstrip("/")
        if resolved not in names:
            continue
        ext = posixpath.splitext(resolved)[1].lower()
        mime = _IMAGE_MIME_BY_EXT.get(ext)
        if not mime:
            continue
        img_bytes = zf.read(resolved)
        if len(img_bytes) > MAX_INLINE_IMAGE_BYTES or (total_bytes + len(img_bytes)) > MAX_TOTAL_INLINE_IMAGE_BYTES:
            continue
        total_bytes += len(img_bytes)
        b64 = base64.b64encode(img_bytes).decode("ascii")
        out[rid] = f"data:{mime};base64,{b64}"
    return out


def _extract_paragraph_images(
    p_el: ET.Element,
    image_rels: dict[str, str],
) -> list[dict[str, Any]]:
    """Extract embedded DrawingML and legacy VML images from a `<w:p>` element."""
    if not image_rels:
        return []
    images: list[dict[str, Any]] = []
    seen_rids: set[str] = set()

    for drawing in p_el.iter(f"{W_TAG}drawing"):
        width_px: int | None = None
        height_px: int | None = None
        alt = ""
        extent = drawing.find(f".//{{{WP_NS}}}extent")
        if extent is not None:
            try:
                cx = int(extent.attrib.get("cx", "0"))
                cy = int(extent.attrib.get("cy", "0"))
                if cx > 0:
                    width_px = max(24, min(900, round(cx / 9525)))
                if cy > 0:
                    height_px = max(24, min(1200, round(cy / 9525)))
            except ValueError:
                pass
        doc_pr = drawing.find(f".//{{{WP_NS}}}docPr")
        if doc_pr is not None:
            alt = str(doc_pr.attrib.get("descr") or doc_pr.attrib.get("name") or "").strip()[:160]
        for blip in drawing.iter(f"{{{A_NS}}}blip"):
            rid = blip.attrib.get(f"{{{R_NS}}}embed") or blip.attrib.get(f"{{{R_NS}}}link")
            if rid and rid in image_rels:
                seen_rids.add(rid)
                images.append(
                    {
                        "rId": rid,
                        "dataUrl": image_rels[rid],
                        "widthPx": width_px,
                        "heightPx": height_px,
                        "alt": alt,
                    }
                )

    for pict in p_el.iter(f"{W_TAG}pict"):
        for img_data in pict.iter(f"{{{V_NS}}}imagedata"):
            rid = img_data.attrib.get(f"{{{R_NS}}}id")
            if rid and rid in image_rels and rid not in seen_rids:
                images.append(
                    {
                        "rId": rid,
                        "dataUrl": image_rels[rid],
                        "widthPx": None,
                        "heightPx": None,
                        "alt": str(img_data.attrib.get("title") or "").strip()[:160],
                    }
                )
    return images


def _extract_cell_bg_color(tc_el: ET.Element) -> str | None:
    tc_pr = tc_el.find(f"{W_TAG}tcPr")
    if tc_pr is None:
        return None
    shd = tc_pr.find(f"{W_TAG}shd")
    if shd is None:
        return None
    fill = (shd.attrib.get(f"{W_TAG}fill") or "").strip()
    if fill and fill.lower() != "auto" and _HEX_COLOR_RE.match(fill):
        return f"#{fill.lstrip('#').upper()}"
    return None


def _parse_styles_map(zf: zipfile.ZipFile) -> dict[str, dict[str, Any]]:
    """Map Word styleId -> {name, outlineLvl} from word/styles.xml."""
    if "word/styles.xml" not in zf.namelist():
        return {}
    raw = zf.read("word/styles.xml")
    _reject_malicious_xml(raw, "word/styles.xml")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for st in root.findall(f"{W_TAG}style"):
        sid = st.attrib.get(f"{W_TAG}styleId")
        if not sid:
            continue
        name_el = st.find(f"{W_TAG}name")
        name = name_el.attrib.get(f"{W_TAG}val", "") if name_el is not None else ""
        outline_lvl: int | None = None
        ppr = st.find(f"{W_TAG}pPr")
        if ppr is not None:
            ol = ppr.find(f"{W_TAG}outlineLvl")
            if ol is not None:
                try:
                    outline_lvl = int(ol.attrib.get(f"{W_TAG}val", ""))
                except ValueError:
                    outline_lvl = None
        out[sid] = {"name": name, "outlineLvl": outline_lvl}
    return out


def _parse_numbering_map(zf: zipfile.ZipFile) -> dict[str, str]:
    """Map Word numId -> 'bullet' | 'ordered' from word/numbering.xml."""
    if "word/numbering.xml" not in zf.namelist():
        return {}
    raw = zf.read("word/numbering.xml")
    _reject_malicious_xml(raw, "word/numbering.xml")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {}
    abstract_kind: dict[str, str] = {}
    for ab in root.findall(f"{W_TAG}abstractNum"):
        aid = ab.attrib.get(f"{W_TAG}abstractNumId")
        if not aid:
            continue
        lvl = ab.find(f"{W_TAG}lvl")
        num_fmt = ""
        if lvl is not None:
            nf = lvl.find(f"{W_TAG}numFmt")
            if nf is not None:
                num_fmt = (nf.attrib.get(f"{W_TAG}val") or "").lower()
        abstract_kind[aid] = "bullet" if num_fmt == "bullet" else "ordered"

    num_map: dict[str, str] = {}
    for num in root.findall(f"{W_TAG}num"):
        nid = num.attrib.get(f"{W_TAG}numId")
        ab_ref = num.find(f"{W_TAG}abstractNumId")
        if nid and ab_ref is not None:
            aid = ab_ref.attrib.get(f"{W_TAG}val")
            if aid and aid in abstract_kind:
                num_map[nid] = abstract_kind[aid]
    return num_map


def _detect_heading_style(
    p_el: ET.Element,
    styles_map: dict[str, dict[str, Any]],
) -> str:
    ppr = p_el.find(f"{W_TAG}pPr")
    if ppr is None:
        return "normal"
    ol = ppr.find(f"{W_TAG}outlineLvl")
    if ol is not None:
        try:
            lvl = int(ol.attrib.get(f"{W_TAG}val", ""))
            if lvl == 0:
                return "heading1"
            if lvl == 1:
                return "heading2"
            if lvl == 2:
                return "heading3"
        except ValueError:
            pass
    ps = ppr.find(f"{W_TAG}pStyle")
    if ps is not None:
        sid = ps.attrib.get(f"{W_TAG}val", "")
        meta = styles_map.get(sid, {})
        meta_ol = meta.get("outlineLvl")
        if meta_ol == 0:
            return "heading1"
        if meta_ol == 1:
            return "heading2"
        if meta_ol == 2:
            return "heading3"
        for candidate in (sid, str(meta.get("name") or "")):
            cleaned = candidate.strip()
            m = _HEADING_RE.match(cleaned)
            if m:
                num = m.group(1)
                if num == "1" or cleaned.lower() == "title":
                    return "heading1"
                if num == "2":
                    return "heading2"
                if num == "3":
                    return "heading3"
            if cleaned in {"1", "2", "3"}:
                return f"heading{cleaned}"
    return "normal"


def _extract_paragraph_formatting(
    p_el: ET.Element,
    styles_map: dict[str, dict[str, Any]],
    numbering_map: dict[str, str],
) -> dict[str, Any]:
    style = _detect_heading_style(p_el, styles_map)
    align = "left"
    list_type: str | None = None
    list_level = 0

    ppr = p_el.find(f"{W_TAG}pPr")
    if ppr is not None:
        jc = ppr.find(f"{W_TAG}jc")
        if jc is not None:
            jc_val = (jc.attrib.get(f"{W_TAG}val") or "").lower()
            if jc_val in {"center", "right", "left"}:
                align = jc_val
            elif jc_val in {"both", "distribute"}:
                align = "justify"
        num_pr = ppr.find(f"{W_TAG}numPr")
        if num_pr is not None:
            ilvl_el = num_pr.find(f"{W_TAG}ilvl")
            num_id_el = num_pr.find(f"{W_TAG}numId")
            if ilvl_el is not None:
                try:
                    list_level = max(0, min(4, int(ilvl_el.attrib.get(f"{W_TAG}val", "0"))))
                except ValueError:
                    list_level = 0
            if num_id_el is not None:
                nid = num_id_el.attrib.get(f"{W_TAG}val", "")
                if nid and nid != "0":
                    list_type = numbering_map.get(nid, "bullet")

    bold = False
    italic = False
    underline = False
    font_family: str | None = None
    font_size: int | None = None
    text_color: str | None = None
    highlight_color: str | None = None

    first_text_rpr: ET.Element | None = None
    for r in p_el.findall(f"{W_TAG}r"):
        if any(ch.tag == f"{W_TAG}t" and (ch.text or "") for ch in r):
            first_text_rpr = r.find(f"{W_TAG}rPr")
            break
    if first_text_rpr is None:
        r0 = p_el.find(f"{W_TAG}r")
        if r0 is not None:
            first_text_rpr = r0.find(f"{W_TAG}rPr")

    if first_text_rpr is not None:
        b_el = first_text_rpr.find(f"{W_TAG}b")
        if b_el is not None and (b_el.attrib.get(f"{W_TAG}val") or "1").lower() not in {"0", "false"}:
            bold = True
        i_el = first_text_rpr.find(f"{W_TAG}i")
        if i_el is not None and (i_el.attrib.get(f"{W_TAG}val") or "1").lower() not in {"0", "false"}:
            italic = True
        u_el = first_text_rpr.find(f"{W_TAG}u")
        if u_el is not None and (u_el.attrib.get(f"{W_TAG}val") or "single").lower() != "none":
            underline = True
        rf = first_text_rpr.find(f"{W_TAG}rFonts")
        if rf is not None:
            font_family = (
                rf.attrib.get(f"{W_TAG}eastAsia")
                or rf.attrib.get(f"{W_TAG}ascii")
                or rf.attrib.get(f"{W_TAG}hAnsi")
            )
        sz = first_text_rpr.find(f"{W_TAG}sz")
        if sz is not None:
            try:
                half_pts = int(sz.attrib.get(f"{W_TAG}val", ""))
                if 12 <= half_pts <= 144:
                    font_size = round(half_pts / 2)
            except ValueError:
                pass
        col = first_text_rpr.find(f"{W_TAG}color")
        if col is not None:
            cval = (col.attrib.get(f"{W_TAG}val") or "").strip()
            if _HEX_COLOR_RE.match(cval):
                text_color = f"#{cval.lstrip('#').upper()}"
        shd = first_text_rpr.find(f"{W_TAG}shd")
        if shd is not None:
            fill = (shd.attrib.get(f"{W_TAG}fill") or "").strip()
            if fill and fill.lower() != "auto" and _HEX_COLOR_RE.match(fill):
                highlight_color = f"#{fill.lstrip('#').upper()}"

    return {
        "style": style,
        "align": align,
        "listType": list_type,
        "listLevel": list_level,
        "bold": bold,
        "italic": italic,
        "underline": underline,
        "fontFamily": font_family,
        "fontSize": font_size,
        "textColor": text_color,
        "highlightColor": highlight_color,
    }


def _collect_paragraph_elements(body: ET.Element) -> list[tuple[str, ET.Element]]:
    """Return ordered list of (paragraphId, `<w:p>` element) across body and top-level tables."""
    out: list[tuple[str, ET.Element]] = []
    p_idx = 0
    t_idx = 0
    for child in body:
        if child.tag == f"{W_TAG}p":
            out.append((f"p_{p_idx}", child))
            p_idx += 1
        elif child.tag == f"{W_TAG}tbl":
            for r_idx, tr in enumerate(child.findall(f"{W_TAG}tr")):
                for c_idx, tc in enumerate(tr.findall(f"{W_TAG}tc")):
                    for cp_idx, cp in enumerate(tc.findall(f"{W_TAG}p")):
                        out.append((f"tbl_{t_idx}_r{r_idx}_c{c_idx}_p{cp_idx}", cp))
            t_idx += 1
    return out


def inspect_docx_package(raw_bytes: bytes) -> DocxPackageReport:
    """Inspect a .docx archive for security hazards and complex unsupported write features."""
    zf = _validate_zip_envelope(raw_bytes)
    try:
        names = set(zf.namelist())
        if "word/document.xml" not in names:
            raise OfficeContractError(
                "DOCX archive is missing word/document.xml",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.corruptPackage",
                    retryable=False,
                ),
            )

        doc_xml = zf.read("word/document.xml")
        _reject_malicious_xml(doc_xml, "word/document.xml")
        try:
            root = ET.fromstring(doc_xml)
        except ET.ParseError as exc:
            raise OfficeContractError(
                "Corrupted word/document.xml",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.corruptPackage",
                    retryable=False,
                ),
            ) from exc

        body = root.find(f"{W_TAG}body")
        if body is None:
            raise OfficeContractError(
                "DOCX word/document.xml is missing <w:body>",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.corruptPackage",
                    retryable=False,
                ),
            )

        reasons: list[str] = []
        if any(n.lower().endswith(("vbaproject.bin", "vbadata.xml")) for n in names):
            reasons.append("vba_macro")
        if any(n.startswith("_xmlsignatures/") for n in names):
            reasons.append("digital_signature")
        if any(n.startswith("word/embeddings/") for n in names):
            reasons.append("embedded_ole")

        if "word/settings.xml" in names:
            settings_xml = zf.read("word/settings.xml")
            _reject_malicious_xml(settings_xml, "word/settings.xml")
            try:
                settings_root = ET.fromstring(settings_xml)
                prot = settings_root.find(f"{W_TAG}documentProtection")
                if prot is not None:
                    enf = (prot.attrib.get(f"{W_TAG}enforcement") or "").lower()
                    if enf in {"1", "true", "on"}:
                        reasons.append("document_protection")
            except ET.ParseError:
                pass

        # Existing native Word Track Changes -> read-only per §8.2
        if root.find(f".//{W_TAG}ins") is not None or root.find(f".//{W_TAG}del") is not None:
            reasons.append("track_changes")

        para_count = len(_collect_paragraph_elements(body))
        table_count = len(body.findall(f"{W_TAG}tbl"))
        has_images = any(n.startswith("word/media/") for n in names)
        has_headers_footers = any(
            n.startswith(("word/header", "word/footer")) and n.endswith(".xml") for n in names
        )

        return DocxPackageReport(
            editable=len(reasons) == 0,
            read_only_reasons=tuple(reasons),
            paragraph_count=para_count,
            table_count=table_count,
            has_images=has_images,
            has_headers_footers=has_headers_footers,
            byte_size=len(raw_bytes),
        )
    finally:
        zf.close()


def hydrate_docx_document(raw_bytes: bytes) -> dict[str, Any]:
    """Hydrate a .docx archive into structured body blocks, outline, and statistics."""
    zf = _validate_zip_envelope(raw_bytes)
    try:
        if "word/document.xml" not in zf.namelist():
            raise OfficeContractError(
                "DOCX archive is missing word/document.xml",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.corruptPackage",
                    retryable=False,
                ),
            )
        doc_xml = zf.read("word/document.xml")
        _reject_malicious_xml(doc_xml, "word/document.xml")
        root = ET.fromstring(doc_xml)
        body = root.find(f"{W_TAG}body")
        if body is None:
            raise OfficeContractError(
                "DOCX word/document.xml is missing <w:body>",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.corruptPackage",
                    retryable=False,
                ),
            )

        styles_map = _parse_styles_map(zf)
        numbering_map = _parse_numbering_map(zf)
        image_rels = _parse_document_image_rels(zf)

        blocks: list[dict[str, Any]] = []
        outline: list[dict[str, Any]] = []
        all_texts: list[str] = []
        p_idx = 0
        t_idx = 0
        truncated = False

        for child in body:
            if len(blocks) >= MAX_HYDRATED_BLOCKS:
                truncated = True
                break
            if child.tag == f"{W_TAG}p":
                pid = f"p_{p_idx}"
                p_idx += 1
                txt = _extract_paragraph_text(child)
                fmt = _extract_paragraph_formatting(child, styles_map, numbering_map)
                protected = _is_paragraph_protected(child)
                has_drawing = _has_paragraph_drawing(child)
                images = _extract_paragraph_images(child, image_rels) if has_drawing else []
                all_texts.append(txt)
                block = {
                    "kind": "paragraph",
                    "id": pid,
                    "partId": "document",
                    "text": txt,
                    "textDigest": text_digest(txt),
                    "utf16Length": utf16_len(txt),
                    "protected": protected,
                    "hasDrawing": has_drawing,
                    "images": images,
                    **fmt,
                }
                blocks.append(block)
                if fmt["style"] in {"heading1", "heading2", "heading3"} and txt.strip():
                    outline.append(
                        {
                            "id": pid,
                            "level": int(fmt["style"][-1]),
                            "text": txt.strip()[:120],
                        }
                    )
            elif child.tag == f"{W_TAG}tbl":
                tid = f"tbl_{t_idx}"
                rows_out: list[list[dict[str, Any]]] = []
                for r_idx, tr in enumerate(child.findall(f"{W_TAG}tr")):
                    row_cells: list[dict[str, Any]] = []
                    for c_idx, tc in enumerate(tr.findall(f"{W_TAG}tc")):
                        cell_bg = _extract_cell_bg_color(tc)
                        cell_paras: list[dict[str, Any]] = []
                        for cp_idx, cp in enumerate(tc.findall(f"{W_TAG}p")):
                            cpid = f"{tid}_r{r_idx}_c{c_idx}_p{cp_idx}"
                            txt = _extract_paragraph_text(cp)
                            fmt = _extract_paragraph_formatting(cp, styles_map, numbering_map)
                            has_drawing = _has_paragraph_drawing(cp)
                            images = _extract_paragraph_images(cp, image_rels) if has_drawing else []
                            all_texts.append(txt)
                            cell_paras.append(
                                {
                                    "id": cpid,
                                    "partId": "document",
                                    "text": txt,
                                    "textDigest": text_digest(txt),
                                    "utf16Length": utf16_len(txt),
                                    "protected": _is_paragraph_protected(cp),
                                    "hasDrawing": has_drawing,
                                    "images": images,
                                    **fmt,
                                }
                            )
                        row_cells.append({"bgColor": cell_bg, "paragraphs": cell_paras})
                    rows_out.append(row_cells)
                blocks.append(
                    {
                        "kind": "table",
                        "id": tid,
                        "partId": "document",
                        "rows": rows_out,
                    }
                )
                t_idx += 1

        word_count, char_count = count_document_words(all_texts)
        return {
            "partId": "document",
            "blocks": blocks,
            "outline": outline,
            "paragraphCount": p_idx,
            "tableCount": t_idx,
            "wordCount": word_count,
            "charCount": char_count,
            "truncated": truncated,
        }
    finally:
        zf.close()


def read_docx_paragraphs_slice(
    raw_bytes: bytes,
    *,
    start_index: int = 0,
    max_paragraphs: int = 40,
    paragraph_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Read a bounded slice of hydrated DOCX paragraphs for controlled AI context."""
    hydrated = hydrate_docx_document(raw_bytes)
    flat: list[dict[str, Any]] = []
    for block in hydrated["blocks"]:
        if block["kind"] == "paragraph":
            flat.append(block)
        elif block["kind"] == "table":
            for row in block["rows"]:
                for cell in row:
                    for cp in cell["paragraphs"]:
                        flat.append(cp)

    if paragraph_ids:
        wanted = set(paragraph_ids)
        selected = [p for p in flat if p["id"] in wanted]
        truncated = False
    else:
        clamped_start = max(0, start_index)
        clamped_limit = max(1, min(100, max_paragraphs))
        selected = flat[clamped_start : clamped_start + clamped_limit]
        truncated = (clamped_start + clamped_limit) < len(flat)

    return {
        "partId": "document",
        "totalParagraphs": len(flat),
        "outline": hydrated["outline"],
        "wordCount": hydrated["wordCount"],
        "truncated": truncated,
        "paragraphs": [
            {
                "paragraphId": p["id"],
                "style": p["style"],
                "text": p["text"],
                "utf16Length": p["utf16Length"],
                "textDigest": p["textDigest"],
                "protected": p["protected"],
            }
            for p in selected
        ],
    }


def _set_paragraph_text_preserving_style(p_el: ET.Element, new_text: str) -> None:
    """Replace visible text in `<w:p>` while preserving `<w:pPr>`, dominant `<w:rPr>`, and drawings."""
    template_rpr: ET.Element | None = None
    for r in p_el.findall(f"{W_TAG}r"):
        if any(ch.tag == f"{W_TAG}t" and (ch.text or "") for ch in r):
            rpr = r.find(f"{W_TAG}rPr")
            if rpr is not None:
                template_rpr = ET.fromstring(ET.tostring(rpr, encoding="utf-8"))
            break
    if template_rpr is None:
        r0 = p_el.find(f"{W_TAG}r")
        if r0 is not None:
            rpr = r0.find(f"{W_TAG}rPr")
            if rpr is not None:
                template_rpr = ET.fromstring(ET.tostring(rpr, encoding="utf-8"))

    # Remove old text runs and hyperlinks, preserving <w:pPr>, bookmarks, and runs containing drawings.
    for child in list(p_el):
        if child.tag == f"{W_TAG}r":
            if _has_paragraph_drawing(child):
                continue
            p_el.remove(child)
        elif child.tag == f"{W_TAG}hyperlink":
            p_el.remove(child)

    if new_text == "":
        return

    new_run = ET.Element(f"{W_TAG}r")
    if template_rpr is not None:
        new_run.append(template_rpr)

    lines = new_text.split("\n")
    for line_idx, line in enumerate(lines):
        if line_idx > 0:
            ET.SubElement(new_run, f"{W_TAG}br")
        tab_parts = line.split("\t")
        for tab_idx, part in enumerate(tab_parts):
            if tab_idx > 0:
                ET.SubElement(new_run, f"{W_TAG}tab")
            if part or (line_idx == 0 and tab_idx == 0 and len(lines) == 1 and len(tab_parts) == 1):
                t_el = ET.SubElement(new_run, f"{W_TAG}t")
                if part.startswith(" ") or part.endswith(" ") or "  " in part:
                    t_el.attrib[XML_SPACE] = "preserve"
                t_el.text = part

    p_el.append(new_run)


def _apply_paragraph_style_patch(p_el: ET.Element, patch: dict[str, Any]) -> None:
    """Apply paragraph-level and run-level style updates onto `<w:p>`."""
    ppr = p_el.find(f"{W_TAG}pPr")
    if ppr is None:
        ppr = ET.Element(f"{W_TAG}pPr")
        p_el.insert(0, ppr)

    if "style" in patch and patch["style"] is not None:
        style_key = str(patch["style"])
        style_map = {
            "normal": None,
            "heading1": "Heading1",
            "heading2": "Heading2",
            "heading3": "Heading3",
        }
        if style_key in style_map:
            existing_ps = ppr.find(f"{W_TAG}pStyle")
            existing_ol = ppr.find(f"{W_TAG}outlineLvl")
            target_val = style_map[style_key]
            if target_val is None:
                if existing_ps is not None:
                    ppr.remove(existing_ps)
                if existing_ol is not None:
                    ppr.remove(existing_ol)
            else:
                if existing_ps is None:
                    existing_ps = ET.SubElement(ppr, f"{W_TAG}pStyle")
                existing_ps.attrib[f"{W_TAG}val"] = target_val
                if existing_ol is None:
                    existing_ol = ET.SubElement(ppr, f"{W_TAG}outlineLvl")
                existing_ol.attrib[f"{W_TAG}val"] = str(int(style_key[-1]) - 1)

    if "align" in patch and patch["align"] is not None:
        align_val = str(patch["align"]).lower()
        jc_map = {"left": "left", "center": "center", "right": "right", "justify": "both"}
        if align_val in jc_map:
            jc = ppr.find(f"{W_TAG}jc")
            if jc is None:
                jc = ET.SubElement(ppr, f"{W_TAG}jc")
            jc.attrib[f"{W_TAG}val"] = jc_map[align_val]

    run_keys = {"bold", "italic", "underline", "fontFamily", "fontSize", "textColor", "highlightColor"}
    if not any(k in patch for k in run_keys):
        return

    runs = [r for r in p_el.findall(f"{W_TAG}r") if not _has_paragraph_drawing(r)]
    if not runs:
        runs = [ET.SubElement(p_el, f"{W_TAG}r")]

    for run in runs:
        rpr = run.find(f"{W_TAG}rPr")
        if rpr is None:
            rpr = ET.Element(f"{W_TAG}rPr")
            run.insert(0, rpr)

        if "bold" in patch:
            b_el = rpr.find(f"{W_TAG}b")
            if patch["bold"]:
                if b_el is None:
                    b_el = ET.SubElement(rpr, f"{W_TAG}b")
                b_el.attrib.pop(f"{W_TAG}val", None)
            elif b_el is not None:
                rpr.remove(b_el)

        if "italic" in patch:
            i_el = rpr.find(f"{W_TAG}i")
            if patch["italic"]:
                if i_el is None:
                    i_el = ET.SubElement(rpr, f"{W_TAG}i")
                i_el.attrib.pop(f"{W_TAG}val", None)
            elif i_el is not None:
                rpr.remove(i_el)

        if "underline" in patch:
            u_el = rpr.find(f"{W_TAG}u")
            if patch["underline"]:
                if u_el is None:
                    u_el = ET.SubElement(rpr, f"{W_TAG}u")
                u_el.attrib[f"{W_TAG}val"] = "single"
            elif u_el is not None:
                rpr.remove(u_el)

        if "fontFamily" in patch and patch["fontFamily"]:
            family = str(patch["fontFamily"]).strip()[:80]
            rf = rpr.find(f"{W_TAG}rFonts")
            if rf is None:
                rf = ET.SubElement(rpr, f"{W_TAG}rFonts")
            rf.attrib[f"{W_TAG}ascii"] = family
            rf.attrib[f"{W_TAG}hAnsi"] = family
            rf.attrib[f"{W_TAG}eastAsia"] = family

        if "fontSize" in patch and patch["fontSize"] is not None:
            pts = max(8, min(72, int(patch["fontSize"])))
            half_pts = str(pts * 2)
            for tag_name in ("sz", "szCs"):
                el = rpr.find(f"{W_TAG}{tag_name}")
                if el is None:
                    el = ET.SubElement(rpr, f"{W_TAG}{tag_name}")
                el.attrib[f"{W_TAG}val"] = half_pts

        if "textColor" in patch:
            col = rpr.find(f"{W_TAG}color")
            raw_color = patch["textColor"]
            if not raw_color:
                if col is not None:
                    rpr.remove(col)
            else:
                m = _HEX_COLOR_RE.match(str(raw_color).strip())
                if m:
                    if col is None:
                        col = ET.SubElement(rpr, f"{W_TAG}color")
                    col.attrib[f"{W_TAG}val"] = m.group(1).upper()

        if "highlightColor" in patch:
            shd = rpr.find(f"{W_TAG}shd")
            raw_bg = patch["highlightColor"]
            if not raw_bg:
                if shd is not None:
                    rpr.remove(shd)
            else:
                m = _HEX_COLOR_RE.match(str(raw_bg).strip())
                if m:
                    if shd is None:
                        shd = ET.SubElement(rpr, f"{W_TAG}shd")
                    shd.attrib[f"{W_TAG}val"] = "clear"
                    shd.attrib[f"{W_TAG}color"] = "auto"
                    shd.attrib[f"{W_TAG}fill"] = m.group(1).upper()


def patch_docx_bytes(
    raw_bytes: bytes,
    changes: list[dict[str, Any]],
    *,
    style_updates: list[dict[str, Any]] | None = None,
    block_ops: list[dict[str, Any]] | None = None,
    verify_digests: bool = True,
) -> bytes:
    """Apply lossless differential DOCX edits to `word/document.xml`, preserving all other parts."""
    report = inspect_docx_package(raw_bytes)
    if not report.editable:
        raise OfficeContractError(
            f"DOCX document is read-only ({', '.join(report.read_only_reasons)})",
            OfficeProblem(
                code="UNSUPPORTED",
                detail_key="office.error.documentReadOnly",
                retryable=False,
            ),
        )

    zf_in = _validate_zip_envelope(raw_bytes)
    try:
        entries = [(info, zf_in.read(info.filename)) for info in zf_in.infolist()]
    finally:
        zf_in.close()

    doc_bytes: bytes | None = None
    for info, payload in entries:
        if info.filename == "word/document.xml":
            doc_bytes = payload
            break
    if doc_bytes is None:
        raise OfficeContractError(
            "DOCX archive is missing word/document.xml",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.corruptPackage",
                retryable=False,
            ),
        )

    root = ET.fromstring(doc_bytes)
    body = root.find(f"{W_TAG}body")
    assert body is not None

    para_map: dict[str, ET.Element] = dict(_collect_paragraph_elements(body))

    # 1. Apply docx.replace_text changes (strict span + digest verification)
    for change in changes:
        if change.get("action") != "docx.replace_text":
            raise OfficeContractError(
                f"Unsupported DOCX action: {change.get('action')!r}",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.unsupportedAction",
                    retryable=False,
                ),
            )
        span = change["span"]
        if span.get("partId") != "document":
            raise OfficeContractError(
                f"Unsupported DOCX partId: {span.get('partId')!r}",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidSpan",
                    retryable=False,
                ),
            )
        pid = str(span["paragraphId"])
        p_el = para_map.get(pid)
        if p_el is None:
            raise OfficeContractError(
                f"Paragraph '{pid}' not found in document",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidSpan",
                    retryable=False,
                ),
            )
        if _is_paragraph_protected(p_el):
            raise OfficeContractError(
                f"Paragraph '{pid}' contains protected fields and cannot be edited",
                OfficeProblem(
                    code="NOT_ALLOWED",
                    detail_key="office.error.protectedParagraph",
                    retryable=False,
                ),
            )

        cur_text = _extract_paragraph_text(p_el)
        if verify_digests and span.get("textDigest") != text_digest(cur_text):
            raise OfficeContractError(
                f"Paragraph '{pid}' text digest mismatch (content changed)",
                OfficeProblem(
                    code="STALE_REVISION",
                    detail_key="office.error.staleRevision",
                    retryable=False,
                ),
            )
        try:
            start_py = utf16_offset_to_py_index(cur_text, int(span["startUtf16"]))
            end_py = utf16_offset_to_py_index(cur_text, int(span["endUtf16"]))
        except ValueError as exc:
            raise OfficeContractError(
                str(exc),
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidSpan",
                    retryable=False,
                ),
            ) from exc
        if start_py > end_py:
            raise OfficeContractError(
                "Invalid UTF-16 span order",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidSpan",
                    retryable=False,
                ),
            )

        replacement = str(change.get("text") or "")
        updated_text = cur_text[:start_py] + replacement + cur_text[end_py:]
        _set_paragraph_text_preserving_style(p_el, updated_text)

    # 2. Apply paragraph & run style updates
    for patch in style_updates or []:
        if not isinstance(patch, dict):
            continue
        pid = str(patch.get("paragraphId") or "")
        p_el = para_map.get(pid)
        if p_el is None or _is_paragraph_protected(p_el):
            continue
        _apply_paragraph_style_patch(p_el, patch)

    # 3. Apply structural body paragraph operations (insert_after / delete) in order
    for op in block_ops or []:
        if not isinstance(op, dict):
            continue
        kind = op.get("op")
        if kind == "insert_after":
            anchor_id = str(op.get("afterParagraphId") or "")
            new_id = str(op.get("newParagraphId") or "")
            new_text = str(op.get("text") or "")
            new_p = ET.Element(f"{W_TAG}p")
            if anchor_id == "":
                _set_paragraph_text_preserving_style(new_p, new_text)
                if isinstance(op.get("stylePatch"), dict):
                    _apply_paragraph_style_patch(new_p, op["stylePatch"])
                body.insert(0, new_p)
                if new_id:
                    para_map[new_id] = new_p
                continue
            anchor_el = para_map.get(anchor_id)
            if anchor_el is None:
                continue
            body_children = list(body)
            if anchor_el not in body_children:
                continue
            idx = body_children.index(anchor_el)
            anchor_ppr = anchor_el.find(f"{W_TAG}pPr")
            if anchor_ppr is not None:
                new_p.append(ET.fromstring(ET.tostring(anchor_ppr, encoding="utf-8")))
            _set_paragraph_text_preserving_style(new_p, new_text)
            if isinstance(op.get("stylePatch"), dict):
                _apply_paragraph_style_patch(new_p, op["stylePatch"])
            body.insert(idx + 1, new_p)
            if new_id:
                para_map[new_id] = new_p
        elif kind == "delete":
            target_id = str(op.get("paragraphId") or "")
            target_el = para_map.get(target_id)
            if target_el is None or _is_paragraph_protected(target_el):
                continue
            if target_el in list(body):
                body.remove(target_el)
                para_map.pop(target_id, None)

    patched_doc_xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf_out:
        for info, payload in entries:
            if info.filename == "word/document.xml":
                zf_out.writestr(info, patched_doc_xml)
            else:
                zf_out.writestr(info, payload)

    result_bytes = out_buf.getvalue()
    # Post-write round-trip integrity check
    hydrate_docx_document(result_bytes)
    return result_bytes


def _paragraph_style_signature(p: dict[str, Any]) -> tuple[Any, ...]:
    return (
        p.get("style"),
        p.get("align"),
        bool(p.get("bold")),
        bool(p.get("italic")),
        bool(p.get("underline")),
        p.get("fontFamily"),
        p.get("fontSize"),
        p.get("textColor"),
        p.get("highlightColor"),
    )


def compare_docx_versions(left_bytes: bytes, right_bytes: bytes) -> dict[str, Any]:
    """Compare two DOCX versions paragraph-by-paragraph (both text and formatting) for Version Compare UI."""
    left_doc = hydrate_docx_document(left_bytes)
    right_doc = hydrate_docx_document(right_bytes)

    def _flatten(doc: dict[str, Any]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for blk in doc["blocks"]:
            if blk["kind"] == "paragraph":
                items.append(blk)
            elif blk["kind"] == "table":
                for row in blk["rows"]:
                    for cell in row:
                        items.extend(cell["paragraphs"])
        return items

    left_list = _flatten(left_doc)
    right_list = _flatten(right_doc)
    max_len = max(len(left_list), len(right_list))

    diffs: list[dict[str, Any]] = []
    for idx in range(max_len):
        lp = left_list[idx] if idx < len(left_list) else None
        rp = right_list[idx] if idx < len(right_list) else None
        l_text = lp["text"] if lp else ""
        r_text = rp["text"] if rp else ""
        if lp is None and rp is not None:
            diffs.append(
                {
                    "index": idx,
                    "paragraphId": rp["id"],
                    "status": "added",
                    "styleOnly": False,
                    "leftText": "",
                    "rightText": r_text,
                }
            )
        elif rp is None and lp is not None:
            diffs.append(
                {
                    "index": idx,
                    "paragraphId": lp["id"],
                    "status": "removed",
                    "styleOnly": False,
                    "leftText": l_text,
                    "rightText": "",
                }
            )
        elif lp is not None and rp is not None:
            text_changed = l_text != r_text
            style_changed = _paragraph_style_signature(lp) != _paragraph_style_signature(rp)
            if text_changed or style_changed:
                diffs.append(
                    {
                        "index": idx,
                        "paragraphId": rp["id"],
                        "status": "modified",
                        "styleOnly": (not text_changed) and style_changed,
                        "leftText": l_text,
                        "rightText": r_text,
                    }
                )

    return {
        "left": left_doc,
        "right": right_doc,
        "diffCount": len(diffs),
        "diffs": diffs,
    }
