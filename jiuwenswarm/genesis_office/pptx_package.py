"""Lossless PPTX OOXML inspection, hydration, differential patching, and version comparison (§8.3).

Design invariants:
- Never re-saves the entire presentation through a lossy serializer; only modifies touched
  ``ppt/slides/slideN.xml`` entries inside the original ZIP archive so untouched slides,
  masters, layouts, themes, media, charts, embedded workbooks, and animations remain
  byte-for-byte identical.
- Strictly validates ZIP archive bounds, path traversal, XML entities (XXE), macros, and
  digital signatures before allowing write-back.
- Only top-level ``<p:sp>`` shapes with a unique ``cNvPr/@id`` and ``<p:txBody>`` are
  editable in Phase 3A; groups, charts, tables, SmartArt, and duplicate-ID shapes are
  marked ``protected: True, editable: False`` and preserved verbatim.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import io
import mimetypes
import posixpath
import re
from typing import Any
import zipfile

from lxml import etree

from jiuwenswarm.genesis_office.contract import OfficeContractError, OfficeProblem
from jiuwenswarm.genesis_office.docx_package import text_digest, utf16_len

P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
DGM_NS = "http://schemas.openxmlformats.org/drawingml/2006/diagram"

NS = {
    "p": P_NS,
    "a": A_NS,
    "r": R_NS,
    "c": C_NS,
    "dgm": DGM_NS,
}

EMU_PER_PX = 9525.0  # 914400 EMU/inch / 96 DPI
DEFAULT_SLIDE_WIDTH_EMU = 12_192_000  # 16:9 widescreen (1280px at 96 DPI -> 960pt)
DEFAULT_SLIDE_HEIGHT_EMU = 6_858_000

MAX_PPTX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_PPTX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_PPTX_ENTRIES = 4000
MAX_PPTX_COMPRESSION_RATIO = 120.0
MAX_EMBEDDED_IMAGE_BYTES = 4 * 1024 * 1024
MAX_TOTAL_EMBEDDED_IMAGE_BYTES = 20 * 1024 * 1024

_HEX_COLOR_RE = re.compile(r"^[0-9A-Fa-f]{6}$")
_SLIDE_ID_RE = re.compile(r"^slide_(\d+)$")

_SUPPORTED_IMAGE_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}

_THEME_COLOR_FALLBACKS: dict[str, str] = {
    "dk1": "#0F172A",
    "lt1": "#FFFFFF",
    "dk2": "#334155",
    "lt2": "#F1F5F9",
    "accent1": "#2563EB",
    "accent2": "#EA580C",
    "accent3": "#64748B",
    "accent4": "#D97706",
    "accent5": "#0284C7",
    "accent6": "#16A34A",
    "tx1": "#0F172A",
    "tx2": "#334155",
    "bg1": "#FFFFFF",
    "bg2": "#F8FAFC",
    "hlink": "#2563EB",
    "folHlink": "#7C3AED",
}


CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
SLIDE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
SLIDE_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"

@dataclass(frozen=True)
class PptxPackageReport:
    """Structural inspection report determining PPTX editability & read-only gates."""

    editable: bool
    slide_count: int
    editable_shape_count: int
    image_count: int
    table_count: int
    chart_count: int
    group_count: int
    has_macros: bool
    has_signatures: bool
    read_only_reasons: tuple[str, ...]
    chart_consistency_issues: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "editable": self.editable,
            "slideCount": self.slide_count,
            "editableShapeCount": self.editable_shape_count,
            "imageCount": self.image_count,
            "tableCount": self.table_count,
            "chartCount": self.chart_count,
            "groupCount": self.group_count,
            "hasMacros": self.has_macros,
            "hasSignatures": self.has_signatures,
            "readOnlyReasons": list(self.read_only_reasons),
            "chartConsistencyIssues": list(self.chart_consistency_issues),
        }


def _parse_xml_strict(xml_bytes: bytes) -> etree._Element:
    """Parse XML strictly rejecting DOCTYPE/ENTITY declarations to prevent XXE."""
    head = xml_bytes[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise OfficeContractError(
            "Unsafe XML DOCTYPE or ENTITY declaration rejected",
            OfficeProblem(code="UNSUPPORTED", detail_key="office.error.unsafeXml", retryable=False),
        )
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=False)
    try:
        return etree.fromstring(xml_bytes, parser=parser)
    except etree.XMLSyntaxError as exc:
        raise OfficeContractError(
            f"Malformed PPTX XML: {exc}",
            OfficeProblem(code="UNSUPPORTED", detail_key="office.error.corruptArchive", retryable=False),
        ) from exc


def _open_pptx_zip_safely(pptx_bytes: bytes) -> zipfile.ZipFile:
    """Open and validate PPTX ZIP archive against path traversal and zip-bomb limits."""
    if not isinstance(pptx_bytes, (bytes, bytearray)) or len(pptx_bytes) == 0:
        raise OfficeContractError(
            "Empty PPTX content",
            OfficeProblem(code="UNSUPPORTED", detail_key="office.error.corruptArchive", retryable=False),
        )
    if len(pptx_bytes) > MAX_PPTX_ARCHIVE_BYTES:
        raise OfficeContractError(
            "PPTX archive exceeds maximum allowed size",
            OfficeProblem(
                code="LIMIT_EXCEEDED",
                detail_key="office.error.payloadTooLarge",
                retryable=False,
                detail_params={"limit": MAX_PPTX_ARCHIVE_BYTES, "unit": "bytes"},
            ),
        )
    try:
        zf = zipfile.ZipFile(io.BytesIO(pptx_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise OfficeContractError(
            "Invalid PPTX ZIP archive",
            OfficeProblem(code="UNSUPPORTED", detail_key="office.error.corruptArchive", retryable=False),
        ) from exc

    infos = zf.infolist()
    if len(infos) > MAX_PPTX_ENTRIES:
        zf.close()
        raise OfficeContractError(
            "PPTX archive entry count exceeds limit",
            OfficeProblem(code="LIMIT_EXCEEDED", detail_key="office.error.archiveLimitExceeded", retryable=False),
        )

    seen_names: set[str] = set()
    total_uncompressed = 0
    for info in infos:
        name = info.filename
        if (
            name.startswith("/")
            or name.startswith("\\")
            or ".." in name.replace("\\", "/").split("/")
            or "\x00" in name
        ):
            zf.close()
            raise OfficeContractError(
                f"Unsafe PPTX archive path: {name!r}",
                OfficeProblem(code="UNSUPPORTED", detail_key="office.error.unsafeArchivePath", retryable=False),
            )
        if name in seen_names:
            zf.close()
            raise OfficeContractError(
                f"Duplicate archive entry: {name!r}",
                OfficeProblem(code="UNSUPPORTED", detail_key="office.error.corruptArchive", retryable=False),
            )
        seen_names.add(name)
        total_uncompressed += info.file_size
        if total_uncompressed > MAX_PPTX_UNCOMPRESSED_BYTES:
            zf.close()
            raise OfficeContractError(
                "PPTX uncompressed size exceeds safety limit",
                OfficeProblem(code="LIMIT_EXCEEDED", detail_key="office.error.archiveLimitExceeded", retryable=False),
            )
        if info.compress_size > 0 and (info.file_size / info.compress_size) > MAX_PPTX_COMPRESSION_RATIO:
            zf.close()
            raise OfficeContractError(
                "PPTX compression ratio exceeds safety limit",
                OfficeProblem(code="LIMIT_EXCEEDED", detail_key="office.error.archiveLimitExceeded", retryable=False),
            )

    if "ppt/presentation.xml" not in seen_names:
        zf.close()
        raise OfficeContractError(
            "Missing ppt/presentation.xml in PPTX archive",
            OfficeProblem(code="UNSUPPORTED", detail_key="office.error.corruptArchive", retryable=False),
        )
    return zf


def _resolve_rel_target(base_part: str, target: str) -> str:
    """Resolve an OOXML relative target path against a source part path inside the ZIP."""
    cleaned = target.replace("\\", "/")
    if cleaned.startswith("/"):
        return cleaned.lstrip("/")
    base_dir = posixpath.dirname(base_part)
    return posixpath.normpath(posixpath.join(base_dir, cleaned))


def _rels_path_for(part_path: str) -> str:
    dirname = posixpath.dirname(part_path)
    basename = posixpath.basename(part_path)
    return posixpath.join(dirname, "_rels", f"{basename}.rels")


def _parse_rels_map(zf: zipfile.ZipFile, part_path: str) -> dict[str, tuple[str, str]]:
    """Return {rId: (rel_type, resolved_target)} for an OOXML part."""
    rels_path = _rels_path_for(part_path)
    if rels_path not in zf.namelist():
        return {}
    root = _parse_xml_strict(zf.read(rels_path))
    out: dict[str, tuple[str, str]] = {}
    for rel in root.findall(f"{{{REL_NS}}}Relationship"):
        rid = rel.get("Id") or ""
        target = rel.get("Target") or ""
        rel_type = rel.get("Type") or ""
        target_mode = (rel.get("TargetMode") or "").lower()
        if not rid or not target or target_mode == "external":
            continue
        out[rid] = (rel_type, _resolve_rel_target(part_path, target))
    return out


def _parse_theme_colors(zf: zipfile.ZipFile) -> dict[str, str]:
    """Parse ppt/theme/theme1.xml color scheme into {schemeName: '#RRGGBB'}."""
    colors = dict(_THEME_COLOR_FALLBACKS)
    theme_candidates = [n for n in zf.namelist() if n.startswith("ppt/theme/theme") and n.endswith(".xml")]
    if not theme_candidates:
        return colors
    try:
        root = _parse_xml_strict(zf.read(sorted(theme_candidates)[0]))
    except Exception:
        return colors

    clr_scheme = root.find(".//a:clrScheme", NS)
    if clr_scheme is None:
        return colors

    for child in clr_scheme:
        tag = etree.QName(child).localname
        srgb = child.find("a:srgbClr", NS)
        sys_clr = child.find("a:sysClr", NS)
        val = None
        if srgb is not None and srgb.get("val"):
            val = srgb.get("val")
        elif sys_clr is not None and sys_clr.get("lastClr"):
            val = sys_clr.get("lastClr")
        if val and _HEX_COLOR_RE.fullmatch(val):
            colors[tag] = f"#{val.upper()}"

    # Map Office alias scheme names
    colors["tx1"] = colors.get("dk1", "#0F172A")
    colors["tx2"] = colors.get("dk2", "#334155")
    colors["bg1"] = colors.get("lt1", "#FFFFFF")
    colors["bg2"] = colors.get("lt2", "#F8FAFC")
    return colors


def _extract_color_from_element(elem: etree._Element | None, theme_colors: dict[str, str]) -> str | None:
    """Resolve <a:srgbClr> or <a:schemeClr> inside a fill/color container element."""
    if elem is None:
        return None
    srgb = elem.find("a:srgbClr", NS)
    if srgb is not None:
        val = (srgb.get("val") or "").strip()
        if _HEX_COLOR_RE.fullmatch(val):
            return f"#{val.upper()}"
    scheme = elem.find("a:schemeClr", NS)
    if scheme is not None:
        val = (scheme.get("val") or "").strip()
        if val in theme_colors:
            return theme_colors[val]
    return None


def _extract_fill_color(container: etree._Element | None, theme_colors: dict[str, str]) -> str | None:
    """Extract solid or primary gradient stop color from an element containing <a:solidFill>/<a:gradFill>."""
    if container is None:
        return None
    if container.find("a:noFill", NS) is not None:
        return None
    solid = container.find("a:solidFill", NS)
    if solid is not None:
        return _extract_color_from_element(solid, theme_colors)
    grad = container.find("a:gradFill", NS)
    if grad is not None:
        gs = grad.find(".//a:gs", NS)
        if gs is not None:
            return _extract_color_from_element(gs, theme_colors)
    return None


def _extract_bg_color(root: etree._Element, theme_colors: dict[str, str]) -> str | None:
    """Extract slide/layout/master background fill color."""
    bg = root.find("./p:cSld/p:bg", NS)
    if bg is None:
        return None
    bg_pr = bg.find("p:bgPr", NS)
    if bg_pr is not None:
        col = _extract_fill_color(bg_pr, theme_colors)
        if col:
            return col
    bg_ref = bg.find("p:bgRef", NS)
    if bg_ref is not None:
        col = _extract_color_from_element(bg_ref, theme_colors)
        if col:
            return col
    return None


def _extract_xfrm_box(
    xfrm: etree._Element | None,
    slide_w_emu: int,
    slide_h_emu: int,
) -> dict[str, float] | None:
    """Convert DrawingML <a:xfrm> EMU coordinates into normalized [0..1] box + rotation degrees."""
    if xfrm is None:
        return None
    off = xfrm.find("a:off", NS)
    ext = xfrm.find("a:ext", NS)
    if off is None or ext is None:
        return None
    try:
        x_emu = int(off.get("x") or "0")
        y_emu = int(off.get("y") or "0")
        w_emu = int(ext.get("cx") or "0")
        h_emu = int(ext.get("cy") or "0")
    except ValueError:
        return None
    if w_emu <= 0 or h_emu <= 0:
        return None
    rot_raw = xfrm.get("rot")
    rotation = 0.0
    if rot_raw:
        try:
            rotation = round(int(rot_raw) / 60000.0, 2)
        except ValueError:
            rotation = 0.0
    sw = max(1.0, float(slide_w_emu))
    sh = max(1.0, float(slide_h_emu))
    return {
        "x": round(max(-0.2, min(1.2, x_emu / sw)), 5),
        "y": round(max(-0.2, min(1.2, y_emu / sh)), 5),
        "width": round(max(0.01, min(1.4, w_emu / sw)), 5),
        "height": round(max(0.01, min(1.4, h_emu / sh)), 5),
        "rotation": rotation,
    }


def _collect_layout_placeholder_boxes(
    zf: zipfile.ZipFile,
    slide_rels: dict[str, tuple[str, str]],
    slide_w_emu: int,
    slide_h_emu: int,
    theme_colors: dict[str, str],
) -> tuple[dict[tuple[str, str], dict[str, float]], str | None]:
    """Resolve inherited placeholder geometry and fallback background from slideLayout & slideMaster."""
    placeholder_boxes: dict[tuple[str, str], dict[str, float]] = {}
    fallback_bg: str | None = None

    layout_part = None
    for _rid, (rtype, target) in slide_rels.items():
        if rtype.endswith("/slideLayout") and target in zf.namelist():
            layout_part = target
            break

    parts_to_check: list[str] = []
    if layout_part:
        parts_to_check.append(layout_part)
        layout_rels = _parse_rels_map(zf, layout_part)
        for _rid, (rtype, target) in layout_rels.items():
            if rtype.endswith("/slideMaster") and target in zf.namelist():
                parts_to_check.append(target)
                break

    for part in parts_to_check:
        try:
            root = _parse_xml_strict(zf.read(part))
        except Exception:
            continue
        if fallback_bg is None:
            fallback_bg = _extract_bg_color(root, theme_colors)
        sp_tree = root.find("./p:cSld/p:spTree", NS)
        if sp_tree is None:
            continue
        for sp in sp_tree.findall("p:sp", NS):
            ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
            if ph is None:
                continue
            ph_type = ph.get("type") or "body"
            ph_idx = ph.get("idx") or ""
            box = _extract_xfrm_box(sp.find("./p:spPr/a:xfrm", NS), slide_w_emu, slide_h_emu)
            if box is None:
                continue
            placeholder_boxes.setdefault((ph_type, ph_idx), box)
            placeholder_boxes.setdefault((ph_type, ""), box)
            if ph_idx:
                placeholder_boxes.setdefault(("", ph_idx), box)

    return placeholder_boxes, fallback_bg


def _ordered_slide_parts(zf: zipfile.ZipFile) -> tuple[list[tuple[str, str]], int, int]:
    """Return ([(slideId, slide_part_path), ...], slide_width_emu, slide_height_emu)."""
    pres_root = _parse_xml_strict(zf.read("ppt/presentation.xml"))
    sld_sz = pres_root.find("p:sldSz", NS)
    width_emu = DEFAULT_SLIDE_WIDTH_EMU
    height_emu = DEFAULT_SLIDE_HEIGHT_EMU
    if sld_sz is not None:
        try:
            w = int(sld_sz.get("cx") or "0")
            h = int(sld_sz.get("cy") or "0")
            if w > 0 and h > 0:
                width_emu = w
                height_emu = h
        except ValueError:
            pass

    pres_rels = _parse_rels_map(zf, "ppt/presentation.xml")
    slides: list[tuple[str, str]] = []
    sld_id_lst = pres_root.find("p:sldIdLst", NS)
    if sld_id_lst is not None:
        for idx, sld_id in enumerate(sld_id_lst.findall("p:sldId", NS), start=1):
            rid = sld_id.get(f"{{{R_NS}}}id") or ""
            rel_entry = pres_rels.get(rid)
            if rel_entry is None:
                continue
            target = rel_entry[1]
            if target in zf.namelist():
                slides.append((f"slide_{idx}", target))
    return slides, width_emu, height_emu


def _extract_txbody_text_and_style(
    tx_body: etree._Element,
    theme_colors: dict[str, str],
    placeholder_type: str,
) -> tuple[str, dict[str, Any]]:
    """Extract canonical plain text and dominant typography from <p:txBody>."""
    para_texts: list[str] = []
    first_align: str | None = None
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    font_size_pt: float | None = None
    font_family: str | None = None
    text_color: str | None = None

    align_map = {"l": "left", "ctr": "center", "r": "right", "just": "justify"}

    for p_el in tx_body.findall("a:p", NS):
        p_pr = p_el.find("a:pPr", NS)
        if p_pr is not None and first_align is None:
            algn = p_pr.get("algn")
            if algn in align_map:
                first_align = align_map[algn]

        parts: list[str] = []
        for child in p_el:
            local = etree.QName(child).localname
            if local == "r":
                r_pr = child.find("a:rPr", NS)
                t_el = child.find("a:t", NS)
                t_val = t_el.text if (t_el is not None and t_el.text) else ""
                parts.append(t_val)
                if r_pr is not None and t_val.strip():
                    if bold is None and r_pr.get("b") is not None:
                        bold = r_pr.get("b") in {"1", "true", "True"}
                    if italic is None and r_pr.get("i") is not None:
                        italic = r_pr.get("i") in {"1", "true", "True"}
                    if underline is None and r_pr.get("u") is not None:
                        underline = r_pr.get("u") not in {"none", "0", "false"}
                    if font_size_pt is None and r_pr.get("sz"):
                        try:
                            font_size_pt = round(int(r_pr.get("sz") or "0") / 100.0, 1)
                        except ValueError:
                            pass
                    if font_family is None:
                        ea = r_pr.find("a:ea", NS)
                        latin = r_pr.find("a:latin", NS)
                        tf = (ea.get("typeface") if ea is not None else None) or (
                            latin.get("typeface") if latin is not None else None
                        )
                        if tf and not tf.startswith("+"):
                            font_family = tf
                    if text_color is None:
                        col = _extract_fill_color(r_pr, theme_colors)
                        if col:
                            text_color = col
            elif local == "br":
                parts.append("\n")
            elif local == "fld":
                t_el = child.find("a:t", NS)
                if t_el is not None and t_el.text:
                    parts.append(t_el.text)
        para_texts.append("".join(parts))

    full_text = "\n".join(para_texts)

    # Sensible defaults for titles/subtitles when inherited from theme/layout
    if font_size_pt is None:
        if placeholder_type in {"title", "ctrTitle"}:
            font_size_pt = 28.0
        elif placeholder_type == "subTitle":
            font_size_pt = 18.0
        else:
            font_size_pt = 15.0
    if bold is None and placeholder_type in {"title", "ctrTitle"}:
        bold = True

    body_pr = tx_body.find("a:bodyPr", NS)
    v_anchor_map = {"t": "top", "ctr": "middle", "b": "bottom"}
    v_align = v_anchor_map.get((body_pr.get("anchor") or "") if body_pr is not None else "", "top")

    style = {
        "align": first_align or ("center" if placeholder_type == "ctrTitle" else "left"),
        "verticalAlign": v_align,
        "bold": bool(bold),
        "italic": bool(italic),
        "underline": bool(underline),
        "fontSize": font_size_pt,
        "fontFamily": font_family,
        "textColor": text_color,
    }
    return full_text, style


def _load_image_data_url(
    zf: zipfile.ZipFile,
    target_path: str,
    budget_state: list[int],
) -> str | None:
    """Encode an embedded PPTX media image into a data URL within strict memory budgets."""
    if target_path not in zf.namelist():
        return None
    ext = posixpath.splitext(target_path)[1].lower()
    mime = _SUPPORTED_IMAGE_MIMES.get(ext) or mimetypes.guess_type(target_path)[0]
    if not mime or not mime.startswith("image/"):
        return None
    raw = zf.read(target_path)
    if len(raw) > MAX_EMBEDDED_IMAGE_BYTES or (budget_state[0] + len(raw)) > MAX_TOTAL_EMBEDDED_IMAGE_BYTES:
        return None
    budget_state[0] += len(raw)
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _extract_table_data(tbl_el: etree._Element, theme_colors: dict[str, str]) -> dict[str, Any]:
    rows: list[list[dict[str, Any]]] = []
    for tr in tbl_el.findall("a:tr", NS):
        row_cells: list[dict[str, Any]] = []
        for tc in tr.findall("a:tc", NS):
            tx_body = tc.find("a:txBody", NS)
            cell_text = ""
            if tx_body is not None:
                cell_text, _ = _extract_txbody_text_and_style(tx_body, theme_colors, "other")
            tc_pr = tc.find("a:tcPr", NS)
            bg = _extract_fill_color(tc_pr, theme_colors)
            row_cells.append({"text": cell_text, "bgColor": bg})
        if row_cells:
            rows.append(row_cells)
    return {"rows": rows}


def _extract_chart_title(zf: zipfile.ZipFile, chart_part: str) -> str:
    if chart_part not in zf.namelist():
        return ""
    try:
        root = _parse_xml_strict(zf.read(chart_part))
    except Exception:
        return ""
    texts = [t.text.strip() for t in root.findall(".//c:title//a:t", NS) if t.text and t.text.strip()]
    return " ".join(texts)[:120]


def _inspect_charts_consistency(
    zf: zipfile.ZipFile,
    ordered_slides: list[tuple[str, str]],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Verify chart <-> embedded workbook bidirectional consistency across the deck (§8.3).

    Detects:
    - External workbook links (TargetMode="External")
    - Shared embedded workbooks referenced by multiple charts
    - Chart formula references (<c:f>) whose embedded workbook part is missing
    """
    all_entries = set(zf.namelist())
    chart_infos: dict[str, dict[str, Any]] = {}
    workbook_to_charts: dict[str, list[str]] = {}
    issues: list[str] = []

    for _slide_id, part_path in ordered_slides:
        try:
            slide_root = _parse_xml_strict(zf.read(part_path))
        except Exception:
            continue
        slide_rels = _parse_rels_map(zf, part_path)
        for chart_el in slide_root.findall(".//c:chart", NS):
            c_rid = chart_el.get(f"{{{R_NS}}}id") or ""
            rel_entry = slide_rels.get(c_rid)
            if rel_entry is None:
                continue
            chart_part = rel_entry[1]
            if chart_part in chart_infos or chart_part not in all_entries:
                continue

            has_external_link = False
            embedded_workbook: str | None = None
            missing_workbook = False
            has_formula_ref = False
            title = ""

            try:
                c_root = _parse_xml_strict(zf.read(chart_part))
                texts = [t.text.strip() for t in c_root.findall(".//c:title//a:t", NS) if t.text and t.text.strip()]
                title = " ".join(texts)[:120]
                has_formula_ref = c_root.find(".//c:f", NS) is not None
                ext_data = c_root.find(".//c:externalData", NS)
                ext_rid = ext_data.get(f"{{{R_NS}}}id") if ext_data is not None else None

                rels_path = _rels_path_for(chart_part)
                if rels_path in all_entries:
                    rels_root = _parse_xml_strict(zf.read(rels_path))
                    for rel in rels_root.findall(f"{{{REL_NS}}}Relationship"):
                        rid = rel.get("Id") or ""
                        target = rel.get("Target") or ""
                        tmode = (rel.get("TargetMode") or "").lower()
                        if tmode == "external":
                            has_external_link = True
                            continue
                        resolved = _resolve_rel_target(chart_part, target)
                        if (ext_rid and rid == ext_rid) or "/embeddings/" in f"/{resolved.lower()}":
                            embedded_workbook = resolved
                            if resolved not in all_entries:
                                missing_workbook = True
                elif ext_rid:
                    missing_workbook = True
            except Exception:
                missing_workbook = True

            if embedded_workbook:
                workbook_to_charts.setdefault(embedded_workbook, []).append(chart_part)

            chart_infos[chart_part] = {
                "chartPart": chart_part,
                "title": title,
                "embeddedWorkbook": embedded_workbook,
                "sharedWorkbook": False,
                "hasExternalLink": has_external_link,
                "hasFormulaRef": has_formula_ref,
                "missingWorkbook": missing_workbook,
                "consistent": not (has_external_link or missing_workbook),
            }

    for wb_path, chart_parts in workbook_to_charts.items():
        if len(chart_parts) > 1:
            issues.append(f"shared_embedded_workbook:{posixpath.basename(wb_path)}")
            for cp in chart_parts:
                chart_infos[cp]["sharedWorkbook"] = True
                chart_infos[cp]["consistent"] = False

    for cp, info in chart_infos.items():
        if info["hasExternalLink"]:
            issues.append(f"external_chart_link:{posixpath.basename(cp)}")
        if info["missingWorkbook"]:
            issues.append(f"missing_embedded_workbook:{posixpath.basename(cp)}")

    return chart_infos, issues


