"""Exact numeric rules and evidence shared by Workbench calculations."""

from decimal import Decimal
from fractions import Fraction
import re
from typing import Any

from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?")


def as_decimal(value: Any) -> Decimal | None:
    """Parse finite, bounded decimal input without removing currency or percent symbols."""
    if type(value) not in (str, int, float, Decimal):
        return None
    raw = str(value).strip()
    if len(raw) > 80 or not _NUMBER.fullmatch(raw):
        return None
    result = Decimal(raw)
    return result if result.adjusted() <= 30 and result.as_tuple().exponent >= -18 else None


def numeric_result(value: Decimal | Fraction | int, scale: int | None = None) -> int | float | str:
    """Keep exact decimal text when an Office/JavaScript number would lose digits."""
    candidate = Fraction(value)
    if scale is None:
        # Inputs have at most 18 fractional decimal places. Sums preserve that precision.
        scale = 18
    factor = 10 ** scale
    scaled = round(candidate * factor)
    whole, remainder = divmod(abs(scaled), factor)
    if not remainder and whole < 10**15:
        return -whole if scaled < 0 else whole
    text = f"{whole}.{remainder:0{scale}d}".rstrip("0").rstrip(".") if remainder else str(whole)
    if scaled < 0:
        text = "-" + text
    if len(Decimal(text).normalize().as_tuple().digits) <= 15 and abs(Decimal(text)) < 10**15:
        return float(text)
    return text


def require_matching_inputs(evidence: dict[str, Any], sources: list[dict[str, Any]]) -> None:
    """Refuse to reuse a result when the immutable inputs no longer match its evidence."""
    if evidence.get("input_digests") != [source.get("records_sha256") for source in sources]:
        raise WorkbenchError(409, "CALCULATION_INPUT_CHANGED", "原数据集已变化，请重新计算或核对。")


def result_status(coverage: str, checks: dict[str, bool], issues: int = 0) -> str:
    """Keep observed discrepancies and coverage uncertainty independent of job completion."""
    if issues:
        return "conflict"
    return "verified" if coverage == "complete" and checks and all(checks.values()) else "unverified"
