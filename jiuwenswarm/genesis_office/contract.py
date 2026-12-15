"""Shared JSON Schema v1 validator, domain checks, and RFC 8785 digest helpers."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "office_messages_v1.json"

MAX_BATCH_OPERATIONS = 100
MAX_BATCH_CELLS = 10_000
MAX_BATCH_BYTES = 1_048_576
MAX_SAFE_INT = 9_007_199_254_740_991

_UTC_DATETIME_RE = re.compile(
    r"\A(?P<year>[0-9]{4})-(?P<month>0[1-9]|1[0-2])-(?P<day>0[1-9]|[12][0-9]|3[01])"
    r"T(?P<hour>[01][0-9]|2[0-3]):(?P<minute>[0-5][0-9]):(?P<second>[0-5][0-9])"
    r"(?:\.(?P<frac>[0-9]{1,9}))?Z\Z"
)

_SCHEMA_CACHE: dict[str, Any] | None = None
_VALIDATOR_CACHE: Draft202012Validator | None = None


@dataclass(frozen=True)
class OfficeProblem:
    """Structured problem payload aligned with the v1 Problem schema."""

    code: str
    detail_key: str
    retryable: bool
    detail_params: dict[str, int | str] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize into a schema-compliant Problem dictionary."""
        result: dict[str, Any] = {
            "code": self.code,
            "detail_key": self.detail_key,
            "retryable": self.retryable,
        }
        if self.detail_params is not None:
            result["detail_params"] = dict(self.detail_params)
        return result


class OfficeContractError(ValueError):
    """Raised when an Office message fails schema or domain validation."""

    def __init__(self, message: str, problem: OfficeProblem) -> None:
        super().__init__(message)
        self.problem = problem


def parse_strict_utc_timestamp(value: str) -> datetime:
    """Parse an RFC 3339 UTC timestamp with real calendar validation.

    Args:
        value: Timestamp string ending with 'Z'.

    Returns:
        Timezone-aware UTC datetime object.

    Raises:
        ValueError: If format or calendar date is invalid (e.g. Feb 30).
    """
    if not isinstance(value, str):
        raise ValueError("Timestamp must be a string")
    match = _UTC_DATETIME_RE.fullmatch(value)
    if match is None:
        raise ValueError(f"Invalid UTC timestamp format: {value!r}")

    year = int(match.group("year"))
    month = int(match.group("month"))
    day = int(match.group("day"))
    hour = int(match.group("hour"))
    minute = int(match.group("minute"))
    second = int(match.group("second"))
    frac = match.group("frac") or ""
    # Python datetime supports microseconds (6 digits); pad or truncate nanoseconds.
    microsecond = int(frac[:6].ljust(6, "0")) if frac else 0

    return datetime(
        year=year,
        month=month,
        day=day,
        hour=hour,
        minute=minute,
        second=second,
        microsecond=microsecond,
        tzinfo=timezone.utc,
    )


def _is_strict_utc_datetime(value: object) -> bool:
    """FormatChecker callback for strict real-calendar UTC date-time."""
    if not isinstance(value, str):
        return True
    try:
        parse_strict_utc_timestamp(value)
    except ValueError:
        return False
    return True


def load_message_schema() -> dict[str, Any]:
    """Load and cache the canonical Office messages v1 JSON Schema."""
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is None:
        with SCHEMA_PATH.open("r", encoding="utf-8") as handle:
            _SCHEMA_CACHE = json.load(handle)
    return _SCHEMA_CACHE


def _get_validator() -> Draft202012Validator:
    """Return a cached Draft 2020-12 validator with strict date-time checks."""
    global _VALIDATOR_CACHE
    if _VALIDATOR_CACHE is None:
        schema = load_message_schema()
        Draft202012Validator.check_schema(schema)
        checker = FormatChecker()
        checker.checks("date-time", ValueError)(_is_strict_utc_datetime)
        _VALIDATOR_CACHE = Draft202012Validator(schema, format_checker=checker)
    return _VALIDATOR_CACHE


def _escape_jcs_string(text: str) -> str:
    """Serialize a JSON string per RFC 8785 / ECMAScript JSON.stringify."""
    out: list[str] = ['"']
    for ch in text:
        code = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _format_jcs_number(value: int | float) -> str:
    """Serialize a finite JSON number compatible with RFC 8785 / ES Number."""
    if isinstance(value, bool):
        raise TypeError("Booleans are not numbers")
    if isinstance(value, int):
        return str(value)
    if not math.isfinite(value):
        raise ValueError("Non-finite numbers are forbidden in canonical JSON")
    if value == 0.0:
        return "0"
    if value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    # Python's shortest round-trip repr matches ES Number serialization for standard ranges,
    # except exponent formatting ('e+05' -> 'e+5' / 'e-07' -> 'e-7').
    text = repr(value)
    if "e" in text or "E" in text:
        mantissa, exp_part = text.lower().split("e", 1)
        sign = exp_part[0] if exp_part[0] in ("+", "-") else "+"
        digits = exp_part[1:] if exp_part[0] in ("+", "-") else exp_part
        exp_int = int(digits)
        if mantissa.endswith(".0"):
            mantissa = mantissa[:-2]
        return f"{mantissa}e{sign}{exp_int}"
    return text


