"""Secure OOXML (.xlsx) package inspector, differential patcher, and round-trip verifier.

Preserves untouched archive parts (styles, themes, charts, drawings, sharedStrings,
comments, conditional formats, relationships) byte-for-byte while applying validated
cell value and formula edits cleanly to target worksheet XMLs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import io
import posixpath
import re
from typing import Any
import zipfile

from lxml import etree

from jiuwenswarm.genesis_office.contract import OfficeContractError, OfficeProblem
from jiuwenswarm.genesis_office.formula_guard import (
    CellRect,
    analyze_restricted_formula,
    col_letters_to_index,
    index_to_col_letters,
    parse_a1_cell,
)

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
XML_NS = "http://www.w3.org/XML/1998/namespace"

CALC_CHAIN_PART = "xl/calcChain.xml"
CALC_CHAIN_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/calcChain"

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

MAX_ZIP_ENTRIES = 2000
MAX_SINGLE_ENTRY_BYTES = 50 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100.0
RATIO_CHECK_THRESHOLD_BYTES = 64 * 1024

_A1_RANGE_RE = re.compile(r"\A([A-Za-z]{1,3}[1-9][0-9]{0,6})(?::([A-Za-z]{1,3}[1-9][0-9]{0,6}))?\Z")
_DOCTYPE_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


def _xml_parser() -> etree.XMLParser:
    """Create a hardened lxml XML parser with XXE, DTD, and network disabled."""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        huge_tree=False,
        load_dtd=False,
        dtd_validation=False,
        remove_blank_text=False,
    )


def _parse_xml_secure(raw: bytes, part_name: str) -> etree._Element:
    """Parse XML bytes securely while explicitly rejecting DTD/ENTITY declarations."""
    if _DOCTYPE_RE.search(raw):
        raise OfficeContractError(
            f"DOCTYPE/ENTITY declaration rejected in OOXML part {part_name}",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.unsafeXml",
                retryable=False,
            ),
        )
    try:
        return etree.fromstring(raw, parser=_xml_parser())
    except etree.XMLSyntaxError as exc:
        raise OfficeContractError(
            f"Malformed XML in OOXML part {part_name}: {exc}",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.corruptArchive",
                retryable=False,
            ),
        ) from exc


@dataclass(frozen=True)
class SheetSummary:
    """Metadata extracted for a single worksheet in a workbook."""

    sheet_id: str
    name: str
    rel_id: str
    part_path: str
    merged_ranges: tuple[CellRect, ...]
    hidden_rows: frozenset[int]
    hidden_cols: frozenset[int]
    has_sheet_protection: bool
    has_array_formula: bool


@dataclass(frozen=True)
class XlsxPackageReport:
    """Security and feature inspection report for an .xlsx archive."""

    editable: bool
    read_only_reasons: tuple[str, ...]
    part_names: tuple[str, ...]
    sheets: tuple[SheetSummary, ...]
    date1904: bool
    has_shared_strings: bool
    has_styles: bool
    has_calc_chain: bool
    chart_parts: tuple[str, ...]
    drawing_parts: tuple[str, ...]
    comment_parts: tuple[str, ...]
    total_uncompressed_bytes: int


@dataclass
class XlsxRoundTripDiff:
    """Structural and cell-level diff between original and exported .xlsx packages."""

    added_parts: list[str] = field(default_factory=list)
    removed_parts: list[str] = field(default_factory=list)
    modified_parts: list[str] = field(default_factory=list)
    unchanged_parts: list[str] = field(default_factory=list)
    preserved_chart_parts: bool = True
    preserved_drawing_parts: bool = True
    preserved_shared_strings: bool = True
    preserved_styles: bool = True
    preserved_comments: bool = True
    changed_cells: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    style_regressions: list[str] = field(default_factory=list)


def _normalize_zip_path(name: str) -> str:
    if name.startswith("/") or name.startswith("\\") or "\\" in name:
        raise OfficeContractError(
            f"Unsafe archive path: {name!r}",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.unsafeArchivePath",
                retryable=False,
            ),
        )
    parts = name.split("/")
    if any(part in ("..", "") for part in parts):
        raise OfficeContractError(
            f"Archive path traversal rejected: {name!r}",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.unsafeArchivePath",
                retryable=False,
            ),
        )
    return name


def _read_safe_zip_entries(xlsx_bytes: bytes) -> dict[str, bytes]:
    """Validate ZIP safety limits and read all entries into memory."""
    if not zipfile.is_zipfile(io.BytesIO(xlsx_bytes)):
        raise OfficeContractError(
            "Payload is not a valid ZIP OOXML archive",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.corruptArchive",
                retryable=False,
            ),
        )

    entries: dict[str, bytes] = {}
    total_uncompressed = 0
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise OfficeContractError(
                f"Archive entry count exceeds limit ({MAX_ZIP_ENTRIES})",
                OfficeProblem(
                    code="LIMIT_EXCEEDED",
                    detail_key="office.error.archiveLimitExceeded",
                    retryable=False,
                ),
            )
        for info in infos:
            if info.is_dir():
                continue
            part_name = _normalize_zip_path(info.filename)
            if part_name in entries:
                raise OfficeContractError(
                    f"Duplicate archive entry rejected: {part_name}",
                    OfficeProblem(
                        code="INVALID_REQUEST",
                        detail_key="office.error.corruptArchive",
                        retryable=False,
                    ),
                )
            if info.file_size > MAX_SINGLE_ENTRY_BYTES:
                raise OfficeContractError(
                    f"Archive entry {part_name} exceeds max single entry size",
                    OfficeProblem(
                        code="LIMIT_EXCEEDED",
                        detail_key="office.error.archiveLimitExceeded",
                        retryable=False,
                    ),
                )
            if info.file_size > RATIO_CHECK_THRESHOLD_BYTES:
                compressed = max(info.compress_size, 1)
                ratio = info.file_size / compressed
                if ratio > MAX_COMPRESSION_RATIO:
                    raise OfficeContractError(
                        f"Suspicious compression ratio ({ratio:.1f}x) in {part_name}",
                        OfficeProblem(
                            code="LIMIT_EXCEEDED",
                            detail_key="office.error.archiveLimitExceeded",
                            retryable=False,
                        ),
                    )
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_TOTAL_UNCOMPRESSED_BYTES:
                raise OfficeContractError(
                    "Archive uncompressed size exceeds limit",
                    OfficeProblem(
                        code="LIMIT_EXCEEDED",
                        detail_key="office.error.archiveLimitExceeded",
                        retryable=False,
                    ),
                )
            data = zf.read(info)
            if len(data) > MAX_SINGLE_ENTRY_BYTES:
                raise OfficeContractError(
                    f"Actual decompressed size of {part_name} exceeds limit",
                    OfficeProblem(
                        code="LIMIT_EXCEEDED",
                        detail_key="office.error.archiveLimitExceeded",
                        retryable=False,
                    ),
                )
            entries[part_name] = data
    return entries


def _parse_range_ref(ref: str) -> CellRect | None:
    match = _A1_RANGE_RE.fullmatch(ref.strip())
    if match is None:
        return None
    r1, c1 = parse_a1_cell(match.group(1))
    if match.group(2):
        r2, c2 = parse_a1_cell(match.group(2))
    else:
        r2, c2 = r1, c1
    return CellRect(
        row_start=min(r1, r2),
        row_end=max(r1, r2) + 1,
        col_start=min(c1, c2),
        col_end=max(c1, c2) + 1,
    )


def _resolve_workbook_rels(entries: dict[str, bytes]) -> dict[str, str]:
    rels_path = "xl/_rels/workbook.xml.rels"
    if rels_path not in entries:
        return {}
    rels_root = _parse_xml_secure(entries[rels_path], rels_path)
    rel_map: dict[str, str] = {}
    for rel in rels_root.findall(f"{{{PKG_REL_NS}}}Relationship"):
        rel_id = rel.get("Id")
        target = rel.get("Target")
        if rel_id and target:
            if target.startswith("/"):
                resolved = target.lstrip("/")
            else:
                resolved = posixpath.normpath(posixpath.join("xl", target))
            rel_map[rel_id] = resolved
    return rel_map


def _is_truthy_xml_flag(value: str | None) -> bool:
    return value in ("1", "true", "True")


def _has_active_workbook_protection(wb_root: etree._Element) -> bool:
    """Return True only when workbookProtection enforces an actual lock or password."""
    prot = wb_root.find(f"{{{MAIN_NS}}}workbookProtection")
    if prot is None:
        return False
    return (
        _is_truthy_xml_flag(prot.get("lockStructure"))
        or _is_truthy_xml_flag(prot.get("lockWindows"))
        or _is_truthy_xml_flag(prot.get("lockRevision"))
        or bool(prot.get("workbookPassword"))
        or bool(prot.get("workbookHashValue"))
        or bool(prot.get("revisionsPassword"))
        or bool(prot.get("revisionsHashValue"))
    )


def _has_active_sheet_protection(ws_root: etree._Element) -> bool:
    """Return True only when sheetProtection enforces sheet/objects/scenarios lock or password."""
    prot = ws_root.find(f"{{{MAIN_NS}}}sheetProtection")
    if prot is None:
        return False
    return (
        _is_truthy_xml_flag(prot.get("sheet"))
        or _is_truthy_xml_flag(prot.get("objects"))
        or _is_truthy_xml_flag(prot.get("scenarios"))
        or bool(prot.get("password"))
        or bool(prot.get("hashValue"))
    )


def inspect_xlsx_package(xlsx_bytes: bytes) -> XlsxPackageReport:
    """Inspect an .xlsx file for security limits, read-only feature gates, and structure."""
    if xlsx_bytes.startswith(OLE2_MAGIC):
        return XlsxPackageReport(
            editable=False,
            read_only_reasons=("encrypted_package",),
            part_names=(),
            sheets=(),
            date1904=False,
            has_shared_strings=False,
            has_styles=False,
            has_calc_chain=False,
            chart_parts=(),
            drawing_parts=(),
            comment_parts=(),
            total_uncompressed_bytes=len(xlsx_bytes),
        )

    entries = _read_safe_zip_entries(xlsx_bytes)
    part_names = tuple(sorted(entries.keys()))
    total_uncompressed = sum(len(data) for data in entries.values())

    reasons: list[str] = []
    if any(name.lower().endswith("vbaproject.bin") for name in part_names):
        reasons.append("vba_macros")
    if any(name.startswith("xl/externalLinks/") for name in part_names):
        reasons.append("external_links")
    if any(name.startswith("xl/pivotTables/") or name.startswith("xl/pivotCache/") for name in part_names):
        reasons.append("pivot_tables")
    if any(name.startswith("_xmlsignatures/") for name in part_names):
        reasons.append("digital_signature")

    if "xl/workbook.xml" not in entries:
        raise OfficeContractError(
            "Missing xl/workbook.xml in OOXML archive",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.corruptArchive",
                retryable=False,
            ),
        )

    wb_root = _parse_xml_secure(entries["xl/workbook.xml"], "xl/workbook.xml")
    if _has_active_workbook_protection(wb_root):
        reasons.append("workbook_protection")

    wb_pr = wb_root.find(f"{{{MAIN_NS}}}workbookPr")
    date1904 = wb_pr is not None and wb_pr.get("date1904") in ("1", "true", "True")

    rel_map = _resolve_workbook_rels(entries)
    sheets_el = wb_root.find(f"{{{MAIN_NS}}}sheets")
    sheets: list[SheetSummary] = []

    if sheets_el is not None:
        for sheet_el in sheets_el.findall(f"{{{MAIN_NS}}}sheet"):
            name = sheet_el.get("name") or ""
            sheet_id = sheet_el.get("sheetId") or ""
            rel_id = sheet_el.get(f"{{{REL_NS}}}id") or ""
            part_path = rel_map.get(rel_id, "")
            merged_ranges: list[CellRect] = []
            hidden_rows: set[int] = set()
            hidden_cols: set[int] = set()
            has_protection = False
            has_array_formula = False

            if part_path and part_path in entries:
                ws_root = _parse_xml_secure(entries[part_path], part_path)
                if _has_active_sheet_protection(ws_root):
                    has_protection = True
                    if "sheet_protection" not in reasons:
                        reasons.append("sheet_protection")

                merge_cells_el = ws_root.find(f"{{{MAIN_NS}}}mergeCells")
                if merge_cells_el is not None:
                    for mc in merge_cells_el.findall(f"{{{MAIN_NS}}}mergeCell"):
                        ref = mc.get("ref")
                        if ref:
                            parsed = _parse_range_ref(ref)
                            if parsed is not None:
                                merged_ranges.append(parsed)

                cols_el = ws_root.find(f"{{{MAIN_NS}}}cols")
                if cols_el is not None:
                    for col_el in cols_el.findall(f"{{{MAIN_NS}}}col"):
                        if col_el.get("hidden") in ("1", "true", "True"):
                            c_min = int(col_el.get("min", "1")) - 1
                            c_max = int(col_el.get("max", "1")) - 1
                            for c_idx in range(c_min, min(c_max + 1, c_min + 2048)):
                                hidden_cols.add(c_idx)

                sheet_data = ws_root.find(f"{{{MAIN_NS}}}sheetData")
                if sheet_data is not None:
                    for row_el in sheet_data.findall(f"{{{MAIN_NS}}}row"):
                        if row_el.get("hidden") in ("1", "true", "True"):
                            r_attr = row_el.get("r")
                            if r_attr and r_attr.isdigit():
                                hidden_rows.add(int(r_attr) - 1)
                        for cell_el in row_el.findall(f"{{{MAIN_NS}}}c"):
                            f_el = cell_el.find(f"{{{MAIN_NS}}}f")
                            if f_el is not None and f_el.get("t") in ("array", "dataTable"):
                                has_array_formula = True
                                if "array_or_dynamic_formula" not in reasons:
                                    reasons.append("array_or_dynamic_formula")

            sheets.append(
                SheetSummary(
                    sheet_id=sheet_id,
                    name=name,
                    rel_id=rel_id,
                    part_path=part_path,
                    merged_ranges=tuple(merged_ranges),
                    hidden_rows=frozenset(hidden_rows),
                    hidden_cols=frozenset(hidden_cols),
                    has_sheet_protection=has_protection,
                    has_array_formula=has_array_formula,
                )
            )

    chart_parts = tuple(name for name in part_names if name.startswith("xl/charts/") and name.endswith(".xml"))
    drawing_parts = tuple(name for name in part_names if name.startswith("xl/drawings/") and name.endswith(".xml"))
    comment_parts = tuple(name for name in part_names if "comments" in name.lower() and name.endswith(".xml"))

    return XlsxPackageReport(
        editable=len(reasons) == 0,
        read_only_reasons=tuple(reasons),
        part_names=part_names,
        sheets=tuple(sheets),
        date1904=date1904,
        has_shared_strings="xl/sharedStrings.xml" in entries,
        has_styles="xl/styles.xml" in entries,
        has_calc_chain=CALC_CHAIN_PART in entries,
        chart_parts=chart_parts,
        drawing_parts=drawing_parts,
        comment_parts=comment_parts,
        total_uncompressed_bytes=total_uncompressed,
    )


def _rects_intersect(a: CellRect, b: CellRect) -> bool:
    return (
        a.row_start < b.row_end
        and a.row_end > b.row_start
        and a.col_start < b.col_end
        and a.col_end > b.col_start
    )


def _find_or_insert_row(sheet_data: etree._Element, row_one_based: int) -> etree._Element:
    """Locate <row r=N> or insert it in ascending numeric row order."""
    children = list(sheet_data)
    for idx, row_el in enumerate(children):
        r_attr = row_el.get("r")
        if r_attr is None or not r_attr.isdigit():
            continue
        r_num = int(r_attr)
        if r_num == row_one_based:
            return row_el
        if r_num > row_one_based:
            new_row = etree.Element(f"{{{MAIN_NS}}}row", r=str(row_one_based))
            sheet_data.insert(idx, new_row)
            return new_row
    new_row = etree.SubElement(sheet_data, f"{{{MAIN_NS}}}row", r=str(row_one_based))
    return new_row


def _find_or_insert_cell(
    row_el: etree._Element,
    row_one_based: int,
    col_zero_based: int,
) -> etree._Element:
    """Locate <c r=COLROW> or insert it in ascending column order."""
    target_ref = f"{index_to_col_letters(col_zero_based)}{row_one_based}"
    children = list(row_el)
    for idx, cell_el in enumerate(children):
        c_ref = cell_el.get("r")
        if not c_ref:
            continue
        if c_ref == target_ref:
            return cell_el
        _, existing_col = parse_a1_cell(c_ref)
        if existing_col > col_zero_based:
            new_cell = etree.Element(f"{{{MAIN_NS}}}c", r=target_ref)
            row_el.insert(idx, new_cell)
            return new_cell
    return etree.SubElement(row_el, f"{{{MAIN_NS}}}c", r=target_ref)


def _set_cell_value_xml(cell_el: etree._Element, value: str | int | float | bool | None) -> None:
    """Update a worksheet <c> element's value while preserving its style `s` attribute."""
    # Remove existing value/formula/inline-string children, keep all attributes except type `t`.
    for child in list(cell_el):
        cell_el.remove(child)
    if "t" in cell_el.attrib:
        del cell_el.attrib["t"]

    if value is None:
        return
    if isinstance(value, bool):
        cell_el.set("t", "b")
        v_el = etree.SubElement(cell_el, f"{{{MAIN_NS}}}v")
        v_el.text = "1" if value else "0"
        return
    if isinstance(value, (int, float)):
        v_el = etree.SubElement(cell_el, f"{{{MAIN_NS}}}v")
        if isinstance(value, float) and value.is_integer():
            v_el.text = str(int(value))
        else:
            v_el.text = str(value)
        return
    if isinstance(value, str):
        cell_el.set("t", "inlineStr")
        is_el = etree.SubElement(cell_el, f"{{{MAIN_NS}}}is")
        t_el = etree.SubElement(is_el, f"{{{MAIN_NS}}}t")
        if value != value.strip() or "\n" in value or value.startswith("0"):
            t_el.set(f"{{{XML_NS}}}space", "preserve")
        t_el.text = value
        return
    raise TypeError(f"Unsupported cell value type: {type(value).__name__}")


