"""Read-only PDF Study & Citation engine powered by pypdfium2 (§8.4, office.pdfStudy).

Provides:
- Fast document metadata, page dimensions, and native TOC/bookmark inspection
- On-demand high-DPI PNG page rendering with strict scale/page/size caps
- Pixel-aligned normalized text-span extraction for browser interactive text layer
- Strictly bounded region text & cropped PNG extraction (never dumps whole pages to LLMs)
- Full-document keyword search returning page numbers, snippets, and highlight rects

All PDFium calls are serialized under a re-entrant lock because PDFium is not thread-safe.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import io
import math
import threading
from typing import Any

from jiuwenswarm.genesis_office.contract import OfficeContractError, OfficeProblem

MAX_PDF_BYTES = 50 * 1024 * 1024  # 50 MiB hard cap
MAX_PDF_PAGES = 500
MIN_RENDER_SCALE = 0.75
MAX_RENDER_SCALE = 3.0
DEFAULT_RENDER_SCALE = 1.6
MAX_REGION_IMAGE_DIM = 1400
MAX_REGION_TEXT_CHARS = 8000
MAX_SEARCH_HITS = 60

_PDFIUM_LOCK = threading.RLock()


@dataclass(frozen=True)
class PdfDocumentReport:
    """Read-only PDF inspection summary aligned with Office capability gates."""

    editable: bool
    page_count: int
    encrypted: bool
    searchable: bool
    title: str
    author: str
    read_only_reasons: tuple[str, ...] = ("office.pdf.readOnlyStudyMode",)

    def to_dict(self) -> dict[str, Any]:
        return {
            "editable": self.editable,
            "pageCount": self.page_count,
            "encrypted": self.encrypted,
            "searchable": self.searchable,
            "title": self.title,
            "author": self.author,
            "readOnlyReasons": list(self.read_only_reasons),
        }


def _import_pdfium() -> Any:
    try:
        import pypdfium2 as pdfium  # type: ignore[import-untyped]

        return pdfium
    except Exception as exc:
        raise OfficeContractError(
            "PDF rendering engine (pypdfium2) is not available",
            OfficeProblem(
                code="UNSUPPORTED",
                detail_key="office.error.pdfEngineUnavailable",
                retryable=False,
            ),
        ) from exc


def _open_pdf_document(pdf_bytes: bytes) -> Any:
    """Open PDF bytes under _PDFIUM_LOCK with strict size and encryption checks."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or len(pdf_bytes) == 0:
        raise OfficeContractError(
            "Empty PDF content",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.pdfCorrupt",
                retryable=False,
            ),
        )
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise OfficeContractError(
            "PDF exceeds maximum allowed size",
            OfficeProblem(
                code="LIMIT_EXCEEDED",
                detail_key="office.error.payloadTooLarge",
                retryable=False,
                detail_params={"limit": MAX_PDF_BYTES, "unit": "bytes"},
            ),
        )

    pdfium = _import_pdfium()
    try:
        doc = pdfium.PdfDocument(bytes(pdf_bytes))
    except Exception as exc:
        msg = str(exc).lower()
        if "password" in msg or "encrypt" in msg:
            raise OfficeContractError(
                "Password-protected PDF cannot be opened",
                OfficeProblem(
                    code="UNSUPPORTED",
                    detail_key="office.error.pdfProtected",
                    retryable=False,
                ),
            ) from exc
        raise OfficeContractError(
            "Corrupt or unsupported PDF document",
            OfficeProblem(
                code="UNSUPPORTED",
                detail_key="office.error.pdfCorrupt",
                retryable=False,
            ),
        ) from exc

    if len(doc) <= 0:
        doc.close()
        raise OfficeContractError(
            "PDF contains no pages",
            OfficeProblem(
                code="UNSUPPORTED",
                detail_key="office.error.pdfCorrupt",
                retryable=False,
            ),
        )
    if len(doc) > MAX_PDF_PAGES:
        doc.close()
        raise OfficeContractError(
            "PDF exceeds maximum supported page count",
            OfficeProblem(
                code="LIMIT_EXCEEDED",
                detail_key="office.error.pdfTooManyPages",
                retryable=False,
                detail_params={"limit": MAX_PDF_PAGES, "unit": "operations"},
            ),
        )
    return doc


def _validate_page_number(page: int, page_count: int) -> int:
    if isinstance(page, bool) or not isinstance(page, int) or page < 1 or page > page_count:
        raise OfficeContractError(
            f"PDF page {page!r} out of range 1..{page_count}",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidPage",
                retryable=False,
            ),
        )
    return page


def _clamp_01(val: float) -> float:
    if not math.isfinite(val):
        return 0.0
    return max(0.0, min(1.0, val))