def _extract_notes_text(zf: zipfile.ZipFile, slide_rels: dict[str, tuple[str, str]]) -> str:
    for _rid, (rtype, target) in slide_rels.items():
        if rtype.endswith("/notesSlide") and target in zf.namelist():
            try:
                root = _parse_xml_strict(zf.read(target))
            except Exception:
                return ""
            lines: list[str] = []
            for sp in root.findall(".//p:sp", NS):
                ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
                if ph is not None and (ph.get("type") or "") == "body":
                    tx = sp.find("p:txBody", NS)
                    if tx is not None:
                        t_parts = [
                            "".join(t.text or "" for t in p.findall(".//a:t", NS))
                            for p in tx.findall("a:p", NS)
                        ]
                        lines.extend(line for line in t_parts if line.strip())
            return "\n".join(lines).strip()
    return ""


def inspect_pptx_package(pptx_bytes: bytes) -> PptxPackageReport:
    """Inspect a PPTX archive and determine editability and structural counts."""
    zf = _open_pptx_zip_safely(pptx_bytes)
    try:
        names = zf.namelist()
        has_macros = any("vbaproject.bin" in n.lower() for n in names)
        has_signatures = any(n.lower().startswith("_xmlsignatures/") for n in names)
        reasons: list[str] = []
        if has_macros:
            reasons.append("office.pptx.reasonMacros")
        if has_signatures:
            reasons.append("office.pptx.reasonSigned")

        slides, _, _ = _ordered_slide_parts(zf)
        if not slides:
            reasons.append("office.pptx.reasonEmptyDeck")

        editable_shapes = 0
        image_count = 0
        table_count = 0
        chart_count = 0
        group_count = 0

        for _slide_id, part in slides:
            root = _parse_xml_strict(zf.read(part))
            sp_tree = root.find("./p:cSld/p:spTree", NS)
            if sp_tree is None:
                continue
            sp_ids: list[str] = []
            for sp in sp_tree.findall("p:sp", NS):
                c_nv = sp.find("./p:nvSpPr/p:cNvPr", NS)
                sp_ids.append((c_nv.get("id") or "").strip() if c_nv is not None else "")
            id_counts: dict[str, int] = {}
            for sid in sp_ids:
                if sid:
                    id_counts[sid] = id_counts.get(sid, 0) + 1

            for child in sp_tree:
                local = etree.QName(child).localname
                if local == "sp":
                    c_nv = child.find("./p:nvSpPr/p:cNvPr", NS)
                    sid = (c_nv.get("id") or "").strip() if c_nv is not None else ""
                    tx = child.find("p:txBody", NS)
                    if sid and id_counts.get(sid, 0) == 1 and tx is not None:
                        editable_shapes += 1
                elif local == "pic":
                    image_count += 1
                elif local == "grpSp":
                    group_count += 1
                elif local == "graphicFrame":
                    if child.find(".//a:tbl", NS) is not None:
                        table_count += 1
                    elif child.find(".//c:chart", NS) is not None:
                        chart_count += 1

        _, chart_issues = _inspect_charts_consistency(zf, slides)
        editable = len(reasons) == 0
        return PptxPackageReport(
            editable=editable,
            slide_count=len(slides),
            editable_shape_count=editable_shapes,
            image_count=image_count,
            table_count=table_count,
            chart_count=chart_count,
            group_count=group_count,
            has_macros=has_macros,
            has_signatures=has_signatures,
            read_only_reasons=tuple(reasons),
            chart_consistency_issues=tuple(chart_issues),
        )
    finally:
        zf.close()