def _set_cell_formula_xml(
    cell_el: etree._Element,
    formula: str,
    cached_value: str | int | float | bool | None = None,
) -> None:
    """Update a worksheet <c> element's formula while preserving its style `s` attribute."""
    for child in list(cell_el):
        cell_el.remove(child)
    if "t" in cell_el.attrib:
        del cell_el.attrib["t"]

    f_el = etree.SubElement(cell_el, f"{{{MAIN_NS}}}f")
    # ECMA-376 stores formulas without the leading '=' character.
    f_el.text = formula[1:] if formula.startswith("=") else formula

    if cached_value is not None:
        if isinstance(cached_value, bool):
            cell_el.set("t", "b")
            v_el = etree.SubElement(cell_el, f"{{{MAIN_NS}}}v")
            v_el.text = "1" if cached_value else "0"
        elif isinstance(cached_value, (int, float)):
            v_el = etree.SubElement(cell_el, f"{{{MAIN_NS}}}v")
            v_el.text = str(cached_value)
        elif isinstance(cached_value, str):
            cell_el.set("t", "str")
            v_el = etree.SubElement(cell_el, f"{{{MAIN_NS}}}v")
            v_el.text = cached_value


def _remove_all_cached_values(cell_el: etree._Element) -> None:
    """Remove all cached <v> child elements on a formula cell."""
    for v_el in list(cell_el.findall(f"{{{MAIN_NS}}}v")):
        cell_el.remove(v_el)