def _page_raw_box(page: Any) -> tuple[float, float, float, float]:
    """Return raw unrotated page box (bx0, by0, bx1, by1) in PDF points."""
    try:
        box = page.get_cropbox()
    except Exception:
        box = None
    if not box or len(box) != 4:
        box = page.get_mediabox()
    bx0, by0, bx1, by1 = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    if bx1 <= bx0 or by1 <= by0:
        w, h = page.get_size()
        return (0.0, 0.0, max(1.0, float(w)), max(1.0, float(h)))
    return (bx0, by0, bx1, by1)


def _raw_point_to_display_norm(
    x: float,
    y: float,
    raw_box: tuple[float, float, float, float],
    rotation: int,
) -> tuple[float, float]:
    """Map raw PDF user-space point to display top-left normalized (dx, dy) in [0..1]."""
    bx0, by0, bx1, by1 = raw_box
    bw = max(1e-6, bx1 - bx0)
    bh = max(1e-6, by1 - by0)
    u = (x - bx0) / bw
    v = (y - by0) / bh
    rot = rotation % 360
    if rot == 90:
        dx, dy = v, u
    elif rot == 180:
        dx, dy = 1.0 - u, v
    elif rot == 270:
        dx, dy = 1.0 - v, 1.0 - u
    else:
        dx, dy = u, 1.0 - v
    return (_clamp_01(dx), _clamp_01(dy))


def _raw_rect_to_display_norm(
    rect: tuple[float, float, float, float],
    raw_box: tuple[float, float, float, float],
    rotation: int,
) -> list[float]:
    """Convert raw PDF rect (left, bottom, right, top) to display top-left [x0, y0, x1, y1]."""
    left, bottom, right, top = rect
    p1 = _raw_point_to_display_norm(left, bottom, raw_box, rotation)
    p2 = _raw_point_to_display_norm(right, top, raw_box, rotation)
    x0 = min(p1[0], p2[0])
    y0 = min(p1[1], p2[1])
    x1 = max(p1[0], p2[0])
    y1 = max(p1[1], p2[1])
    return [round(x0, 5), round(y0, 5), round(x1, 5), round(y1, 5)]


def _display_norm_point_to_raw(
    dx: float,
    dy: float,
    raw_box: tuple[float, float, float, float],
    rotation: int,
) -> tuple[float, float]:
    """Map display top-left normalized point back to raw PDF user-space (x, y)."""
    bx0, by0, bx1, by1 = raw_box
    bw = bx1 - bx0
    bh = by1 - by0
    rot = rotation % 360
    if rot == 90:
        u, v = dy, dx
    elif rot == 180:
        u, v = 1.0 - dx, dy
    elif rot == 270:
        u, v = 1.0 - dy, 1.0 - dx
    else:
        u, v = dx, 1.0 - dy
    return (bx0 + u * bw, by0 + v * bh)


def _display_norm_box_to_raw_rect(
    box: list[float],
    raw_box: tuple[float, float, float, float],
    rotation: int,
) -> tuple[float, float, float, float]:
    """Convert display top-left normalized [x0, y0, x1, y1] to PDF (left, bottom, right, top)."""
    p1 = _display_norm_point_to_raw(box[0], box[1], raw_box, rotation)
    p2 = _display_norm_point_to_raw(box[2], box[3], raw_box, rotation)
    return (min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1]))