def hydrate_pptx_presentation(pptx_bytes: bytes) -> dict[str, Any]:
    """Hydrate a PPTX archive into a rich, coordinate-accurate presentation model."""
    zf = _open_pptx_zip_safely(pptx_bytes)
    try:
        theme_colors = _parse_theme_colors(zf)
        ordered_slides, slide_w_emu, slide_h_emu = _ordered_slide_parts(zf)
        chart_consistency_map, _ = _inspect_charts_consistency(zf, ordered_slides)
        width_px = round(slide_w_emu / EMU_PER_PX, 2)
        height_px = round(slide_h_emu / EMU_PER_PX, 2)
        image_budget = [0]

        slides_out: list[dict[str, Any]] = []
        for slide_idx, (slide_id, part_path) in enumerate(ordered_slides, start=1):
            root = _parse_xml_strict(zf.read(part_path))
            slide_rels = _parse_rels_map(zf, part_path)
            ph_boxes, fallback_bg = _collect_layout_placeholder_boxes(
                zf,
                slide_rels,
                slide_w_emu,
                slide_h_emu,
                theme_colors,
            )
            bg_color = _extract_bg_color(root, theme_colors) or fallback_bg or "#FFFFFF"
            sp_tree = root.find("./p:cSld/p:spTree", NS)

            # Count cNvPr/@id occurrences on top-level <p:sp> so duplicate IDs are safely protected
            sp_id_counts: dict[str, int] = {}
            if sp_tree is not None:
                for sp in sp_tree.findall("p:sp", NS):
                    c_nv = sp.find("./p:nvSpPr/p:cNvPr", NS)
                    raw_id = (c_nv.get("id") or "").strip() if c_nv is not None else ""
                    if raw_id:
                        sp_id_counts[raw_id] = sp_id_counts.get(raw_id, 0) + 1

            shapes_out: list[dict[str, Any]] = []
            slide_title = ""
            fallback_idx = 0

            if sp_tree is not None:
                for child in sp_tree:
                    local = etree.QName(child).localname
                    if local == "sp":
                        c_nv = child.find("./p:nvSpPr/p:cNvPr", NS)
                        raw_id = (c_nv.get("id") or "").strip() if c_nv is not None else ""
                        shape_name = (c_nv.get("name") or f"Shape {raw_id or fallback_idx}").strip() if c_nv is not None else "Shape"
                        ph = child.find("./p:nvSpPr/p:nvPr/p:ph", NS)
                        ph_type = (ph.get("type") or ("body" if ph is not None else "other")) if ph is not None else "other"
                        ph_idx = (ph.get("idx") or "") if ph is not None else ""

                        sp_pr = child.find("p:spPr", NS)
                        box = _extract_xfrm_box(
                            sp_pr.find("a:xfrm", NS) if sp_pr is not None else None,
                            slide_w_emu,
                            slide_h_emu,
                        )
                        if box is None and ph is not None:
                            box = (
                                ph_boxes.get((ph_type, ph_idx))
                                or ph_boxes.get((ph_type, ""))
                                or (ph_boxes.get(("", ph_idx)) if ph_idx else None)
                            )
                        if box is None:
                            # Skip invisible zero-geometry decorative placeholders
                            continue

                        fill_color = _extract_fill_color(sp_pr, theme_colors)
                        ln_el = sp_pr.find("a:ln", NS) if sp_pr is not None else None
                        stroke_color = _extract_fill_color(ln_el, theme_colors)

                        tx_body = child.find("p:txBody", NS)
                        is_unique_id = bool(raw_id) and sp_id_counts.get(raw_id, 0) == 1
                        safe_shape_id = f"sp_{raw_id}" if is_unique_id else f"sp_dup_{slide_idx}_{fallback_idx}"
                        fallback_idx += 1

                        if tx_body is not None:
                            text_val, style = _extract_txbody_text_and_style(tx_body, theme_colors, ph_type)
                            if not slide_title and ph_type in {"title", "ctrTitle"} and text_val.strip():
                                slide_title = text_val.strip().splitlines()[0][:80]
                            shapes_out.append(
                                {
                                    "shapeId": safe_shape_id,
                                    "xmlId": raw_id,
                                    "name": shape_name,
                                    "kind": "text",
                                    "placeholderType": ph_type,
                                    "x": box["x"],
                                    "y": box["y"],
                                    "width": box["width"],
                                    "height": box["height"],
                                    "rotation": box["rotation"],
                                    "fillColor": fill_color,
                                    "strokeColor": stroke_color,
                                    "text": text_val,
                                    "textDigest": text_digest(text_val),
                                    "utf16Length": utf16_len(text_val),
                                    "editable": is_unique_id,
                                    "protected": not is_unique_id,
                                    **style,
                                }
                            )
                        else:
                            shapes_out.append(
                                {
                                    "shapeId": safe_shape_id,
                                    "xmlId": raw_id,
                                    "name": shape_name,
                                    "kind": "shape",
                                    "placeholderType": ph_type,
                                    "x": box["x"],
                                    "y": box["y"],
                                    "width": box["width"],
                                    "height": box["height"],
                                    "rotation": box["rotation"],
                                    "fillColor": fill_color,
                                    "strokeColor": stroke_color,
                                    "text": "",
                                    "textDigest": text_digest(""),
                                    "utf16Length": 0,
                                    "editable": False,
                                    "protected": True,
                                    "align": "left",
                                    "verticalAlign": "top",
                                    "bold": False,
                                    "italic": False,
                                    "underline": False,
                                    "fontSize": 14.0,
                                    "fontFamily": None,
                                    "textColor": None,
                                }
                            )

                    elif local == "pic":
                        c_nv = child.find("./p:nvPicPr/p:cNvPr", NS)
                        raw_id = (c_nv.get("id") or f"pic_{fallback_idx}").strip() if c_nv is not None else f"pic_{fallback_idx}"
                        alt = (c_nv.get("descr") or c_nv.get("name") or "Image").strip() if c_nv is not None else "Image"
                        fallback_idx += 1
                        box = _extract_xfrm_box(child.find("./p:spPr/a:xfrm", NS), slide_w_emu, slide_h_emu)
                        if box is None:
                            continue
                        blip = child.find(".//a:blip", NS)
                        embed_rid = blip.get(f"{{{R_NS}}}embed") if blip is not None else None
                        rel_entry = slide_rels.get(embed_rid or "")
                        data_url = _load_image_data_url(zf, rel_entry[1], image_budget) if rel_entry else None
                        shapes_out.append(
                            {
                                "shapeId": f"pic_{raw_id}",
                                "xmlId": raw_id,
                                "name": alt,
                                "kind": "image",
                                "placeholderType": "other",
                                "x": box["x"],
                                "y": box["y"],
                                "width": box["width"],
                                "height": box["height"],
                                "rotation": box["rotation"],
                                "fillColor": None,
                                "strokeColor": None,
                                "text": "",
                                "textDigest": text_digest(""),
                                "utf16Length": 0,
                                "editable": False,
                                "protected": True,
                                "imageDataUrl": data_url,
                                "align": "left",
                                "verticalAlign": "top",
                                "bold": False,
                                "italic": False,
                                "underline": False,
                                "fontSize": 14.0,
                                "fontFamily": None,
                                "textColor": None,
                            }
                        )

                    elif local == "graphicFrame":
                        c_nv = child.find("./p:nvGraphicFramePr/p:cNvPr", NS)
                        raw_id = (c_nv.get("id") or f"gf_{fallback_idx}").strip() if c_nv is not None else f"gf_{fallback_idx}"
                        name = (c_nv.get("name") or "Object").strip() if c_nv is not None else "Object"
                        fallback_idx += 1
                        box = _extract_xfrm_box(child.find("p:xfrm", NS), slide_w_emu, slide_h_emu)
                        if box is None:
                            continue
                        tbl = child.find(".//a:tbl", NS)
                        chart_el = child.find(".//c:chart", NS)
                        if tbl is not None:
                            table_data = _extract_table_data(tbl, theme_colors)
                            shapes_out.append(
                                {
                                    "shapeId": f"tbl_{raw_id}",
                                    "xmlId": raw_id,
                                    "name": name,
                                    "kind": "table",
                                    "placeholderType": "other",
                                    "x": box["x"],
                                    "y": box["y"],
                                    "width": box["width"],
                                    "height": box["height"],
                                    "rotation": box["rotation"],
                                    "fillColor": None,
                                    "strokeColor": None,
                                    "text": "",
                                    "textDigest": text_digest(""),
                                    "utf16Length": 0,
                                    "editable": False,
                                    "protected": True,
                                    "table": table_data,
                                    "align": "left",
                                    "verticalAlign": "top",
                                    "bold": False,
                                    "italic": False,
                                    "underline": False,
                                    "fontSize": 12.0,
                                    "fontFamily": None,
                                    "textColor": None,
                                }
                            )
                        elif chart_el is not None:
                            c_rid = chart_el.get(f"{{{R_NS}}}id") or ""
                            rel_entry = slide_rels.get(c_rid)
                            c_part = rel_entry[1] if rel_entry else ""
                            c_meta = chart_consistency_map.get(c_part)
                            c_title = (c_meta["title"] if c_meta else "") or (_extract_chart_title(zf, c_part) if c_part else "")
                            shapes_out.append(
                                {
                                    "shapeId": f"chart_{raw_id}",
                                    "xmlId": raw_id,
                                    "name": c_title or name,
                                    "kind": "chart",
                                    "placeholderType": "other",
                                    "x": box["x"],
                                    "y": box["y"],
                                    "width": box["width"],
                                    "height": box["height"],
                                    "rotation": box["rotation"],
                                    "fillColor": "#F8FAFC",
                                    "strokeColor": "#CBD5E1",
                                    "text": c_title or name,
                                    "textDigest": text_digest(c_title or name),
                                    "utf16Length": utf16_len(c_title or name),
                                    "editable": False,
                                    "protected": True,
                                    "chartMeta": c_meta,
                                    "align": "center",
                                    "verticalAlign": "middle",
                                    "bold": False,
                                    "italic": False,
                                    "underline": False,
                                    "fontSize": 13.0,
                                    "fontFamily": None,
                                    "textColor": "#475569",
                                }
                            )

                    elif local == "grpSp":
                        c_nv = child.find("./p:nvGrpSpPr/p:cNvPr", NS)
                        raw_id = (c_nv.get("id") or f"grp_{fallback_idx}").strip() if c_nv is not None else f"grp_{fallback_idx}"
                        name = (c_nv.get("name") or "Group").strip() if c_nv is not None else "Group"
                        fallback_idx += 1
                        box = _extract_xfrm_box(child.find("./p:grpSpPr/a:xfrm", NS), slide_w_emu, slide_h_emu)
                        if box is None:
                            continue
                        grp_texts = [t.text.strip() for t in child.findall(".//a:t", NS) if t.text and t.text.strip()]
                        preview_txt = " · ".join(grp_texts)[:240]
                        shapes_out.append(
                            {
                                "shapeId": f"grp_{raw_id}",
                                "xmlId": raw_id,
                                "name": name,
                                "kind": "group",
                                "placeholderType": "other",
                                "x": box["x"],
                                "y": box["y"],
                                "width": box["width"],
                                "height": box["height"],
                                "rotation": box["rotation"],
                                "fillColor": "#F8FAFC",
                                "strokeColor": "#CBD5E1",
                                "text": preview_txt,
                                "textDigest": text_digest(preview_txt),
                                "utf16Length": utf16_len(preview_txt),
                                "editable": False,
                                "protected": True,
                                "align": "left",
                                "verticalAlign": "top",
                                "bold": False,
                                "italic": False,
                                "underline": False,
                                "fontSize": 13.0,
                                "fontFamily": None,
                                "textColor": "#334155",
                            }
                        )

            if not slide_title:
                for sh in shapes_out:
                    if sh["kind"] == "text" and sh["text"].strip():
                        slide_title = sh["text"].strip().splitlines()[0][:80]
                        break

            notes = _extract_notes_text(zf, slide_rels)
            slides_out.append(
                {
                    "slideId": slide_id,
                    "index": slide_idx,
                    "title": slide_title or f"Slide {slide_idx}",
                    "partPath": part_path,
                    "backgroundColor": bg_color,
                    "notes": notes,
                    "shapes": shapes_out,
                }
            )

        return {
            "widthPx": width_px,
            "heightPx": height_px,
            "slideCount": len(slides_out),
            "slides": slides_out,
        }
    finally:
        zf.close()


