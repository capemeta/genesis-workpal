"""Built-in clean Office blank templates and safe non-overwriting creation (§9).

Generates minimal, schema-valid OOXML packages (.xlsx, .docx, .pptx) that pass
package inspection as immediately editable and open cleanly in WorkPal Online
Studio as well as Microsoft Office / WPS Office.
"""

from __future__ import annotations

import io
import os
from pathlib import Path
import re
import secrets
from typing import Any

import docx
from docx.shared import Pt
import openpyxl
from openpyxl.styles import Alignment, Font
from pptx import Presentation
from pptx.util import Inches, Pt as PptxPt

from jiuwenswarm.genesis_office.contract import OfficeContractError, OfficeProblem

SUPPORTED_TEMPLATE_FORMATS: frozenset[str] = frozenset({"xlsx", "docx", "pptx"})

_MIME_BY_FORMAT: dict[str, str] = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

_DEFAULT_BASENAME_BY_FORMAT: dict[str, str] = {
    "xlsx": "未命名表格",
    "docx": "未命名文档",
    "pptx": "未命名演示文稿",
}

_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_STEMS: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def normalize_template_format(raw_format: str) -> str:
    """Validate and normalize requested blank template format."""
    fmt = str(raw_format or "").strip().lower().lstrip(".")
    if fmt not in SUPPORTED_TEMPLATE_FORMATS:
        raise OfficeContractError(
            f"Unsupported blank template format: {raw_format!r}",
            OfficeProblem(
                code="UNSUPPORTED",
                detail_key="office.error.unsupportedFormat",
                retryable=False,
            ),
        )
    return fmt


def sanitize_template_stem(raw_name: str | None, doc_format: str) -> str:
    """Return a safe filename stem (without extension) rejecting traversal & illegal chars."""
    fmt = normalize_template_format(doc_format)
    text = str(raw_name or "").strip()
    if text.lower().endswith(f".{fmt}"):
        text = text[: -(len(fmt) + 1)].strip()
    if not text:
        text = _DEFAULT_BASENAME_BY_FORMAT[fmt]
    if ".." in text or "/" in text or "\\" in text or "\x00" in text:
        raise OfficeContractError(
            "Invalid document filename",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidPath",
                retryable=False,
            ),
        )
    cleaned = _INVALID_FILENAME_CHARS_RE.sub("_", text).strip(" .")
    if not cleaned:
        cleaned = _DEFAULT_BASENAME_BY_FORMAT[fmt]
    if cleaned.upper() in _WINDOWS_RESERVED_STEMS:
        cleaned = f"_{cleaned}"
    return cleaned[:100]


def generate_blank_office_bytes(doc_format: str, *, title: str = "") -> bytes:
    """Build a clean, valid, editable OOXML file in memory for xlsx/docx/pptx."""
    fmt = normalize_template_format(doc_format)
    clean_title = str(title or "").strip()[:120]

    if fmt == "xlsx":
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sheet1"
        ws.views.sheetView[0].showGridLines = True
        # Seed a clean editable grid dimension (12 cols x 24 rows) with neat column widths
        header_font = Font(name="Calibri", size=11)
        default_align = Alignment(vertical="center")
        for col_idx in range(1, 9):
            col_letter = openpyxl.utils.get_column_letter(col_idx)
            ws.column_dimensions[col_letter].width = 16
        cell = ws["A1"]
        cell.value = clean_title if clean_title else ""
        cell.font = header_font
        cell.alignment = default_align
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    if fmt == "docx":
        doc = docx.Document()
        normal_style = doc.styles["Normal"]
        normal_style.font.name = "Calibri"
        normal_style.font.size = Pt(11)
        if clean_title:
            doc.add_heading(clean_title, level=1)
        p = doc.add_paragraph("在此输入正文内容…")
        p.style = normal_style
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    # fmt == "pptx" — widescreen 16:9 clean title slide with editable Title & Subtitle boxes
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6] if len(prs.slide_layouts) > 6 else prs.slide_layouts[0]
    slide = prs.slides.add_slide(blank_layout)

    title_box = slide.shapes.add_textbox(Inches(1.0), Inches(2.1), Inches(11.333), Inches(1.4))
    title_tf = title_box.text_frame
    title_tf.word_wrap = True
    title_p = title_tf.paragraphs[0]
    title_p.text = clean_title or "点击编辑演示文稿标题"
    if title_p.runs:
        title_p.runs[0].font.size = PptxPt(36)
        title_p.runs[0].font.bold = True

    sub_box = slide.shapes.add_textbox(Inches(1.0), Inches(3.75), Inches(11.333), Inches(1.0))
    sub_tf = sub_box.text_frame
    sub_tf.word_wrap = True
    sub_p = sub_tf.paragraphs[0]
    sub_p.text = "副标题或汇报人信息"
    if sub_p.runs:
        sub_p.runs[0].font.size = PptxPt(18)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def create_blank_office_file(
    *,
    base_root: Path,
    rel_folder: str,
    raw_name: str | None,
    doc_format: str,
    title: str = "",
) -> dict[str, Any]:
    """Create a new blank Office file atomically without overwriting any existing file."""
    fmt = normalize_template_format(doc_format)
    stem = sanitize_template_stem(raw_name, fmt)

    resolved_root = base_root.expanduser().resolve()
    resolved_root.mkdir(parents=True, exist_ok=True)

    clean_folder = str(rel_folder or "").strip().replace("\\", "/").strip("/")
    if clean_folder:
        if "\x00" in clean_folder or any(part == ".." for part in clean_folder.split("/")):
            raise OfficeContractError(
                "Target folder escapes allowed root",
                OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.pathOutOfBounds", retryable=False),
            )
        target_dir = (resolved_root / clean_folder).resolve()
    else:
        target_dir = resolved_root

    try:
        target_dir.relative_to(resolved_root)
    except ValueError as exc:
        raise OfficeContractError(
            "Target folder escapes allowed root",
            OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.pathOutOfBounds", retryable=False),
        ) from exc

    target_dir.mkdir(parents=True, exist_ok=True)

    # Auto-increment filename on collision so existing files are never overwritten
    candidate_name = f"{stem}.{fmt}"
    candidate_path = (target_dir / candidate_name).resolve()
    counter = 2
    while candidate_path.exists():
        candidate_name = f"{stem} ({counter}).{fmt}"
        candidate_path = (target_dir / candidate_name).resolve()
        counter += 1
        if counter > 1000:
            raise OfficeContractError(
                "Too many similarly named documents in target folder",
                OfficeProblem(code="LIMIT_EXCEEDED", detail_key="office.error.limitExceeded", retryable=False),
            )

    try:
        candidate_path.relative_to(resolved_root)
    except ValueError as exc:
        raise OfficeContractError(
            "Target file escapes allowed root",
            OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.pathOutOfBounds", retryable=False),
        ) from exc

    doc_title = title.strip() if title and title.strip() else stem
    content = generate_blank_office_bytes(fmt, title=doc_title)

    tmp_path = target_dir / f".{candidate_name}.{secrets.token_hex(6)}.tmp"
    try:
        with tmp_path.open("wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, candidate_path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    rel_path = candidate_path.relative_to(resolved_root).as_posix()
    return {
        "name": candidate_name,
        "path": rel_path,
        "format": fmt,
        "size": len(content),
        "mimeType": _MIME_BY_FORMAT[fmt],
    }