def canonical_json_str(value: Any) -> str:
    """Serialize a JSON-compatible value into RFC 8785 (JCS) canonical JSON."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return _format_jcs_number(value)
    if isinstance(value, str):
        return _escape_jcs_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical_json_str(item) for item in value) + "]"
    if isinstance(value, dict):
        # RFC 8785 orders keys by UTF-16 code units.
        items = sorted(value.items(), key=lambda pair: str(pair[0]).encode("utf-16-be"))
        parts: list[str] = []
        for key, item in items:
            if not isinstance(key, str):
                raise TypeError(f"Canonical JSON object key must be str, got {type(key).__name__}")
            parts.append(f"{_escape_jcs_string(key)}:{canonical_json_str(item)}")
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"Unsupported value type for canonical JSON: {type(value).__name__}")


def canonical_json_bytes(value: Any) -> bytes:
    """Serialize a value to UTF-8 encoded RFC 8785 canonical JSON bytes."""
    return canonical_json_str(value).encode("utf-8")


def _sha256_base64url(data: bytes) -> str:
    """Return an unpadded base64url SHA-256 digest matching schema Version pattern."""
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def compute_content_digest(data: bytes) -> str:
    """Compute SHA-256 base64url digest for binary document content."""
    return _sha256_base64url(data)


def compute_proposal_digest(
    binding: dict[str, Any],
    expected_revision: int,
    changes: list[dict[str, Any]],
    schema_version: int = 1,
) -> str:
    """Compute deterministic RFC 8785 SHA-256 base64url digest for a proposal."""
    payload = {
        "schemaVersion": schema_version,
        "binding": {
            "documentId": binding["documentId"],
            "editSessionId": binding["editSessionId"],
            "bindingEpoch": binding["bindingEpoch"],
        },
        "expectedRevision": expected_revision,
        "changes": changes,
    }
    return _sha256_base64url(canonical_json_bytes(payload))


def _check_finite_numbers(value: Any) -> None:
    """Reject NaN and Infinity recursively because Python json allows them by default."""
    if isinstance(value, float) and not math.isfinite(value):
        raise OfficeContractError(
            "Non-finite floating point numbers are not allowed",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidNumber",
                retryable=False,
            ),
        )
    if isinstance(value, list):
        for item in value:
            _check_finite_numbers(item)
    elif isinstance(value, dict):
        for item in value.values():
            _check_finite_numbers(item)


def _validate_rect_domain(rect: dict[str, Any]) -> tuple[int, int]:
    """Validate half-open Rect invariants and return (row_count, col_count)."""
    row_start = rect["rowStart"]
    row_end = rect["rowEnd"]
    col_start = rect["colStart"]
    col_end = rect["colEnd"]
    if row_start >= row_end or col_start >= col_end:
        raise OfficeContractError(
            "Rect must satisfy rowStart < rowEnd and colStart < colEnd",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidRange",
                retryable=False,
            ),
        )
    return (row_end - row_start, col_end - col_start)


def _validate_span_domain(span: dict[str, Any]) -> None:
    """Validate UTF-16 Span ordering."""
    if span["startUtf16"] > span["endUtf16"]:
        raise OfficeContractError(
            "Span must satisfy startUtf16 <= endUtf16",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidSpan",
                retryable=False,
            ),
        )


def _validate_selection_domain(selection: dict[str, Any]) -> None:
    """Validate domain-level invariants for Selection payloads."""
    kind = selection["kind"]
    if kind == "xlsx.range":
        _validate_rect_domain(selection["range"])
    elif kind == "docx.span":
        _validate_span_domain(selection["span"])
    elif kind == "pdf.region":
        left, top, right, bottom = selection["box"]
        if left >= right or top >= bottom:
            raise OfficeContractError(
                "PDF region box must satisfy left < right and top < bottom",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidRegion",
                    retryable=False,
                ),
            )


def validate_change_batch_domain(changes: list[dict[str, Any]]) -> int:
    """Validate ChangeBatch domain invariants and return total affected cell count.

    Checks:
        - Operation count <= 100
        - Serialized batch payload <= 1 MiB
        - Single-cell target for xlsx.set_formula
        - Exact matrix shape matching for xlsx.set_values
        - Total affected cells <= 10,000
        - Valid UTF-16 span ordering for docx.replace_text
    """
    if len(changes) > MAX_BATCH_OPERATIONS:
        raise OfficeContractError(
            f"ChangeBatch exceeds maximum operations ({MAX_BATCH_OPERATIONS})",
            OfficeProblem(
                code="LIMIT_EXCEEDED",
                detail_key="office.error.batchOperationsExceeded",
                retryable=False,
                detail_params={"limit": MAX_BATCH_OPERATIONS, "unit": "operations"},
            ),
        )

    batch_bytes = len(canonical_json_bytes(changes))
    if batch_bytes > MAX_BATCH_BYTES:
        raise OfficeContractError(
            f"ChangeBatch exceeds maximum payload size ({MAX_BATCH_BYTES} bytes)",
            OfficeProblem(
                code="LIMIT_EXCEEDED",
                detail_key="office.error.batchSizeExceeded",
                retryable=False,
                detail_params={"limit": MAX_BATCH_BYTES, "unit": "bytes"},
            ),
        )

    total_cells = 0
    for change in changes:
        action = change["action"]
        if action == "xlsx.set_values":
            row_count, col_count = _validate_rect_domain(change["range"])
            values = change["values"]
            if len(values) != row_count:
                raise OfficeContractError(
                    "xlsx.set_values row count does not match target range",
                    OfficeProblem(
                        code="INVALID_REQUEST",
                        detail_key="office.error.matrixShapeMismatch",
                        retryable=False,
                    ),
                )
            for row in values:
                if len(row) != col_count:
                    raise OfficeContractError(
                        "xlsx.set_values column count does not match target range",
                        OfficeProblem(
                            code="INVALID_REQUEST",
                            detail_key="office.error.matrixShapeMismatch",
                            retryable=False,
                        ),
                    )
            total_cells += row_count * col_count
        elif action == "xlsx.set_formula":
            row_count, col_count = _validate_rect_domain(change["range"])
            if row_count != 1 or col_count != 1:
                raise OfficeContractError(
                    "xlsx.set_formula must target exactly one cell",
                    OfficeProblem(
                        code="INVALID_REQUEST",
                        detail_key="office.error.formulaTargetNotSingleCell",
                        retryable=False,
                    ),
                )
            total_cells += 1
        elif action == "docx.replace_text":
            _validate_span_domain(change["span"])

        if total_cells > MAX_BATCH_CELLS:
            raise OfficeContractError(
                f"ChangeBatch exceeds maximum cells ({MAX_BATCH_CELLS})",
                OfficeProblem(
                    code="LIMIT_EXCEEDED",
                    detail_key="office.error.batchCellsExceeded",
                    retryable=False,
                    detail_params={"limit": MAX_BATCH_CELLS, "unit": "cells"},
                ),
            )

    return total_cells


def validate_office_message(message: Any) -> dict[str, Any]:
    """Validate an Office protocol v1 message against JSON Schema and domain rules.

    Args:
        message: Candidate decoded JSON payload.

    Returns:
        The validated message dictionary.

    Raises:
        OfficeContractError: With a structured Problem code on any violation.
    """
    if not isinstance(message, dict):
        raise OfficeContractError(
            "Office message must be a JSON object",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidMessage",
                retryable=False,
            ),
        )

    schema_version = message.get("schemaVersion")
    if isinstance(schema_version, int) and not isinstance(schema_version, bool) and schema_version != 1:
        raise OfficeContractError(
            f"Unsupported schemaVersion: {schema_version}",
            OfficeProblem(
                code="UPGRADE_REQUIRED",
                detail_key="office.error.upgradeRequired",
                retryable=False,
            ),
        )

    _check_finite_numbers(message)

    # Check explicit batch operation limit before schema validation so callers receive LIMIT_EXCEEDED.
    raw_changes = message.get("changes")
    if isinstance(raw_changes, list) and len(raw_changes) > MAX_BATCH_OPERATIONS:
        raise OfficeContractError(
            f"ChangeBatch exceeds maximum operations ({MAX_BATCH_OPERATIONS})",
            OfficeProblem(
                code="LIMIT_EXCEEDED",
                detail_key="office.error.batchOperationsExceeded",
                retryable=False,
                detail_params={"limit": MAX_BATCH_OPERATIONS, "unit": "operations"},
            ),
        )

    validator = _get_validator()
    errors = sorted(validator.iter_errors(message), key=lambda err: list(err.path))
    if errors:
        first = errors[0]
        raise OfficeContractError(
            f"Schema validation failed: {first.message}",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.schemaViolation",
                retryable=False,
            ),
        )

    msg_type = message["type"]
    if msg_type == "office.selection":
        _validate_selection_domain(message["selection"])
    elif msg_type in ("office.propose", "office.granted"):
        validate_change_batch_domain(message["changes"])
    elif msg_type == "office.session":
        if message["savedRevision"] > message["revision"]:
            raise OfficeContractError(
                "savedRevision cannot exceed current revision",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidRevision",
                    retryable=False,
                ),
            )

    return message