def _normalize_xml_shape_id(shape_id: str) -> str:
    raw = shape_id.strip()
    if raw.startswith("sp_"):
        return raw[3:]
    return raw


def _apply_style_to_txbody(tx_body: etree._Element, style: dict[str, Any]) -> None:
    """Apply basic run & paragraph styling onto <p:txBody> without dropping existing layout properties."""
    align_reverse = {"left": "l", "center": "ctr", "right": "r", "justify": "just"}
    for p_el in tx_body.findall("a:p", NS):
        if "align" in style and style["align"] in align_reverse:
            p_pr = p_el.find("a:pPr", NS)
            if p_pr is None:
                p_pr = etree.Element(f"{{{A_NS}}}pPr")
                p_el.insert(0, p_pr)
            p_pr.set("algn", align_reverse[style["align"]])

        for r_el in p_el.findall("a:r", NS):
            r_pr = r_el.find("a:rPr", NS)
            if r_pr is None:
                r_pr = etree.Element(f"{{{A_NS}}}rPr")
                r_el.insert(0, r_pr)
            if "bold" in style and isinstance(style["bold"], bool):
                r_pr.set("b", "1" if style["bold"] else "0")
            if "italic" in style and isinstance(style["italic"], bool):
                r_pr.set("i", "1" if style["italic"] else "0")
            if "underline" in style and isinstance(style["underline"], bool):
                r_pr.set("u", "sng" if style["underline"] else "none")
            if "fontSize" in style and isinstance(style["fontSize"], (int, float)) and 6 <= style["fontSize"] <= 144:
                r_pr.set("sz", str(int(round(float(style["fontSize"]) * 100))))
            if "fontFamily" in style and isinstance(style["fontFamily"], str) and style["fontFamily"].strip():
                tf = style["fontFamily"].strip()[:64]
                for tag in ("latin", "ea"):
                    el = r_pr.find(f"a:{tag}", NS)
                    if el is None:
                        el = etree.SubElement(r_pr, f"{{{A_NS}}}{tag}")
                    el.set("typeface", tf)
            if "textColor" in style:
                col_val = style["textColor"]
                for old_fill in list(r_pr.findall("a:solidFill", NS)):
                    r_pr.remove(old_fill)
                if isinstance(col_val, str) and col_val.strip():
                    cleaned = col_val.strip().lstrip("#").upper()
                    if _HEX_COLOR_RE.fullmatch(cleaned):
                        sf = etree.Element(f"{{{A_NS}}}solidFill")
                        srgb = etree.SubElement(sf, f"{{{A_NS}}}srgbClr")
                        srgb.set("val", cleaned)
                        r_pr.insert(0, sf)


