"""Safe document & attachment text extractor for Workbench drag-and-drop autofill."""

from __future__ import annotations

import base64
from hashlib import sha256
import io
import mimetypes
import os
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from jiuwenswarm.genesis_library.storage import get_library_root, is_link_entry
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.vision_ocr import VisionCaller, extract_text_via_vision_llm

MAX_FILE_BYTES = 8 * 1024 * 1024  # 8 MB
MAX_UNCOMPRESSED_XML_BYTES = 15 * 1024 * 1024  # 15 MB ZIP bomb guard
MAX_EXTRACTED_CHARS = 12_000
_TEXT_EXTENSIONS = frozenset({
    ".txt", ".md", ".markdown", ".json", ".csv", ".tsv", ".yaml", ".yml",
    ".xml", ".html", ".htm", ".log", ".ini", ".cfg", ".conf", ".sql", ".py", ".js", ".ts",
})
_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})
_FORBIDDEN_DOWNLOAD_SUFFIXES = frozenset({
    ".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".wsf",
    ".scr", ".com", ".dll", ".sys", ".sh", ".app", ".dmg", ".pkg",
})
_WHITESPACE_RE = re.compile(r"[ \t]{2,}")


def get_default_downloads_dirs() -> list[Path]:
    """Return candidate OS Downloads directories (supports Windows relocated Shell Folders)."""
    roots: list[Path] = []
    env_dir = (os.environ.get("JIUWENSWARM_DOWNLOADS_DIR") or "").strip()
    if env_dir:
        try:
            roots.append(Path(env_dir).expanduser().resolve())
        except OSError:
            pass
    if os.name == "nt":
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
                if isinstance(val, str) and val.strip():
                    roots.append(Path(val.strip()).resolve())
        except OSError:
            pass
    try:
        home_dl = (Path.home() / "Downloads").resolve()
        if home_dl not in roots:
            roots.append(home_dl)
    except OSError:
        pass
    return roots


def get_default_downloads_dir() -> Path:
    """Return the primary OS Downloads directory."""
    dirs = get_default_downloads_dirs()
    return dirs[0] if dirs else (Path.home() / "Downloads").resolve()


def _read_zip_member_bounded(zf: zipfile.ZipFile, member: str, max_bytes: int = MAX_UNCOMPRESSED_XML_BYTES) -> bytes:
    info = zf.getinfo(member)
    if info.file_size > max_bytes:
        raise WorkbenchError(413, "FILE_TOO_LARGE", "压缩文档内部体积超出安全上限，已拒绝解析")
    with zf.open(info, "r") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise WorkbenchError(413, "FILE_TOO_LARGE", "压缩文档解压后体积超出安全上限，已拒绝解析")
    return data


def _normalize_extracted_text(text: str) -> tuple[str, bool]:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "\n".join(_WHITESPACE_RE.sub(" ", line).rstrip() for line in cleaned.splitlines())
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) > MAX_EXTRACTED_CHARS:
        return cleaned[:MAX_EXTRACTED_CHARS], True
    return cleaned, False