def validate_pdf_region_box(box: Any) -> list[float]:
    """Validate normalized [x0, y0, x1, y1] PDF region box matching office_messages_v1.json."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise OfficeContractError(
            "PDF region box must be an array of 4 numbers [x0, y0, x1, y1]",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidRange",
                retryable=False,
            ),
        )
    coords: list[float] = []
    for val in box:
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise OfficeContractError(
                "PDF region box coordinates must be finite numbers",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidRange",
                    retryable=False,
                ),
            )
        fval = float(val)
        if fval < 0.0 or fval > 1.0:
            raise OfficeContractError(
                "PDF region box coordinates must be normalized in [0, 1]",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidRange",
                    retryable=False,
                ),
            )
        coords.append(fval)
    x0, y0, x1, y1 = coords
    if x1 <= x0 or y1 <= y0:
        raise OfficeContractError(
            "PDF region box must have positive width and height",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidRange",
                retryable=False,
            ),
        )
    return [round(x0, 5), round(y0, 5), round(x1, 5), round(y1, 5)]


def inspect_pdf_document(pdf_bytes: bytes) -> tuple[PdfDocumentReport, dict[str, Any]]:
    """Inspect a PDF and return its read-only capability report and lightweight metadata."""
    with _PDFIUM_LOCK:
        doc = _open_pdf_document(pdf_bytes)
        try:
            page_count = len(doc)
            pages: list[dict[str, Any]] = []
            searchable = False
            for idx in range(page_count):
                page = doc[idx]
                try:
                    w, h = page.get_size()
                    pages.append(
                        {
                            "page": idx + 1,
                            "widthPt": round(float(w), 2),
                            "heightPt": round(float(h), 2),
                        }
                    )
                    if not searchable and idx < 3:
                        tp = page.get_textpage()
                        try:
                            if tp.count_chars() > 0:
                                searchable = True
                        finally:
                            tp.close()
                finally:
                    page.close()

            outline: list[dict[str, Any]] = []
            try:
                for item in doc.get_toc():
                    title = str(getattr(item, "title", "") or "").strip()
                    p_idx = getattr(item, "page_index", None)
                    level = int(getattr(item, "level", 0) or 0)
                    if title and isinstance(p_idx, int) and 0 <= p_idx < page_count:
                        outline.append(
                            {
                                "title": title[:160],
                                "page": p_idx + 1,
                                "level": max(0, min(level, 4)),
                            }
                        )
                        if len(outline) >= 300:
                            break
            except Exception:
                outline = []

            title = ""
            author = ""
            try:
                meta = doc.get_metadata_dict(skip_empty=True)
                if isinstance(meta, dict):
                    title = str(meta.get("Title") or "").strip()[:200]
                    author = str(meta.get("Author") or "").strip()[:120]
            except Exception:
                pass

            report = PdfDocumentReport(
                editable=False,
                page_count=page_count,
                encrypted=False,
                searchable=searchable,
                title=title,
                author=author,
            )
            meta_payload: dict[str, Any] = {
                "pageCount": page_count,
                "pages": pages,
                "outline": outline,
                "title": title,
                "author": author,
                "searchable": searchable,
            }
            return report, meta_payload
        finally:
            doc.close()


def render_pdf_page_png(
    pdf_bytes: bytes,
    page_number: int,
    *,
    scale: float = DEFAULT_RENDER_SCALE,
) -> bytes:
    """Render a single 1-based PDF page into PNG bytes."""
    clamped_scale = max(MIN_RENDER_SCALE, min(MAX_RENDER_SCALE, float(scale)))
    with _PDFIUM_LOCK:
        doc = _open_pdf_document(pdf_bytes)
        try:
            valid_page = _validate_page_number(page_number, len(doc))
            page = doc[valid_page - 1]
            try:
                bitmap = page.render(scale=clamped_scale)
                pil_img = bitmap.to_pil()
                buf = io.BytesIO()
                pil_img.save(buf, format="PNG", optimize=False)
                return buf.getvalue()
            finally:
                page.close()
        finally:
            doc.close()


def extract_pdf_page_text_spans(pdf_bytes: bytes, page_number: int) -> dict[str, Any]:
    """Extract positioned normalized text spans for a single 1-based PDF page."""
    with _PDFIUM_LOCK:
        doc = _open_pdf_document(pdf_bytes)
        try:
            valid_page = _validate_page_number(page_number, len(doc))
            page = doc[valid_page - 1]
            try:
                disp_w, disp_h = page.get_size()
                rotation = int(page.get_rotation() or 0)
                raw_box = _page_raw_box(page)
                tp = page.get_textpage()
                try:
                    rect_count = tp.count_rects()
                    spans: list[dict[str, Any]] = []
                    for i in range(rect_count):
                        raw_rect = tp.get_rect(i)
                        text = tp.get_text_bounded(*raw_rect)
                        cleaned = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").strip()
                        if not cleaned:
                            continue
                        norm = _raw_rect_to_display_norm(raw_rect, raw_box, rotation)
                        if norm[2] <= norm[0] or norm[3] <= norm[1]:
                            continue
                        spans.append(
                            {
                                "id": f"p{valid_page}_s{i}",
                                "box": norm,
                                "text": cleaned,
                            }
                        )
                    return {
                        "page": valid_page,
                        "widthPt": round(float(disp_w), 2),
                        "heightPt": round(float(disp_h), 2),
                        "spanCount": len(spans),
                        "spans": spans,
                    }
                finally:
                    tp.close()
            finally:
                page.close()
        finally:
            doc.close()


def extract_pdf_region(
    pdf_bytes: bytes,
    page_number: int,
    box: list[float],
    *,
    include_image: bool = True,
    render_scale: float = 2.0,
) -> dict[str, Any]:
    """Extract ONLY the text and cropped PNG inside a normalized region box on one page.

    Strictly avoids returning full-page text so downstream AI prompts receive only
    the user's selected region plus its page anchor.
    """
    valid_box = validate_pdf_region_box(box)
    clamped_scale = max(1.0, min(MAX_RENDER_SCALE, float(render_scale)))

    with _PDFIUM_LOCK:
        doc = _open_pdf_document(pdf_bytes)
        try:
            valid_page = _validate_page_number(page_number, len(doc))
            page = doc[valid_page - 1]
            try:
                rotation = int(page.get_rotation() or 0)
                raw_box = _page_raw_box(page)
                raw_left, raw_bottom, raw_right, raw_top = _display_norm_box_to_raw_rect(
                    valid_box,
                    raw_box,
                    rotation,
                )

                tp = page.get_textpage()
                try:
                    raw_text = tp.get_text_bounded(raw_left, raw_bottom, raw_right, raw_top)
                finally:
                    tp.close()

                normalized_lines = [line.strip() for line in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
                extracted_text = "\n".join(line for line in normalized_lines if line).strip()
                truncated = False
                if len(extracted_text) > MAX_REGION_TEXT_CHARS:
                    extracted_text = extracted_text[:MAX_REGION_TEXT_CHARS].rstrip() + "…"
                    truncated = True

                result: dict[str, Any] = {
                    "page": valid_page,
                    "box": valid_box,
                    "text": extracted_text,
                    "charCount": len(extracted_text),
                    "truncated": truncated,
                    "isLikelyImageOnly": len(extracted_text) < 4,
                }

                if include_image:
                    bitmap = page.render(scale=clamped_scale)
                    pil_img = bitmap.to_pil()
                    img_w, img_h = pil_img.size
                    px0 = max(0, min(img_w - 1, int(round(valid_box[0] * img_w))))
                    py0 = max(0, min(img_h - 1, int(round(valid_box[1] * img_h))))
                    px1 = max(px0 + 1, min(img_w, int(round(valid_box[2] * img_w))))
                    py1 = max(py0 + 1, min(img_h, int(round(valid_box[3] * img_h))))
                    cropped = pil_img.crop((px0, py0, px1, py1))
                    if cropped.width > MAX_REGION_IMAGE_DIM or cropped.height > MAX_REGION_IMAGE_DIM:
                        cropped.thumbnail((MAX_REGION_IMAGE_DIM, MAX_REGION_IMAGE_DIM))
                    buf = io.BytesIO()
                    cropped.save(buf, format="PNG", optimize=True)
                    png_bytes = buf.getvalue()
                    b64 = base64.b64encode(png_bytes).decode("ascii")
                    result["cropBase64"] = b64
                    result["cropDataUrl"] = f"data:image/png;base64,{b64}"
                    result["cropByteSize"] = len(png_bytes)
                    result["cropWidthPx"] = cropped.width
                    result["cropHeightPx"] = cropped.height

                return result
            finally:
                page.close()
        finally:
            doc.close()


def search_pdf_document(
    pdf_bytes: bytes,
    query: str,
    *,
    max_hits: int = MAX_SEARCH_HITS,
) -> dict[str, Any]:
    """Search across PDF pages and return bounded snippet + highlight boxes."""
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return {"query": "", "hits": [], "totalHits": 0, "truncated": False}

    cap = max(1, min(MAX_SEARCH_HITS, int(max_hits)))
    hits: list[dict[str, Any]] = []
    truncated = False

    with _PDFIUM_LOCK:
        doc = _open_pdf_document(pdf_bytes)
        try:
            for idx in range(len(doc)):
                page = doc[idx]
                try:
                    rotation = int(page.get_rotation() or 0)
                    raw_box = _page_raw_box(page)
                    tp = page.get_textpage()
                    try:
                        total_chars = tp.count_chars()
                        if total_chars <= 0:
                            continue
                        searcher = tp.search(cleaned_query, match_case=False, match_whole_word=False)
                        while True:
                            found = searcher.get_next()
                            if found is None:
                                break
                            char_idx, char_len = found
                            if len(hits) >= cap:
                                truncated = True
                                break
                            rects: list[list[float]] = []
                            try:
                                r_count = tp.count_rects(index=char_idx, count=char_len)
                                for ri in range(r_count):
                                    rects.append(_raw_rect_to_display_norm(tp.get_rect(ri), raw_box, rotation))
                            except Exception:
                                rects = []
                            ctx_start = max(0, char_idx - 28)
                            ctx_count = min(total_chars - ctx_start, char_len + 56)
                            snippet = (
                                tp.get_text_range(ctx_start, ctx_count)
                                .replace("\r\n", " ")
                                .replace("\r", " ")
                                .replace("\n", " ")
                                .strip()
                            )
                            hits.append(
                                {
                                    "page": idx + 1,
                                    "snippet": snippet,
                                    "rects": rects,
                                }
                            )
                    finally:
                        tp.close()
                finally:
                    page.close()
                if truncated:
                    break
        finally:
            doc.close()

    return {
        "query": cleaned_query,
        "hits": hits,
        "totalHits": len(hits),
        "truncated": truncated,
    }