def _replace_txbody_text_preserving_style(tx_body: etree._Element, new_text: str) -> None:
    """Replace text inside <p:txBody> while cloning existing <a:pPr> & <a:rPr> style templates."""
    existing_paras = tx_body.findall("a:p", NS)
    template_p_pr: etree._Element | None = None
    template_r_pr: etree._Element | None = None

    for p_el in existing_paras:
        if template_p_pr is None:
            cand_p_pr = p_el.find("a:pPr", NS)
            if cand_p_pr is not None:
                template_p_pr = cand_p_pr
        if template_r_pr is None:
            for r_el in p_el.findall("a:r", NS):
                cand_r_pr = r_el.find("a:rPr", NS)
                if cand_r_pr is not None:
                    template_r_pr = cand_r_pr
                    break
        if template_p_pr is not None and template_r_pr is not None:
            break

    lines = new_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not lines:
        lines = [""]

    for old_p in existing_paras:
        tx_body.remove(old_p)

    for idx, line in enumerate(lines):
        new_p = etree.SubElement(tx_body, f"{{{A_NS}}}p")
        if idx < len(existing_paras):
            orig_p_pr = existing_paras[idx].find("a:pPr", NS)
            if orig_p_pr is not None:
                new_p.append(etree.fromstring(etree.tostring(orig_p_pr)))
            elif template_p_pr is not None:
                new_p.append(etree.fromstring(etree.tostring(template_p_pr)))
        elif template_p_pr is not None:
            new_p.append(etree.fromstring(etree.tostring(template_p_pr)))

        r_el = etree.SubElement(new_p, f"{{{A_NS}}}r")
        src_r_pr = None
        if idx < len(existing_paras):
            first_r = existing_paras[idx].find("a:r", NS)
            if first_r is not None:
                src_r_pr = first_r.find("a:rPr", NS)
        if src_r_pr is None:
            src_r_pr = template_r_pr
        if src_r_pr is not None:
            r_el.append(etree.fromstring(etree.tostring(src_r_pr)))
        t_el = etree.SubElement(r_el, f"{{{A_NS}}}t")
        t_el.text = line