def _extract_docx_bytes(raw: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            xml_bytes = _read_zip_member_bounded(zf, "word/document.xml")
    except WorkbenchError:
        raise
    except (zipfile.BadZipFile, KeyError) as exc:
        raise WorkbenchError(400, "UNSUPPORTED_FILE", "无法解析 DOCX 文档内容") from exc

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise WorkbenchError(400, "UNSUPPORTED_FILE", "DOCX 文档 XML 结构损坏") from exc

    paragraphs: list[str] = []
    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if tag == "p":
            texts = [t.text for t in elem.iter() if t.tag.split("}")[-1] == "t" and t.text]
            if texts:
                paragraphs.append("".join(texts))
    return "\n".join(paragraphs)


def _extract_xlsx_bytes(raw: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                ss_root = ET.fromstring(_read_zip_member_bounded(zf, "xl/sharedStrings.xml"))
                for si in ss_root.iter():
                    if si.tag.split("}")[-1] == "si":
                        parts = [t.text for t in si.iter() if t.tag.split("}")[-1] == "t" and t.text]
                        shared_strings.append("".join(parts))
            sheet_names = sorted(
                name for name in zf.namelist()
                if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
            )[:3]
            lines: list[str] = []
            for sheet_idx, sheet_name in enumerate(sheet_names, start=1):
                sheet_root = ET.fromstring(_read_zip_member_bounded(zf, sheet_name))
                lines.append(f"--- Sheet {sheet_idx} ---")
                row_count = 0
                for row in sheet_root.iter():
                    if row.tag.split("}")[-1] != "row":
                        continue
                    cells: list[str] = []
                    for cell in row:
                        if cell.tag.split("}")[-1] != "c":
                            continue
                        cell_type = cell.attrib.get("t", "")
                        val = ""
                        for child in cell:
                            ctag = child.tag.split("}")[-1]
                            if ctag == "v" and child.text is not None:
                                if cell_type == "s":
                                    try:
                                        val = shared_strings[int(child.text)]
                                    except (ValueError, IndexError):
                                        val = child.text
                                else:
                                    val = child.text
                            elif ctag == "is":
                                parts = [t.text for t in child.iter() if t.tag.split("}")[-1] == "t" and t.text]
                                val = "".join(parts)
                        cells.append(val.strip())
                    if any(cells):
                        lines.append(" | ".join(cells))
                        row_count += 1
                        if row_count >= 120:
                            break
            return "\n".join(lines)
    except WorkbenchError:
        raise
    except (zipfile.BadZipFile, ET.ParseError) as exc:
        raise WorkbenchError(400, "UNSUPPORTED_FILE", "无法解析 XLSX 表格内容") from exc


def _render_pdf_pages_as_data_urls(raw: bytes, *, max_pages: int = 3) -> list[str]:
    """Render first N pages of a scanned PDF into JPEG data URLs for multimodal Vision OCR."""
    try:
        import fitz  # type: ignore

        doc = fitz.open(stream=raw, filetype="pdf")
        urls: list[str] = []
        try:
            for idx in range(min(len(doc), max_pages)):
                pix = doc[idx].get_pixmap(dpi=150)
                jpg_bytes = pix.tobytes("jpeg")
                b64 = base64.b64encode(jpg_bytes).decode("ascii")
                urls.append(f"data:image/jpeg;base64,{b64}")
        finally:
            doc.close()
        return urls
    except ImportError:
        return []
    except Exception:
        return []


def _extract_pdf_bytes(
    raw: bytes,
    filename: str = "document.pdf",
    *,
    vision_caller: VisionCaller | None = None,
) -> tuple[str, bool]:
    """Extract text from PDF, automatically falling back to Multimodal Vision OCR for scanned PDFs."""
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(raw))
        pages = [(page.extract_text() or "") for page in reader.pages[:20]]
        text = "\n\n".join(p.strip() for p in pages if p.strip())
        if text:
            return text, False
    except ImportError:
        pass
    except Exception:
        pass

    try:
        import fitz  # type: ignore

        doc = fitz.open(stream=raw, filetype="pdf")
        try:
            pages = [doc[i].get_text("text") for i in range(min(len(doc), 20))]
        finally:
            doc.close()
        text = "\n\n".join(p.strip() for p in pages if p.strip())
        if text:
            return text, False
    except ImportError:
        pass
    except Exception:
        pass

    # Scanned image PDF fallback: render first 3 pages and invoke Multimodal Vision OCR.
    page_images = _render_pdf_pages_as_data_urls(raw, max_pages=3)
    if page_images:
        ocr_text = extract_text_via_vision_llm(page_images, filename, vision_caller=vision_caller)
        return ocr_text, True

    raise WorkbenchError(
        422,
        "PDF_TEXT_UNAVAILABLE",
        "未能从该 PDF 中提取纯文本（可能为纯扫描图片且当前环境缺少 PyMuPDF 渲染组件），可直接截图上传图片进行视觉 OCR，或转换为 TXT/DOCX/CSV。",
    )


def extract_text_from_bytes(
    filename: str,
    raw: bytes,
    *,
    vision_caller: VisionCaller | None = None,
) -> tuple[str, bool, str, bool]:
    """Extract normalized UTF-8 text excerpt from uploaded/local file bytes (with Vision OCR for scans/images)."""
    if not raw:
        raise WorkbenchError(400, "EMPTY_FILE", "文件内容为空")
    if len(raw) > MAX_FILE_BYTES:
        raise WorkbenchError(
            413,
            "FILE_TOO_LARGE",
            f"单个附件大小不能超过 {MAX_FILE_BYTES // (1024 * 1024)} MB",
        )

    clean_name = Path(filename or "attachment.txt").name.strip() or "attachment.txt"
    suffix = Path(clean_name).suffix.lower()
    mime_type = mimetypes.guess_type(clean_name)[0] or "application/octet-stream"
    used_vision_ocr = False

    if suffix in _TEXT_EXTENSIONS or mime_type.startswith("text/"):
        raw_text = raw.decode("utf-8", errors="replace")
    elif suffix == ".docx":
        raw_text = _extract_docx_bytes(raw)
        mime_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    elif suffix == ".xlsx":
        raw_text = _extract_xlsx_bytes(raw)
        mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif suffix == ".pdf":
        raw_text, used_vision_ocr = _extract_pdf_bytes(raw, clean_name, vision_caller=vision_caller)
        mime_type = "application/pdf"
    elif suffix in _IMAGE_EXTENSIONS or mime_type.startswith("image/"):
        img_mime = mime_type if mime_type.startswith("image/") else f"image/{suffix.lstrip('.') or 'png'}"
        if img_mime == "image/jpg":
            img_mime = "image/jpeg"
        data_url = f"data:{img_mime};base64,{base64.b64encode(raw).decode('ascii')}"
        raw_text = extract_text_via_vision_llm([data_url], clean_name, vision_caller=vision_caller)
        mime_type = img_mime
        used_vision_ocr = True
    else:
        raise WorkbenchError(
            400,
            "UNSUPPORTED_FILE",
            f"暂不支持自动解析 {suffix or '该类型'} 文件，请上传 TXT / MD / CSV / JSON / DOCX / XLSX / PDF / 图片",
        )

    excerpt, truncated = _normalize_extracted_text(raw_text)
    if not excerpt:
        raise WorkbenchError(422, "EMPTY_EXTRACTED_TEXT", "未能从文件中提取到有效文本内容")
    return excerpt, truncated, mime_type, used_vision_ocr


def decode_uploaded_file_bytes(
    *,
    filename: str,
    content_base64: str,
) -> tuple[str, bytes]:
    """Validate and decode a base64-encoded uploaded attachment."""
    clean_name = Path(str(filename or "").strip()).name
    if not clean_name:
        raise WorkbenchError(400, "INVALID_FILE", "文件名不能为空")
    raw_b64 = str(content_base64 or "").strip()
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    if not raw_b64:
        raise WorkbenchError(400, "EMPTY_FILE", "文件内容不能为空")
    # Pre-check encoded size before allocating decoded buffer.
    if len(raw_b64) > int(MAX_FILE_BYTES * 1.45):
        raise WorkbenchError(
            413,
            "FILE_TOO_LARGE",
            f"单个附件大小不能超过 {MAX_FILE_BYTES // (1024 * 1024)} MB",
        )
    try:
        raw = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise WorkbenchError(400, "INVALID_BASE64", "附件编码格式无效") from exc
    return clean_name, raw


def parse_uploaded_file(
    *,
    filename: str,
    content_base64: str,
    vision_caller: VisionCaller | None = None,
) -> dict[str, Any]:
    """Decode and parse a browser-uploaded or drag-and-dropped file."""
    clean_name, raw = decode_uploaded_file_bytes(
        filename=filename,
        content_base64=content_base64,
    )
    return parse_attachment_bytes(clean_name, raw, source="upload", vision_caller=vision_caller)


def is_ocr_image(filename: str) -> bool:
    """Return whether the filename has a suffix supported by image OCR."""
    return Path(filename).suffix.lower() in _IMAGE_EXTENSIONS


def parse_attachment_bytes(
    filename: str,
    raw: bytes,
    *,
    source: str,
    defer_image_ocr: bool = False,
    vision_caller: VisionCaller | None = None,
) -> dict[str, Any]:
    """Prepare attachment metadata and extract text unless image OCR is deferred."""
    mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    deferred = defer_image_ocr and (is_ocr_image(filename) or mime_type.startswith("image/"))
    if deferred:
        if not raw or not is_ocr_image(filename):
            raise WorkbenchError(400, "INVALID_IMAGE", "仅支持非空的 PNG / JPEG / WebP / BMP 图片")
        if len(raw) > MAX_FILE_BYTES:
            raise WorkbenchError(413, "FILE_TOO_LARGE", "单个附件大小不能超过 8 MB")
        excerpt, truncated, used_vision_ocr = "", False, False
    else:
        excerpt, truncated, mime_type, used_vision_ocr = extract_text_from_bytes(
            filename, raw, vision_caller=vision_caller,
        )
    return {
        "attachment_id": f"att-{uuid.uuid4().hex[:10]}",
        "filename": filename,
        "size_bytes": len(raw),
        "mime_type": mime_type,
        "truncated": truncated,
        "char_count": len(excerpt),
        "text_excerpt": excerpt,
        "source": source,
        "ocr_used": used_vision_ocr,
        **({"image_ocr_pending": True} if deferred else {}),
    }


def _resolve_allowed_local_file(
    local_path: str,
    *,
    allowed_roots: list[Path],
) -> tuple[Path, str]:
    raw = str(local_path or "").strip()
    if not raw:
        raise WorkbenchError(400, "INVALID_PATH", "文件路径不能为空")
    candidate = Path(raw)
    if is_link_entry(candidate):
        raise WorkbenchError(403, "SYMLINK_FORBIDDEN", "不允许读取符号链接文件")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise WorkbenchError(404, "FILE_NOT_FOUND", "指定的文件不存在") from exc
    if not resolved.is_file():
        raise WorkbenchError(400, "INVALID_PATH", "目标不是有效文件")
    for root in allowed_roots:
        try:
            root_resolved = root.resolve()
        except OSError:
            continue
        if resolved.is_relative_to(root_resolved):
            return resolved, str(root_resolved)
    raise WorkbenchError(403, "PATH_NOT_ALLOWED", "仅允许访问「资料库」或浏览器「下载目录」内的文件")


def parse_local_allowed_file(
    local_path: str,
    *,
    source: str = "download",
    library_root: Path | None = None,
    downloads_dir: Path | None = None,
    vision_caller: VisionCaller | None = None,
) -> dict[str, Any]:
    """Safely parse a file residing inside Genesis Library or the user's Downloads folder."""
    resolved, raw, resolved_source = read_local_allowed_file(
        local_path, source=source, library_root=library_root, downloads_dir=downloads_dir,
    )
    attachment = parse_attachment_bytes(resolved.name, raw, source=resolved_source, vision_caller=vision_caller)
    attachment["local_path"] = str(resolved)
    return attachment


def read_local_allowed_file(
    local_path: str,
    *,
    source: str = "download",
    library_root: Path | None = None,
    downloads_dir: Path | None = None,
) -> tuple[Path, bytes, str]:
    """Read bounded bytes from a file under Genesis Library or Downloads."""
    lib_root = (library_root or get_library_root()).resolve()
    dl_roots = [downloads_dir.resolve()] if downloads_dir is not None else get_default_downloads_dirs()
    raw_path = str(local_path or "").strip()
    candidate = Path(raw_path)
    if source == "library" and raw_path and not candidate.is_absolute():
        raw_path = str(lib_root / raw_path.lstrip("/\\"))
    resolved, _ = _resolve_allowed_local_file(raw_path, allowed_roots=[lib_root, *dl_roots])
    with resolved.open("rb") as file:
        raw = file.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise WorkbenchError(
            413,
            "FILE_TOO_LARGE",
            f"单个附件大小不能超过 {MAX_FILE_BYTES // (1024 * 1024)} MB",
        )
    return resolved, raw, "library" if resolved.is_relative_to(lib_root) else (source or "download")


def is_forbidden_download_suffix(path: Path) -> bool:
    return path.suffix.lower() in _FORBIDDEN_DOWNLOAD_SUFFIXES


def _normalize_table_headers(raw_headers: list[Any]) -> list[str]:
    if len(raw_headers) > 512:
        raise WorkbenchError(413, "TABLE_TOO_WIDE", "数据列超过 512 列，请选择必要字段重新导出")
    headers: list[str] = []
    for cell in raw_headers:
        label = str(cell if cell is not None else "").strip()
        if not label or len(label) > 120 or label in headers:
            raise WorkbenchError(400, "TABLE_COLUMN_CONFLICT", "表头为空、过长或重复，请核对后重新导出")
        headers.append(label)
    return headers


def _stringify_cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (bool, int, float)):
        return value
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat(sep=" ")
        except TypeError:
            return value.isoformat()
    return str(value)


