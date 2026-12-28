"""Strict binary JSONL integrity reader & logical extraction output contract (Round 2C / G2-14..17).

Reads `ledger.jsonl` and `extracted.jsonl` in binary mode using LF-only physical line splitting so:
- Unicode line separators (U+2028 / U+2029) inside JSON strings never corrupt record boundaries;
- CRLF line endings are tolerated cleanly;
- UTF-8 is strictly decoded per physical line (never using replacement characters);
- Truncated final UTF-8 sequences or truncated JSON at EOF without LF are classified as
  `tail_incomplete` with 1-based physical line number, byte offset, and verified prefix count;
- Valid complete final records without trailing LF are readable read-only (`has_unterminated_final_record=True`),
  but block appending (`missing_trailing_lf`) so two JSON records can never concatenate;
- Source files are NEVER mutated, truncated, or auto-repaired on read.

NOTE: Session `turns.jsonl` in `history_store.py` is intentionally NOT wired to this module.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any, Callable, Literal

from .errors import WorkbenchError
from .task_planning import digest


class JsonlIntegrityError(WorkbenchError):
    """Structured 409 integrity failure carrying diagnostic metadata without leaking raw line data."""

    def __init__(
        self,
        message: str,
        *,
        file_kind: Literal["ledger", "extracted"],
        reason: str,
        line: int,
        verified_count: int,
        byte_offset: int,
        can_continue: bool = False,
        subreason: str | None = None,
        code: str = "WORKBENCH_RESUME_MISMATCH",
    ) -> None:
        detail: dict[str, Any] = {
            "file_kind": file_kind,
            "reason": reason,
            "line": line,
            "verified_count": verified_count,
            "can_continue": can_continue,
            "byte_offset": byte_offset,
        }
        if subreason:
            detail["subreason"] = subreason
        super().__init__(409, code, message, detail)
        self.file_kind = file_kind
        self.reason = reason
        self.line = line
        self.verified_count = verified_count
        self.byte_offset = byte_offset
        self.can_continue = can_continue
        self.subreason = subreason


@dataclass(frozen=True)
class JsonlReadResult:
    """Verified immutable snapshot of a JSONL file."""

    records: list[dict[str, Any]]
    physical_lines: int
    byte_length: int
    ends_with_lf: bool
    has_unterminated_final_record: bool


def read_jsonl_strict(
    path: Path,
    *,
    file_kind: Literal["ledger", "extracted"],
    validator: Callable[[dict[str, Any], int], tuple[str, str] | None] | None = None,
    require_trailing_lf: bool = False,
) -> JsonlReadResult:
    """Strictly parse a JSONL file in binary mode by LF boundaries without ever mutating it."""
    if not path.is_file():
        return JsonlReadResult(
            records=[],
            physical_lines=0,
            byte_length=0,
            ends_with_lf=True,
            has_unterminated_final_record=False,
        )

    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise JsonlIntegrityError(
            "无法读取运行记录文件，请稍后重试核对",
            file_kind=file_kind,
            reason="io_error",
            line=1,
            verified_count=0,
            byte_offset=0,
        ) from exc

    total_len = len(raw_bytes)
    if total_len == 0:
        return JsonlReadResult(
            records=[],
            physical_lines=0,
            byte_length=0,
            ends_with_lf=True,
            has_unterminated_final_record=False,
        )

    # Split strictly by LF (0x0A) so U+2028/U+2029 inside JSON strings never split lines.
    records: list[dict[str, Any]] = []
    pos = 0
    lineno = 0
    last_record_had_lf = True
    last_record_lineno = 0
    last_record_offset = 0

    while pos < total_len:
        lineno += 1
        line_start = pos
        nl_idx = raw_bytes.find(b"\n", pos)
        if nl_idx == -1:
            raw_slice = raw_bytes[pos:]
            has_lf = False
            pos = total_len
            is_last_line = True
        else:
            raw_slice = raw_bytes[pos : nl_idx + 1]
            has_lf = True
            pos = nl_idx + 1
            is_last_line = pos >= total_len

        content_bytes = raw_slice[:-1] if has_lf else raw_slice
        if content_bytes.endswith(b"\r"):
            content_bytes = content_bytes[:-1]

        # Blank line (ASCII spaces/tabs only) does not occupy a record slot.
        if not content_bytes.strip(b" \t"):
            continue

        try:
            text = content_bytes.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            if is_last_line and not has_lf and exc.reason == "unexpected end of data":
                raise JsonlIntegrityError(
                    f"记录文件第 {lineno} 行疑似尾部写入中断（UTF-8 字符不完整），已停止恢复并保留原件",
                    file_kind=file_kind,
                    reason="tail_incomplete",
                    subreason="truncated_utf8",
                    line=lineno,
                    verified_count=len(records),
                    byte_offset=line_start,
                ) from None
            raise JsonlIntegrityError(
                f"记录文件第 {lineno} 行包含非法 UTF-8 字节，已停止恢复并保留原件",
                file_kind=file_kind,
                reason="invalid_utf8",
                line=lineno,
                verified_count=len(records),
                byte_offset=line_start,
            ) from None

        try:
            rec = json.loads(text)
        except ValueError:
            if is_last_line and not has_lf:
                raise JsonlIntegrityError(
                    f"记录文件第 {lineno} 行疑似尾部写入中断（JSON 不完整），已停止恢复并保留原件",
                    file_kind=file_kind,
                    reason="tail_incomplete",
                    subreason="truncated_json",
                    line=lineno,
                    verified_count=len(records),
                    byte_offset=line_start,
                ) from None
            raise JsonlIntegrityError(
                f"记录文件第 {lineno} 行 JSON 语法损坏，已停止恢复并保留原件",
                file_kind=file_kind,
                reason="invalid_json",
                line=lineno,
                verified_count=len(records),
                byte_offset=line_start,
            ) from None

        if not isinstance(rec, dict):
            raise JsonlIntegrityError(
                f"记录文件第 {lineno} 行不是有效的 JSON 对象",
                file_kind=file_kind,
                reason="invalid_record",
                line=lineno,
                verified_count=len(records),
                byte_offset=line_start,
            )

        if validator is not None:
            err = validator(rec, len(records) + 1)
            if err is not None:
                err_reason, err_msg = err
                raise JsonlIntegrityError(
                    err_msg,
                    file_kind=file_kind,
                    reason=err_reason,
                    line=lineno,
                    verified_count=len(records),
                    byte_offset=line_start,
                )

        records.append(rec)
        last_record_had_lf = has_lf
        last_record_lineno = lineno
        last_record_offset = line_start

    has_unterminated = bool(records) and not last_record_had_lf
    if has_unterminated and require_trailing_lf:
        raise JsonlIntegrityError(
            f"记录文件第 {last_record_lineno} 行缺少终止换行符，暂停继续追加以避免记录拼接，请先核对",
            file_kind=file_kind,
            reason="missing_trailing_lf",
            line=last_record_lineno,
            verified_count=len(records),
            byte_offset=last_record_offset,
        )

    return JsonlReadResult(
        records=records,
        physical_lines=lineno,
        byte_length=total_len,
        ends_with_lf=raw_bytes.endswith(b"\n"),
        has_unterminated_final_record=has_unterminated,
    )


def compute_extract_output_id(
    *,
    run_id: str,
    revision: int | str,
    step_id: str,
    scope_key: str = "root",
    loop_path: tuple[str, ...] = (),
) -> str:
    """Compute a deterministic logical output identity for `data.extract_fields` (§5.4).

    Never uses page order, resume count, timestamp, or display label.
    """
    return "ext_" + digest([
        "extract_v1",
        str(run_id),
        str(revision),
        str(step_id),
        str(scope_key or "root"),
        list(loop_path),
    ])[:32]


def _extract_business_content(record: dict[str, Any]) -> dict[str, Any]:
    """Return the timestamp-independent business payload for output_id deduplication (v1 & v2)."""
    if record.get("schema_version") == 2:
        return {
            "schema_version": 2,
            "step_id": record.get("step_id"),
            "columns": record.get("columns"),
            "values_by_alias": record.get("values_by_alias"),
            "missing": record.get("missing"),
            "missing_reasons": record.get("missing_reasons"),
        }
    return {
        "schema_version": 1,
        "step_id": record.get("step_id"),
        "fields": record.get("fields"),
        "missing_reasons": record.get("missing_reasons"),
        "column_identities": record.get("column_identities"),
    }


def read_extracted_jsonl_strict(
    path: Path,
    *,
    require_trailing_lf: bool = False,
) -> tuple[JsonlReadResult, dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Strictly validate `extracted.jsonl` (v1 legacy & v2 alias-keyed), enforcing output_id dedupe and conflict detection.

    Returns `(raw_read_result, by_output_id, deduplicated_records)`.
    """
    by_output_id: dict[str, dict[str, Any]] = {}
    deduped: list[dict[str, Any]] = []

    def validate_extracted(rec: dict[str, Any], _seq: int) -> tuple[str, str] | None:
        step_id = rec.get("step_id")
        if not isinstance(step_id, str) or not step_id.strip():
            return ("invalid_record", "抽取记录缺少有效的步骤标识")

        schema_ver = rec.get("schema_version", 1)
        if schema_ver == 2:
            cols = rec.get("columns")
            vals = rec.get("values_by_alias")
            missing = rec.get("missing", [])
            if (
                not isinstance(cols, list)
                or not all(isinstance(c, dict) and isinstance(c.get("alias"), str) and c["alias"] for c in cols)
                or not isinstance(vals, dict)
                or not isinstance(missing, list)
                or any(not isinstance(m, str) for m in missing)
            ):
                return ("invalid_record", "新版抽取记录缺少有效的列定义或按别名索引的值")
        elif schema_ver == 1:
            fields = rec.get("fields")
            if not isinstance(fields, dict):
                return ("invalid_record", "抽取记录缺少有效的字段对象")
        else:
            return ("unsupported_schema_version", f"当前读取器不支持抽取记录版本 {schema_ver}，请先升级版本后再读取")

        output_id = rec.get("output_id")
        if output_id is not None:
            if not isinstance(output_id, str) or not output_id.strip():
                return ("invalid_record", "抽取记录的输出标识无效")
            existing = by_output_id.get(output_id)
            if existing is not None:
                if _extract_business_content(existing) != _extract_business_content(rec):
                    return ("content_conflict", "同一逻辑输出标识存在不一致的抽取内容，已停止恢复与导出")
                return None
            by_output_id[output_id] = rec
            deduped.append(rec)
        else:
            deduped.append(rec)
        return None

    result = read_jsonl_strict(
        path,
        file_kind="extracted",
        validator=validate_extracted,
        require_trailing_lf=require_trailing_lf,
    )
    return result, by_output_id, deduped


def append_extracted_record_durable(path: Path, record: dict[str, Any]) -> None:
    """Append one complete LF-terminated JSONL record with flush + fsync before publish (§5.4)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    with path.open("ab") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