def _set_sp_xfrm_emu(
    sp: etree._Element,
    *,
    x: float,
    y: float,
    width: float,
    height: float,
    slide_w_emu: int,
    slide_h_emu: int,
) -> None:
    """Update or create <p:spPr><a:xfrm> EMU offset & extent, preserving existing rotation."""
    sp_pr = sp.find("p:spPr", NS)
    if sp_pr is None:
        sp_pr = etree.Element(f"{{{P_NS}}}spPr")
        nv_sp = sp.find("p:nvSpPr", NS)
        insert_idx = list(sp).index(nv_sp) + 1 if nv_sp is not None else 0
        sp.insert(insert_idx, sp_pr)
    xfrm = sp_pr.find("a:xfrm", NS)
    if xfrm is None:
        xfrm = etree.Element(f"{{{A_NS}}}xfrm")
        sp_pr.insert(0, xfrm)
    off = xfrm.find("a:off", NS)
    if off is None:
        off = etree.SubElement(xfrm, f"{{{A_NS}}}off")
    ext = xfrm.find("a:ext", NS)
    if ext is None:
        ext = etree.SubElement(xfrm, f"{{{A_NS}}}ext")

    clamped_x = max(0.0, min(0.95, float(x)))
    clamped_y = max(0.0, min(0.95, float(y)))
    clamped_w = max(0.04, min(1.0, float(width)))
    clamped_h = max(0.04, min(1.0, float(height)))
    off.set("x", str(int(round(clamped_x * slide_w_emu))))
    off.set("y", str(int(round(clamped_y * slide_h_emu))))
    ext.set("cx", str(int(round(clamped_w * slide_w_emu))))
    ext.set("cy", str(int(round(clamped_h * slide_h_emu))))


def _next_slide_shape_id(slide_root: etree._Element) -> int:
    max_id = 1
    for c_nv in slide_root.findall(".//p:cNvPr", NS):
        raw = (c_nv.get("id") or "").strip()
        if raw.isdigit():
            max_id = max(max_id, int(raw))
    return max_id + 1


def _build_new_textbox_sp(
    *,
    xml_id: int,
    x: float,
    y: float,
    width: float,
    height: float,
    text: str,
    slide_w_emu: int,
    slide_h_emu: int,
    style: dict[str, Any] | None = None,
) -> etree._Element:
    """Create a schema-valid PowerPoint textbox <p:sp> with unique cNvPr/@id."""
    sp = etree.Element(f"{{{P_NS}}}sp")
    nv_sp = etree.SubElement(sp, f"{{{P_NS}}}nvSpPr")
    c_nv = etree.SubElement(nv_sp, f"{{{P_NS}}}cNvPr")
    c_nv.set("id", str(xml_id))
    c_nv.set("name", f"TextBox {xml_id}")
    c_nv_sp = etree.SubElement(nv_sp, f"{{{P_NS}}}cNvSpPr")
    c_nv_sp.set("txBox", "1")
    etree.SubElement(nv_sp, f"{{{P_NS}}}nvPr")

    sp_pr = etree.SubElement(sp, f"{{{P_NS}}}spPr")
    _set_sp_xfrm_emu(
        sp,
        x=x,
        y=y,
        width=width,
        height=height,
        slide_w_emu=slide_w_emu,
        slide_h_emu=slide_h_emu,
    )
    prst = etree.SubElement(sp_pr, f"{{{A_NS}}}prstGeom")
    prst.set("prst", "rect")
    etree.SubElement(prst, f"{{{A_NS}}}avLst")
    etree.SubElement(sp_pr, f"{{{A_NS}}}noFill")

    tx_body = etree.SubElement(sp, f"{{{P_NS}}}txBody")
    body_pr = etree.SubElement(tx_body, f"{{{A_NS}}}bodyPr")
    body_pr.set("wrap", "square")
    etree.SubElement(tx_body, f"{{{A_NS}}}lstStyle")
    _replace_txbody_text_preserving_style(tx_body, text)
    if style:
        _apply_style_to_txbody(tx_body, style)
    return sp


def _strip_notes_rel(rels_xml: bytes) -> bytes:
    """Remove notesSlide relationship when duplicating a slide so two slides never share one notesSlide."""
    root = _parse_xml_strict(rels_xml)
    for rel in list(root.findall(f"{{{REL_NS}}}Relationship")):
        if (rel.get("Type") or "").endswith("/notesSlide"):
            root.remove(rel)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _next_unused_slide_number(existing_names: set[str]) -> int:
    num = 1
    while f"ppt/slides/slide{num}.xml" in existing_names:
        num += 1
    return num


def _next_unused_rid(rels_root: etree._Element) -> str:
    max_n = 0
    for rel in rels_root.findall(f"{{{REL_NS}}}Relationship"):
        rid = rel.get("Id") or ""
        if rid.startswith("rId") and rid[3:].isdigit():
            max_n = max(max_n, int(rid[3:]))
    return f"rId{max_n + 1}"