def _xlsx_values(sheet):
    """Pair typed cells with original numeric tokens, without loading the sheet in memory."""
    from decimal import Decimal
    from openpyxl.xml.functions import iterparse

    def numbers(stream):
        # Keep at most one XML row. Openpyxl converts decimal tokens to binary floats.
        parent = None
        for event, node in iterparse(stream, events=("start", "end")):
            if event == "start":
                if node.tag.endswith("}sheetData"):
                    parent = node
            elif node.tag.endswith("}row") and parent is not None:
                for cell in node:
                    if cell.get("t", "n") == "n":
                        raw = cell.findtext("{*}v")
                        if raw:
                            yield cell.get("r"), raw
                parent.clear()

    sheet.reset_dimensions()
    with sheet.parent._archive.open(sheet._worksheet_path) as stream:
        tokens = iter(numbers(stream))
        current = None
        for row in sheet.rows:
            values = []
            for cell in row:
                if cell.data_type in {"f", "e"}:
                    raise WorkbenchError(400, "WORKBOOK_FORMULA", "存在公式或错误值，请导出为纯值表格")
                value = cell.value
                if type(value) is float:
                    while current is None or current[0] != cell.coordinate:
                        current = next(tokens, None)
                        if current is None:
                            raise WorkbenchError(400, "INVALID_TABLE_FILE", "无法核对工作簿数值")
                    raw = current[1]
                    if Decimal(raw) != Decimal(str(value)):
                        value = raw
                values.append(value)
            yield values