def _clear_stale_dependent_formula_caches(
    ws_root: etree._Element,
    modified_coords: set[tuple[int, int]],
) -> None:
    """Clear stale cached <v> values on formulas referencing any modified cell."""
    sheet_data = ws_root.find(f"{{{MAIN_NS}}}sheetData")
    if sheet_data is None:
        return
    for row_el in sheet_data.findall(f"{{{MAIN_NS}}}row"):
        for cell_el in row_el.findall(f"{{{MAIN_NS}}}c"):
            f_el = cell_el.find(f"{{{MAIN_NS}}}f")
            if f_el is None or not f_el.text:
                continue
            try:
                analysis = analyze_restricted_formula("=" + f_el.text.strip())
            except OfficeContractError:
                # For non-restricted existing workbook formulas, defensively clear stale cache.
                _remove_all_cached_values(cell_el)
                continue
            depends_on_modified = any(
                rect.row_start <= r < rect.row_end and rect.col_start <= c < rect.col_end
                for rect in analysis.referenced_rects
                for (r, c) in modified_coords
            )
            if depends_on_modified:
                _remove_all_cached_values(cell_el)


def _enable_full_calc_on_load(workbook_bytes: bytes) -> bytes:
    """Set <calcPr fullCalcOnLoad="1"/> so Excel/WPS recalculates formulas cleanly."""
    wb_root = _parse_xml_secure(workbook_bytes, "xl/workbook.xml")
    calc_pr = wb_root.find(f"{{{MAIN_NS}}}calcPr")
    if calc_pr is None:
        calc_pr = etree.SubElement(wb_root, f"{{{MAIN_NS}}}calcPr")
    calc_pr.set("fullCalcOnLoad", "1")
    return etree.tostring(wb_root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _remove_calc_chain_references(entries: dict[str, bytes]) -> None:
    """Drop stale xl/calcChain.xml and its content-type/relationship pointers."""
    if CALC_CHAIN_PART in entries:
        del entries[CALC_CHAIN_PART]

    ct_part = "[Content_Types].xml"
    if ct_part in entries:
        ct_root = _parse_xml_secure(entries[ct_part], ct_part)
        changed = False
        for override in list(ct_root.findall(f"{{{CT_NS}}}Override")):
            if override.get("PartName") == "/xl/calcChain.xml":
                ct_root.remove(override)
                changed = True
        if changed:
            entries[ct_part] = etree.tostring(
                ct_root,
                xml_declaration=True,
                encoding="UTF-8",
                standalone=True,
            )

    rels_part = "xl/_rels/workbook.xml.rels"
    if rels_part in entries:
        rels_root = _parse_xml_secure(entries[rels_part], rels_part)
        changed = False
        for rel in list(rels_root.findall(f"{{{PKG_REL_NS}}}Relationship")):
            rel_type = rel.get("Type") or ""
            target = (rel.get("Target") or "").lstrip("/")
            if rel_type == CALC_CHAIN_REL_TYPE or target.endswith("calcChain.xml"):
                rels_root.remove(rel)
                changed = True
        if changed:
            entries[rels_part] = etree.tostring(
                rels_root,
                xml_declaration=True,
                encoding="UTF-8",
                standalone=True,
            )


_BUILTIN_NUMFMTS: dict[str, int] = {
    "General": 0,
    "0": 1,
    "0.00": 2,
    "#,##0": 3,
    "#,##0.00": 4,
    "0%": 9,
    "0.00%": 10,
}

_HEX_COLOR_RE = re.compile(r"\A#?([0-9A-Fa-f]{6})\Z")


def _parse_hex_argb(color: str | None) -> str | None:
    if not color or not isinstance(color, str):
        return None
    m = _HEX_COLOR_RE.fullmatch(color.strip())
    if m is None:
        return None
    return "FF" + m.group(1).upper()


class _StylesXmlPatcher:
    """Append-only xl/styles.xml patcher preserving all existing style indices untouched."""

    def __init__(self, styles_bytes: bytes | None) -> None:
        if styles_bytes is not None:
            self.root = _parse_xml_secure(styles_bytes, "xl/styles.xml")
        else:
            self.root = etree.Element(f"{{{MAIN_NS}}}styleSheet")

        self.num_fmts = self.root.find(f"{{{MAIN_NS}}}numFmts")
        self.fonts = self._ensure_section("fonts")
        if len(self.fonts) == 0:
            etree.SubElement(self.fonts, f"{{{MAIN_NS}}}font")
        self.fills = self._ensure_section("fills")
        if len(self.fills) == 0:
            f0 = etree.SubElement(self.fills, f"{{{MAIN_NS}}}fill")
            etree.SubElement(f0, f"{{{MAIN_NS}}}patternFill", patternType="none")
            f1 = etree.SubElement(self.fills, f"{{{MAIN_NS}}}fill")
            etree.SubElement(f1, f"{{{MAIN_NS}}}patternFill", patternType="gray125")
        self.borders = self._ensure_section("borders")
        if len(self.borders) == 0:
            etree.SubElement(self.borders, f"{{{MAIN_NS}}}border")
        self.cell_xfs = self._ensure_section("cellXfs")
        if len(self.cell_xfs) == 0:
            etree.SubElement(self.cell_xfs, f"{{{MAIN_NS}}}xf", numFmtId="0", fontId="0", fillId="0", borderId="0")

        self._font_cache: dict[bytes, int] = {
            etree.tostring(el): idx for idx, el in enumerate(list(self.fonts))
        }
        self._fill_cache: dict[bytes, int] = {
            etree.tostring(el): idx for idx, el in enumerate(list(self.fills))
        }
        self._xf_cache: dict[bytes, int] = {
            etree.tostring(el): idx for idx, el in enumerate(list(self.cell_xfs))
        }
        self._custom_numfmt_by_code: dict[str, int] = {}
        self._next_numfmt_id = 164
        if self.num_fmts is not None:
            for nf in self.num_fmts.findall(f"{{{MAIN_NS}}}numFmt"):
                nid = nf.get("numFmtId")
                code = nf.get("formatCode")
                if nid and nid.isdigit() and code is not None:
                    nid_int = int(nid)
                    self._custom_numfmt_by_code[code] = nid_int
                    self._next_numfmt_id = max(self._next_numfmt_id, nid_int + 1)

    def _ensure_section(self, local_name: str) -> etree._Element:
        existing = self.root.find(f"{{{MAIN_NS}}}{local_name}")
        if existing is not None:
            return existing
        return etree.SubElement(self.root, f"{{{MAIN_NS}}}{local_name}")

    def _resolve_numfmt_id(self, format_code: str) -> int:
        if format_code in _BUILTIN_NUMFMTS:
            return _BUILTIN_NUMFMTS[format_code]
        if format_code in self._custom_numfmt_by_code:
            return self._custom_numfmt_by_code[format_code]
        if self.num_fmts is None:
            self.num_fmts = etree.Element(f"{{{MAIN_NS}}}numFmts")
            self.root.insert(0, self.num_fmts)
        nid = self._next_numfmt_id
        self._next_numfmt_id += 1
        etree.SubElement(self.num_fmts, f"{{{MAIN_NS}}}numFmt", numFmtId=str(nid), formatCode=format_code)
        self.num_fmts.set("count", str(len(self.num_fmts)))
        self._custom_numfmt_by_code[format_code] = nid
        return nid

    def apply_style(self, base_style_idx: int, patch: dict[str, Any]) -> int:
        """Clone base_style_idx, apply style patch, deduplicate, and return new xf index."""
        xfs = list(self.cell_xfs)
        base_xf = xfs[base_style_idx] if 0 <= base_style_idx < len(xfs) else xfs[0]
        new_xf = etree.fromstring(etree.tostring(base_xf))

        # 1. Font updates (bold, italic, fontFamily, fontSize, textColor)
        if any(k in patch for k in ("bold", "italic", "fontFamily", "fontSize", "textColor")):
            base_font_id = int(new_xf.get("fontId") or "0")
            fonts_list = list(self.fonts)
            base_font = fonts_list[base_font_id] if 0 <= base_font_id < len(fonts_list) else fonts_list[0]
            new_font = etree.fromstring(etree.tostring(base_font))

            if "bold" in patch:
                b_el = new_font.find(f"{{{MAIN_NS}}}b")
                if patch["bold"]:
                    if b_el is None:
                        etree.SubElement(new_font, f"{{{MAIN_NS}}}b")
                elif b_el is not None:
                    new_font.remove(b_el)

            if "italic" in patch:
                i_el = new_font.find(f"{{{MAIN_NS}}}i")
                if patch["italic"]:
                    if i_el is None:
                        etree.SubElement(new_font, f"{{{MAIN_NS}}}i")
                elif i_el is not None:
                    new_font.remove(i_el)

            if "fontFamily" in patch and isinstance(patch["fontFamily"], str) and patch["fontFamily"].strip():
                family = patch["fontFamily"].strip()[:64]
                name_el = new_font.find(f"{{{MAIN_NS}}}name")
                if name_el is None:
                    name_el = etree.SubElement(new_font, f"{{{MAIN_NS}}}name")
                name_el.set("val", family)

            if "fontSize" in patch and patch["fontSize"] is not None:
                sz_val = float(patch["fontSize"])
                if 6.0 <= sz_val <= 72.0:
                    sz_el = new_font.find(f"{{{MAIN_NS}}}sz")
                    if sz_el is None:
                        sz_el = etree.SubElement(new_font, f"{{{MAIN_NS}}}sz")
                    sz_el.set("val", str(int(sz_val) if sz_val.is_integer() else sz_val))

            if "textColor" in patch:
                c_el = new_font.find(f"{{{MAIN_NS}}}color")
                argb = _parse_hex_argb(patch["textColor"])
                if argb is None:
                    if c_el is not None:
                        new_font.remove(c_el)
                else:
                    if c_el is None:
                        c_el = etree.SubElement(new_font, f"{{{MAIN_NS}}}color")
                    c_el.attrib.clear()
                    c_el.set("rgb", argb)

            sig = etree.tostring(new_font)
            if sig in self._font_cache:
                font_id = self._font_cache[sig]
            else:
                font_id = len(self.fonts)
                self.fonts.append(new_font)
                self.fonts.set("count", str(len(self.fonts)))
                self._font_cache[sig] = font_id
            new_xf.set("fontId", str(font_id))
            new_xf.set("applyFont", "1")

        # 2. Fill update (bgColor)
        if "bgColor" in patch:
            argb = _parse_hex_argb(patch["bgColor"])
            if argb is None:
                new_xf.set("fillId", "0")
                new_xf.set("applyFill", "1")
            else:
                new_fill = etree.Element(f"{{{MAIN_NS}}}fill")
                pf = etree.SubElement(new_fill, f"{{{MAIN_NS}}}patternFill", patternType="solid")
                etree.SubElement(pf, f"{{{MAIN_NS}}}fgColor", rgb=argb)
                etree.SubElement(pf, f"{{{MAIN_NS}}}bgColor", indexed="64")
                sig = etree.tostring(new_fill)
                if sig in self._fill_cache:
                    fill_id = self._fill_cache[sig]
                else:
                    fill_id = len(self.fills)
                    self.fills.append(new_fill)
                    self.fills.set("count", str(len(self.fills)))
                    self._fill_cache[sig] = fill_id
                new_xf.set("fillId", str(fill_id))
                new_xf.set("applyFill", "1")

        # 3. Number format update
        if "numberFormat" in patch and isinstance(patch["numberFormat"], str) and patch["numberFormat"].strip():
            nid = self._resolve_numfmt_id(patch["numberFormat"].strip())
            new_xf.set("numFmtId", str(nid))
            new_xf.set("applyNumberFormat", "1")

        # 4. Alignment & wrapText update
        if ("align" in patch and patch["align"] in ("left", "center", "right")) or "wrapText" in patch:
            al_el = new_xf.find(f"{{{MAIN_NS}}}alignment")
            if al_el is None:
                al_el = etree.SubElement(new_xf, f"{{{MAIN_NS}}}alignment")
            if "align" in patch and patch["align"] in ("left", "center", "right"):
                al_el.set("horizontal", str(patch["align"]))
            if "wrapText" in patch:
                if patch["wrapText"]:
                    al_el.set("wrapText", "1")
                elif "wrapText" in al_el.attrib:
                    del al_el.attrib["wrapText"]
            new_xf.set("applyAlignment", "1")

        xf_sig = etree.tostring(new_xf)
        if xf_sig in self._xf_cache:
            return self._xf_cache[xf_sig]
        new_idx = len(self.cell_xfs)
        self.cell_xfs.append(new_xf)
        self.cell_xfs.set("count", str(len(self.cell_xfs)))
        self._xf_cache[xf_sig] = new_idx
        return new_idx

    def to_bytes(self) -> bytes:
        return etree.tostring(self.root, xml_declaration=True, encoding="UTF-8", standalone=True)


def patch_xlsx_bytes(
    xlsx_bytes: bytes,
    changes: list[dict[str, Any]],
    *,
    cached_formula_values: dict[tuple[str, int, int], Any] | None = None,
    style_updates: list[dict[str, Any]] | None = None,
) -> bytes:
    """Apply validated xlsx.set_values / xlsx.set_formula changes and optional style updates via differential OOXML patching.

    When `changes` and `style_updates` are both empty (open-and-export test), every archive part
    is copied verbatim with zero mutation.
    """
    report = inspect_xlsx_package(xlsx_bytes)
    entries = _read_safe_zip_entries(xlsx_bytes)
    active_style_updates = list(style_updates or [])

    if not changes and not active_style_updates:
        # Pure open-and-export pass: preserve every single part verbatim.
        out_buf = io.BytesIO()
        with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for part_name, data in entries.items():
                zf.writestr(part_name, data)
        return out_buf.getvalue()

    if not report.editable:
        raise OfficeContractError(
            f"Workbook is read-only due to unsupported features: {', '.join(report.read_only_reasons)}",
            OfficeProblem(
                code="UNSUPPORTED",
                detail_key="office.error.readOnlyWorkbook",
                retryable=False,
            ),
        )

    sheet_lookup: dict[str, SheetSummary] = {}
    for sheet in report.sheets:
        sheet_lookup[sheet.sheet_id] = sheet
        sheet_lookup[sheet.name] = sheet

    # Group edits by worksheet part path.
    edits_by_sheet: dict[str, list[dict[str, Any]]] = {}
    for change in changes:
        action = change["action"]
        if action not in ("xlsx.set_values", "xlsx.set_formula"):
            raise OfficeContractError(
                f"Unsupported XLSX patch action: {action}",
                OfficeProblem(
                    code="UNSUPPORTED",
                    detail_key="office.error.unsupportedAction",
                    retryable=False,
                ),
            )
        rect_dict = change["range"]
        sheet_key = str(rect_dict["sheetId"])
        sheet = sheet_lookup.get(sheet_key)
        if sheet is None or not sheet.part_path or sheet.part_path not in entries:
            raise OfficeContractError(
                f"Worksheet not found for sheetId: {sheet_key!r}",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.sheetNotFound",
                    retryable=False,
                ),
            )

        target_rect = CellRect(
            row_start=int(rect_dict["rowStart"]),
            row_end=int(rect_dict["rowEnd"]),
            col_start=int(rect_dict["colStart"]),
            col_end=int(rect_dict["colEnd"]),
        )
        # Reject writes hitting merged cell ranges or hidden rows/cols (safety boundary).
        for merged in sheet.merged_ranges:
            if _rects_intersect(target_rect, merged):
                raise OfficeContractError(
                    "Writing into merged cell ranges is not allowed in v1",
                    OfficeProblem(
                        code="NOT_ALLOWED",
                        detail_key="office.error.mergedCellWriteNotAllowed",
                        retryable=False,
                    ),
                )
        for r in range(target_rect.row_start, target_rect.row_end):
            if r in sheet.hidden_rows:
                raise OfficeContractError(
                    "Writing into hidden rows is not allowed in v1",
                    OfficeProblem(
                        code="NOT_ALLOWED",
                        detail_key="office.error.hiddenCellWriteNotAllowed",
                        retryable=False,
                    ),
                )
        for c in range(target_rect.col_start, target_rect.col_end):
            if c in sheet.hidden_cols:
                raise OfficeContractError(
                    "Writing into hidden columns is not allowed in v1",
                    OfficeProblem(
                        code="NOT_ALLOWED",
                        detail_key="office.error.hiddenCellWriteNotAllowed",
                        retryable=False,
                    ),
                )

        if action == "xlsx.set_formula":
            analyze_restricted_formula(change["formula"])

        edits_by_sheet.setdefault(sheet.part_path, []).append(change)

    cache_lookup = cached_formula_values or {}
    touched_any_cell = False

    for part_path, sheet_changes in edits_by_sheet.items():
        ws_root = _parse_xml_secure(entries[part_path], part_path)
        sheet_data = ws_root.find(f"{{{MAIN_NS}}}sheetData")
        if sheet_data is None:
            sheet_data = etree.SubElement(ws_root, f"{{{MAIN_NS}}}sheetData")

        modified_coords: set[tuple[int, int]] = set()
        for change in sheet_changes:
            rect = change["range"]
            sheet_key = str(rect["sheetId"])
            row_start = int(rect["rowStart"])
            col_start = int(rect["colStart"])

            if change["action"] == "xlsx.set_values":
                values = change["values"]
                for dr, row_vals in enumerate(values):
                    r_zero = row_start + dr
                    row_el = _find_or_insert_row(sheet_data, r_zero + 1)
                    for dc, cell_val in enumerate(row_vals):
                        c_zero = col_start + dc
                        cell_el = _find_or_insert_cell(row_el, r_zero + 1, c_zero)
                        _set_cell_value_xml(cell_el, cell_val)
                        modified_coords.add((r_zero, c_zero))
                        touched_any_cell = True
            elif change["action"] == "xlsx.set_formula":
                row_el = _find_or_insert_row(sheet_data, row_start + 1)
                cell_el = _find_or_insert_cell(row_el, row_start + 1, col_start)
                cached = cache_lookup.get((sheet_key, row_start, col_start))
                _set_cell_formula_xml(cell_el, change["formula"], cached_value=cached)
                modified_coords.add((row_start, col_start))
                touched_any_cell = True

        _clear_stale_dependent_formula_caches(ws_root, modified_coords)
        entries[part_path] = etree.tostring(
            ws_root,
            xml_declaration=True,
            encoding="UTF-8",
            standalone=True,
        )

    if touched_any_cell:
        entries["xl/workbook.xml"] = _enable_full_calc_on_load(entries["xl/workbook.xml"])
        _remove_calc_chain_references(entries)

    if active_style_updates:
        styles_patcher = _StylesXmlPatcher(entries.get("xl/styles.xml"))
        styles_by_sheet: dict[str, list[dict[str, Any]]] = {}
        for su in active_style_updates:
            sheet_key = str(su.get("sheetId") or "")
            sheet = sheet_lookup.get(sheet_key)
            if sheet is None or not sheet.part_path or sheet.part_path not in entries:
                continue
            styles_by_sheet.setdefault(sheet.part_path, []).append(su)

        for part_path, sheet_style_updates in styles_by_sheet.items():
            ws_root = _parse_xml_secure(entries[part_path], part_path)
            sheet_data = ws_root.find(f"{{{MAIN_NS}}}sheetData")
            if sheet_data is None:
                sheet_data = etree.SubElement(ws_root, f"{{{MAIN_NS}}}sheetData")
            for su in sheet_style_updates:
                style_patch = su.get("style")
                if not isinstance(style_patch, dict) or not style_patch:
                    continue
                r_start = int(su["rowStart"])
                r_end = int(su["rowEnd"])
                c_start = int(su["colStart"])
                c_end = int(su["colEnd"])
                for r_zero in range(r_start, r_end):
                    row_el = _find_or_insert_row(sheet_data, r_zero + 1)
                    for c_zero in range(c_start, c_end):
                        cell_el = _find_or_insert_cell(row_el, r_zero + 1, c_zero)
                        base_s = int(cell_el.get("s") or "0")
                        new_s = styles_patcher.apply_style(base_s, style_patch)
                        cell_el.set("s", str(new_s))
            entries[part_path] = etree.tostring(
                ws_root,
                xml_declaration=True,
                encoding="UTF-8",
                standalone=True,
            )

        entries["xl/styles.xml"] = styles_patcher.to_bytes()

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for part_name, data in entries.items():
            zf.writestr(part_name, data)
    return out_buf.getvalue()