def patch_pptx_bytes(
    pptx_bytes: bytes,
    changes: list[dict[str, Any]],
    *,
    style_updates: list[dict[str, Any]] | None = None,
    layout_ops: list[dict[str, Any]] | None = None,
    slide_ops: list[dict[str, Any]] | None = None,
) -> bytes:
    """Apply lossless differential text, style, layout (3B), and slide (3B) patches.

    Untouched slides, masters, layouts, themes, media, charts, and animations remain
    byte-for-byte identical in the output ZIP archive.
    """
    report = inspect_pptx_package(pptx_bytes)
    if not report.editable:
        raise OfficeContractError(
            "Presentation is read-only and cannot be modified",
            OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.documentReadOnly", retryable=False),
        )

    zf = _open_pptx_zip_safely(pptx_bytes)
    try:
        theme_colors = _parse_theme_colors(zf)
        ordered_slides, slide_w_emu, slide_h_emu = _ordered_slide_parts(zf)
        slide_id_to_part = dict(ordered_slides)

        # Group edits by target slide part so we parse & serialize ONLY touched slides
        slide_xml_cache: dict[str, etree._Element] = {}
        extra_entries: dict[str, bytes] = {}
        removed_entries: set[str] = set()

        def _get_slide_root(slide_id: str) -> tuple[str, etree._Element]:
            part = slide_id_to_part.get(slide_id)
            if not part:
                raise OfficeContractError(
                    f"Unknown slideId: {slide_id!r}",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.slideNotFound", retryable=False),
                )
            if part not in slide_xml_cache:
                slide_xml_cache[part] = _parse_xml_strict(zf.read(part))
            return part, slide_xml_cache[part]

        def _find_unique_editable_sp(slide_root: etree._Element, shape_id: str) -> etree._Element:
            sp_tree = slide_root.find("./p:cSld/p:spTree", NS)
            if sp_tree is None:
                raise OfficeContractError(
                    "Slide has no shape tree",
                    OfficeProblem(code="UNSUPPORTED", detail_key="office.error.shapeNotFound", retryable=False),
                )
            target_xml_id = _normalize_xml_shape_id(shape_id)
            matches: list[etree._Element] = []
            for sp in sp_tree.findall("p:sp", NS):
                c_nv = sp.find("./p:nvSpPr/p:cNvPr", NS)
                if c_nv is not None and (c_nv.get("id") or "").strip() == target_xml_id:
                    matches.append(sp)
            if len(matches) == 0:
                raise OfficeContractError(
                    f"Target shape {shape_id!r} not found",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.shapeNotFound", retryable=False),
                )
            if len(matches) > 1:
                raise OfficeContractError(
                    f"Ambiguous non-unique shape id {shape_id!r}",
                    OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.protectedShape", retryable=False),
                )
            sp = matches[0]
            if sp.find("p:txBody", NS) is None:
                raise OfficeContractError(
                    f"Shape {shape_id!r} has no editable text body",
                    OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.protectedShape", retryable=False),
                )
            return sp

        # Helper to rebuild presentation.xml / rels / [Content_Types].xml lazily when slide_ops exist
        pres_root: etree._Element | None = None
        pres_rels_path = _rels_path_for("ppt/presentation.xml")
        pres_rels_root: etree._Element | None = None
        ct_root: etree._Element | None = None
        sld_id_lst: etree._Element | None = None
        existing_names = set(zf.namelist())

        def _ensure_pres_xml() -> tuple[etree._Element, etree._Element, etree._Element, etree._Element]:
            nonlocal pres_root, pres_rels_root, ct_root, sld_id_lst
            if pres_root is None:
                pres_root = _parse_xml_strict(zf.read("ppt/presentation.xml"))
                pres_rels_root = _parse_xml_strict(zf.read(pres_rels_path))
                ct_root = _parse_xml_strict(zf.read("[Content_Types].xml"))
                sld_id_lst = pres_root.find("p:sldIdLst", NS)
                if sld_id_lst is None:
                    raise OfficeContractError(
                        "Presentation missing p:sldIdLst",
                        OfficeProblem(code="UNSUPPORTED", detail_key="office.error.corruptArchive", retryable=False),
                    )
            assert pres_rels_root is not None and ct_root is not None and sld_id_lst is not None
            return pres_root, pres_rels_root, ct_root, sld_id_lst

        def _find_sld_entry(target_part: str) -> tuple[etree._Element | None, etree._Element | None]:
            _, p_rels, _, s_lst = _ensure_pres_xml()
            target_rel = None
            for rel in p_rels.findall(f"{{{REL_NS}}}Relationship"):
                resolved = _resolve_rel_target("ppt/presentation.xml", rel.get("Target") or "")
                if resolved == target_part:
                    target_rel = rel
                    break
            if target_rel is None:
                return None, None
            rid = target_rel.get("Id") or ""
            for sld_el in s_lst.findall("p:sldId", NS):
                if (sld_el.get(f"{{{R_NS}}}id") or "") == rid:
                    return sld_el, target_rel
            return None, target_rel

        def _next_sld_numeric_id() -> str:
            _, _, _, s_lst = _ensure_pres_xml()
            max_id = 255
            for sld_el in s_lst.findall("p:sldId", NS):
                raw = (sld_el.get("id") or "").strip()
                if raw.isdigit():
                    max_id = max(max_id, int(raw))
            return str(max_id + 1)

        # 0. Apply duplicate_slide operations first so subsequent text/style/layout patches can target duplicated slides
        duplicate_ops = [op for op in (slide_ops or []) if isinstance(op, dict) and str(op.get("op") or "").strip() == "duplicate_slide"]
        delete_ops = [op for op in (slide_ops or []) if isinstance(op, dict) and str(op.get("op") or "").strip() == "delete_slide"]

        for sop in duplicate_ops:
            src_slide_id = str(sop.get("slideId") or "").strip()
            src_part = slide_id_to_part.get(src_slide_id)
            if not src_part or src_part in removed_entries:
                raise OfficeContractError(
                    f"Unknown slideId for duplicate_slide: {src_slide_id!r}",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.slideNotFound", retryable=False),
                )
            _, p_rels, c_root, s_lst = _ensure_pres_xml()
            src_sld_el, _ = _find_sld_entry(src_part)
            if src_sld_el is None:
                continue
            new_num = _next_unused_slide_number(existing_names | set(extra_entries.keys()) | set(slide_xml_cache.keys()))
            new_part = f"ppt/slides/slide{new_num}.xml"
            new_rels_part = _rels_path_for(new_part)
            new_rid = _next_unused_rid(p_rels)

            if src_part in slide_xml_cache:
                src_xml_bytes = etree.tostring(
                    slide_xml_cache[src_part],
                    xml_declaration=True,
                    encoding="UTF-8",
                    standalone=True,
                )
            else:
                src_xml_bytes = zf.read(src_part)
            slide_xml_cache[new_part] = _parse_xml_strict(src_xml_bytes)

            src_rels_part = _rels_path_for(src_part)
            if src_rels_part in extra_entries:
                extra_entries[new_rels_part] = extra_entries[src_rels_part]
            elif src_rels_part in existing_names:
                extra_entries[new_rels_part] = _strip_notes_rel(zf.read(src_rels_part))

            new_rel = etree.SubElement(p_rels, f"{{{REL_NS}}}Relationship")
            new_rel.set("Id", new_rid)
            new_rel.set("Type", SLIDE_REL_TYPE)
            new_rel.set("Target", f"slides/slide{new_num}.xml")

            new_sld_el = etree.Element(f"{{{P_NS}}}sldId")
            new_sld_el.set("id", _next_sld_numeric_id())
            new_sld_el.set(f"{{{R_NS}}}id", new_rid)
            insert_pos = list(s_lst).index(src_sld_el) + 1
            s_lst.insert(insert_pos, new_sld_el)

            ct_ov = etree.SubElement(c_root, f"{{{CT_NS}}}Override")
            ct_ov.set("PartName", f"/{new_part}")
            ct_ov.set("ContentType", SLIDE_CONTENT_TYPE)
            existing_names.add(new_part)

            new_slide_id = str(sop.get("newSlideId") or "").strip()
            if new_slide_id:
                slide_id_to_part[new_slide_id] = new_part

        # 1. Apply pptx.set_text changes
        for change in changes:
            if change.get("action") != "pptx.set_text":
                raise OfficeContractError(
                    f"Unsupported PPTX action: {change.get('action')!r}",
                    OfficeProblem(code="UNSUPPORTED", detail_key="office.error.unsupportedAction", retryable=False),
                )
            shape_ref = change.get("shape")
            if not isinstance(shape_ref, dict):
                raise OfficeContractError(
                    "Missing shape anchor in pptx.set_text",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            slide_id = str(shape_ref.get("slideId") or "").strip()
            shape_id = str(shape_ref.get("shapeId") or "").strip()
            expected_digest = str(shape_ref.get("textDigest") or "").strip()
            new_text = str(change.get("text") if change.get("text") is not None else "")

            _, slide_root = _get_slide_root(slide_id)
            sp = _find_unique_editable_sp(slide_root, shape_id)
            tx_body = sp.find("p:txBody", NS)
            assert tx_body is not None

            if expected_digest:
                cur_text, _ = _extract_txbody_text_and_style(tx_body, theme_colors, "other")
                if text_digest(cur_text) != expected_digest:
                    raise OfficeContractError(
                        f"Shape {slide_id}/{shape_id} textDigest mismatch",
                        OfficeProblem(code="STALE_REVISION", detail_key="office.error.staleRevision", retryable=False),
                    )
            _replace_txbody_text_preserving_style(tx_body, new_text)

        # 2. Apply optional shape typography/alignment style updates
        for upd in style_updates or []:
            if not isinstance(upd, dict):
                continue
            slide_id = str(upd.get("slideId") or "").strip()
            shape_id = str(upd.get("shapeId") or "").strip()
            style = upd.get("style")
            if not slide_id or not shape_id or not isinstance(style, dict):
                continue
            _, slide_root = _get_slide_root(slide_id)
            sp = _find_unique_editable_sp(slide_root, shape_id)
            tx_body = sp.find("p:txBody", NS)
            assert tx_body is not None
            _apply_style_to_txbody(tx_body, style)

        # 3. Apply Phase 3B shape layout operations (move_resize, add_textbox, delete_shape)
        for lop in layout_ops or []:
            if not isinstance(lop, dict):
                continue
            op_kind = str(lop.get("op") or "").strip()
            slide_id = str(lop.get("slideId") or "").strip()
            if not slide_id:
                continue
            _, slide_root = _get_slide_root(slide_id)
            sp_tree = slide_root.find("./p:cSld/p:spTree", NS)
            if sp_tree is None:
                continue
            if op_kind == "move_resize":
                shape_id = str(lop.get("shapeId") or "").strip()
                sp = _find_unique_editable_sp(slide_root, shape_id)
                _set_sp_xfrm_emu(
                    sp,
                    x=float(lop.get("x", 0.1)),
                    y=float(lop.get("y", 0.1)),
                    width=float(lop.get("width", 0.3)),
                    height=float(lop.get("height", 0.12)),
                    slide_w_emu=slide_w_emu,
                    slide_h_emu=slide_h_emu,
                )
            elif op_kind == "add_textbox":
                new_xml_id = _next_slide_shape_id(slide_root)
                new_sp = _build_new_textbox_sp(
                    xml_id=new_xml_id,
                    x=float(lop.get("x", 0.12)),
                    y=float(lop.get("y", 0.65)),
                    width=float(lop.get("width", 0.45)),
                    height=float(lop.get("height", 0.14)),
                    text=str(lop.get("text") or ""),
                    slide_w_emu=slide_w_emu,
                    slide_h_emu=slide_h_emu,
                    style=lop.get("style") if isinstance(lop.get("style"), dict) else None,
                )
                sp_tree.append(new_sp)
            elif op_kind == "delete_shape":
                shape_id = str(lop.get("shapeId") or "").strip()
                sp = _find_unique_editable_sp(slide_root, shape_id)
                sp_tree.remove(sp)

        # 4. Apply delete_slide operations last (after any duplicates have copied what they need)
        for sop in delete_ops:
            src_slide_id = str(sop.get("slideId") or "").strip()
            src_part = slide_id_to_part.get(src_slide_id)
            if not src_part or src_part in removed_entries:
                raise OfficeContractError(
                    f"Unknown slideId for delete_slide: {src_slide_id!r}",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.slideNotFound", retryable=False),
                )
            _, p_rels, c_root, s_lst = _ensure_pres_xml()
            if len(s_lst.findall("p:sldId", NS)) <= 1:
                raise OfficeContractError(
                    "Cannot delete the last remaining slide in a presentation",
                    OfficeProblem(
                        code="INVALID_REQUEST",
                        detail_key="office.pptx.cannotDeleteLastSlide",
                        retryable=False,
                    ),
                )
            src_sld_el, src_rel_el = _find_sld_entry(src_part)
            if src_sld_el is not None:
                s_lst.remove(src_sld_el)
            if src_rel_el is not None:
                p_rels.remove(src_rel_el)
            for ov in list(c_root.findall(f"{{{CT_NS}}}Override")):
                if (ov.get("PartName") or "").lstrip("/") == src_part:
                    c_root.remove(ov)
            removed_entries.add(src_part)
            removed_entries.add(_rels_path_for(src_part))
            slide_xml_cache.pop(src_part, None)
            extra_entries.pop(src_part, None)
            extra_entries.pop(_rels_path_for(src_part), None)

        if pres_root is not None and pres_rels_root is not None and ct_root is not None:
            extra_entries["ppt/presentation.xml"] = etree.tostring(
                pres_root, xml_declaration=True, encoding="UTF-8", standalone=True
            )
            extra_entries[pres_rels_path] = etree.tostring(
                pres_rels_root, xml_declaration=True, encoding="UTF-8", standalone=True
            )
            extra_entries["[Content_Types].xml"] = etree.tostring(
                ct_root, xml_declaration=True, encoding="UTF-8", standalone=True
            )

        # Serialize any newly created slides sitting in slide_xml_cache
        orig_zip_names = {info.filename for info in zf.infolist()}
        for cached_part, cached_root in list(slide_xml_cache.items()):
            if cached_part not in removed_entries and cached_part not in orig_zip_names:
                extra_entries[cached_part] = etree.tostring(
                    cached_root, xml_declaration=True, encoding="UTF-8", standalone=True
                )

        # Write new ZIP copying untouched entries verbatim
        out = io.BytesIO()
        written_names: set[str] = set()
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info in zf.infolist():
                if info.filename in removed_entries:
                    continue
                written_names.add(info.filename)
                if info.filename in extra_entries:
                    zout.writestr(info.filename, extra_entries[info.filename])
                elif info.filename in slide_xml_cache:
                    xml_out = etree.tostring(
                        slide_xml_cache[info.filename],
                        xml_declaration=True,
                        encoding="UTF-8",
                        standalone=True,
                    )
                    zout.writestr(info.filename, xml_out)
                else:
                    zout.writestr(info, zf.read(info.filename))
            for new_name, new_data in extra_entries.items():
                if new_name not in written_names and new_name not in removed_entries:
                    zout.writestr(new_name, new_data)
        return out.getvalue()
    finally:
        zf.close()


def _shape_style_signature(shape: dict[str, Any]) -> tuple[Any, ...]:
    return (
        bool(shape.get("bold")),
        bool(shape.get("italic")),
        bool(shape.get("underline")),
        shape.get("fontSize"),
        shape.get("fontFamily"),
        shape.get("textColor"),
        shape.get("align"),
    )


def compare_pptx_versions(left_bytes: bytes, right_bytes: bytes) -> dict[str, Any]:
    """Compare two PPTX versions slide-by-slide and shape-by-shape (text + style diffs)."""
    left_pres = hydrate_pptx_presentation(left_bytes)
    right_pres = hydrate_pptx_presentation(right_bytes)

    left_slides = {s["slideId"]: s for s in left_pres["slides"]}
    right_slides = {s["slideId"]: s for s in right_pres["slides"]}
    ordered_slide_ids: list[str] = [s["slideId"] for s in right_pres["slides"]]
    for s in left_pres["slides"]:
        if s["slideId"] not in right_slides:
            ordered_slide_ids.append(s["slideId"])

    diffs: list[dict[str, Any]] = []
    for slide_id in ordered_slide_ids:
        l_slide = left_slides.get(slide_id)
        r_slide = right_slides.get(slide_id)
        slide_index = (r_slide or l_slide)["index"]
        l_shapes = {sh["shapeId"]: sh for sh in (l_slide["shapes"] if l_slide else []) if sh["kind"] == "text"}
        r_shapes = {sh["shapeId"]: sh for sh in (r_slide["shapes"] if r_slide else []) if sh["kind"] == "text"}
        all_shape_ids: list[str] = list(r_shapes.keys())
        for sid in l_shapes:
            if sid not in r_shapes:
                all_shape_ids.append(sid)

        for shape_id in all_shape_ids:
            l_sh = l_shapes.get(shape_id)
            r_sh = r_shapes.get(shape_id)
            if l_sh is None and r_sh is not None:
                diffs.append(
                    {
                        "slideId": slide_id,
                        "slideIndex": slide_index,
                        "shapeId": shape_id,
                        "shapeName": r_sh["name"],
                        "kind": "added",
                        "leftText": "",
                        "rightText": r_sh["text"],
                        "styleOnly": False,
                    }
                )
            elif r_sh is None and l_sh is not None:
                diffs.append(
                    {
                        "slideId": slide_id,
                        "slideIndex": slide_index,
                        "shapeId": shape_id,
                        "shapeName": l_sh["name"],
                        "kind": "removed",
                        "leftText": l_sh["text"],
                        "rightText": "",
                        "styleOnly": False,
                    }
                )
            elif l_sh is not None and r_sh is not None:
                text_changed = l_sh["text"] != r_sh["text"]
                style_changed = _shape_style_signature(l_sh) != _shape_style_signature(r_sh)
                if text_changed or style_changed:
                    diffs.append(
                        {
                            "slideId": slide_id,
                            "slideIndex": slide_index,
                            "shapeId": shape_id,
                            "shapeName": r_sh["name"],
                            "kind": "modified",
                            "leftText": l_sh["text"],
                            "rightText": r_sh["text"],
                            "styleOnly": (not text_changed) and style_changed,
                        }
                    )

    return {
        "format": "pptx",
        "leftPresentation": left_pres,
        "rightPresentation": right_pres,
        "diffCount": len(diffs),
        "diffs": diffs,
    }