def _unique_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Ambiguous JSON object")
    return data


def _invalid_number(token):
    raise ValueError("Non-finite number")


def extract_records_from_table_file(
    local_path: str,
    *,
    sheet_name: str | None = None,
    library_root: Path | None = None,
    downloads_dir: Path | None = None,
    extra_allowed_roots: list[Path] | None = None,
    max_records: int = 10_000,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Safely parse a downloaded or library CSV/TSV/XLSX/JSON table into structured records."""
    import csv
    import json

    lib_root = (library_root or get_library_root()).resolve()
    dl_roots = [downloads_dir.resolve()] if downloads_dir is not None else get_default_downloads_dirs()
    allowed = [lib_root, *dl_roots, *(r.resolve() for r in (extra_allowed_roots or []))]
    resolved, _ = _resolve_allowed_local_file(local_path, allowed_roots=allowed)
    if is_forbidden_download_suffix(resolved):
        raise WorkbenchError(403, "FORBIDDEN_FILE_TYPE", "出于安全限制，不允许读取可执行或脚本类文件")
    size = resolved.stat().st_size
    if size <= 0:
        raise WorkbenchError(400, "EMPTY_FILE", "文件内容为空")
    if size > MAX_FILE_BYTES:
        raise WorkbenchError(
            413,
            "FILE_TOO_LARGE",
            f"单个数据文件大小不能超过 {MAX_FILE_BYTES // (1024 * 1024)} MB",
        )

    suffix = resolved.suffix.lower()
    cap = max(1, min(int(max_records or 10_000), 10_000))
    records: list[dict[str, Any]] = []
    truncated = False
    chosen_sheet = ""

    with resolved.open("rb") as stream:
        raw_bytes = stream.read(MAX_FILE_BYTES + 1)
    if len(raw_bytes) != size:
        raise WorkbenchError(400, "TABLE_FILE_CHANGED", "文件读取期间发生变化，请重新导出")
    if suffix in {".csv", ".tsv"}:
        text = None
        for encoding in ("utf-8-sig", "gb18030", "utf-8"):
            try:
                text = raw_bytes.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise WorkbenchError(400, "INVALID_TABLE_ENCODING", "无法无损读取文件，请导出 UTF-8 表格")
        delimiter = "\t" if suffix == ".tsv" else ","
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        raw_rows = [row for row in reader if row]
        if len(raw_rows) < 1:
            raise WorkbenchError(400, "EMPTY_TABLE_FILE", "表格文件没有可解析的表头或数据")
        headers = _normalize_table_headers(raw_rows[0])
        for row in raw_rows[1:]:
            if len(records) >= cap:
                truncated = True
                break
            if len(row) != len(headers):
                raise WorkbenchError(400, "TABLE_COLUMN_CONFLICT", "列数与表头不符，请核对文件")
            records.append(dict(zip(headers, row)))
    elif suffix == ".xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=False)
        try:
            if sheet_name and sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
            elif sheet_name:
                raise WorkbenchError(400, "SHEET_NOT_FOUND", f"未找到工作表「{sheet_name}」")
            else:
                ws = wb.active
            chosen_sheet = ws.title
            headers: list[str] | None = None
            for vals in _xlsx_values(ws):
                if not any(v is not None for v in vals):
                    continue
                if headers is None:
                    while vals and (vals[-1] is None or not str(vals[-1]).strip()):
                        vals.pop()
                    if not vals:
                        continue
                    headers = _normalize_table_headers(vals)
                    continue
                if len(records) >= cap:
                    truncated = True
                    break
                if any(v is not None for v in vals[len(headers):]):
                    raise WorkbenchError(400, "TABLE_COLUMN_CONFLICT", "数据列超过表头，请核对文件")
                padded = [*vals[: len(headers)], *([None] * max(0, len(headers) - len(vals)))]
                records.append({headers[i]: _stringify_cell(padded[i]) for i in range(len(headers))})
        finally:
            wb.close()
        if not headers:
            raise WorkbenchError(400, "EMPTY_TABLE_FILE", "Excel 工作表没有可识别的表头行")
    elif suffix == ".json":
        try:
            parsed = json.loads(raw_bytes.decode("utf-8-sig"), parse_float=str,
                                object_pairs_hook=_unique_object, parse_constant=_invalid_number)
        except ValueError as exc:
            raise WorkbenchError(400, "INVALID_JSON_FILE", "JSON 数据文件格式无效") from exc
        if isinstance(parsed, list):
            items = parsed
        elif isinstance(parsed, dict):
            containers = [parsed]
            if isinstance(parsed.get("data"), dict):
                containers.append(parsed["data"])
            candidates = [obj[name] for obj in containers for name in ("items", "rows", "records", "list", "data")
                          if isinstance(obj.get(name), list)]
            if len(candidates) != 1:
                raise WorkbenchError(400, "INVALID_JSON_FILE", "JSON 文件需要唯一的记录数组")
            items = candidates[0]
        else:
            raise WorkbenchError(400, "INVALID_JSON_FILE", "JSON 文件必须是对象数组或包含记录数组的对象")
        valid_rows = [row for row in items if isinstance(row, dict)]
        if len(valid_rows) != len(items):
            raise WorkbenchError(400, "INVALID_JSON_FILE", "记录数组包含非对象行")
        if len(valid_rows) > cap:
            truncated = True
        records = valid_rows[:cap]
    else:
        raise WorkbenchError(
            400,
            "UNSUPPORTED_TABLE_FILE",
            f"导入数据集目前支持 .xlsx、.csv、.tsv 或 .json 文件（当前为 {suffix or '未知类型'}）",
        )

    return records, {
        "filename": resolved.name,
        "file_path": str(resolved),
        "format": suffix.lstrip("."),
        "file_digest": sha256(raw_bytes).hexdigest(),
        **({"sheet_name": chosen_sheet} if chosen_sheet else {}),
        "row_count": len(records),
        "truncated": truncated,
    }