def _extract_sheet_cells(ws_xml: bytes, part_name: str) -> dict[str, dict[str, Any]]:
    """Extract cell ref -> {t, s, v, f, inline} for differential comparison."""
    ws_root = _parse_xml_secure(ws_xml, part_name)
    sheet_data = ws_root.find(f"{{{MAIN_NS}}}sheetData")
    result: dict[str, dict[str, Any]] = {}
    if sheet_data is None:
        return result
    for row_el in sheet_data.findall(f"{{{MAIN_NS}}}row"):
        for cell_el in row_el.findall(f"{{{MAIN_NS}}}c"):
            ref = cell_el.get("r")
            if not ref:
                continue
            f_el = cell_el.find(f"{{{MAIN_NS}}}f")
            v_el = cell_el.find(f"{{{MAIN_NS}}}v")
            is_el = cell_el.find(f"{{{MAIN_NS}}}is")
            inline_text = None
            if is_el is not None:
                inline_text = "".join(t.text or "" for t in is_el.findall(f".//{{{MAIN_NS}}}t"))
            result[ref] = {
                "t": cell_el.get("t"),
                "s": cell_el.get("s"),
                "v": v_el.text if v_el is not None else None,
                "f": f_el.text if f_el is not None else None,
                "inline": inline_text,
            }
    return result


def diff_xlsx_packages(original_bytes: bytes, exported_bytes: bytes) -> XlsxRoundTripDiff:
    """Compare original and exported .xlsx archives at part and worksheet cell granularity."""
    orig_entries = _read_safe_zip_entries(original_bytes)
    exp_entries = _read_safe_zip_entries(exported_bytes)

    orig_keys = set(orig_entries.keys())
    exp_keys = set(exp_entries.keys())

    diff = XlsxRoundTripDiff()
    diff.added_parts = sorted(exp_keys - orig_keys)
    diff.removed_parts = sorted(orig_keys - exp_keys)

    for key in sorted(orig_keys & exp_keys):
        if orig_entries[key] == exp_entries[key]:
            diff.unchanged_parts.append(key)
        else:
            diff.modified_parts.append(key)

    def _all_unchanged(predicate: Any) -> bool:
        targets = [k for k in orig_keys if predicate(k)]
        return all(k in exp_entries and orig_entries[k] == exp_entries[k] for k in targets)

    diff.preserved_chart_parts = _all_unchanged(lambda k: k.startswith("xl/charts/"))
    diff.preserved_drawing_parts = _all_unchanged(lambda k: k.startswith("xl/drawings/"))
    diff.preserved_shared_strings = _all_unchanged(lambda k: k == "xl/sharedStrings.xml")
    diff.preserved_styles = _all_unchanged(lambda k: k == "xl/styles.xml")
    diff.preserved_comments = _all_unchanged(lambda k: "comments" in k.lower())

    for key in diff.modified_parts:
        if key.startswith("xl/worksheets/") and key.endswith(".xml"):
            orig_cells = _extract_sheet_cells(orig_entries[key], key)
            exp_cells = _extract_sheet_cells(exp_entries[key], key)
            sheet_changes: dict[str, dict[str, Any]] = {}
            for ref in sorted(set(orig_cells.keys()) | set(exp_cells.keys())):
                before = orig_cells.get(ref)
                after = exp_cells.get(ref)
                if before != after:
                    sheet_changes[ref] = {"before": before, "after": after}
                    if before is not None and before.get("s") is not None:
                        if after is None or after.get("s") != before.get("s"):
                            diff.style_regressions.append(f"{key}!{ref}")
            if sheet_changes:
                diff.changed_cells[key] = sheet_changes

    return diff
