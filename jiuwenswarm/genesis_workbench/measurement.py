"""Exact numeric rules and evidence shared by Workbench calculations."""

from collections.abc import Sequence
from decimal import Decimal, ROUND_HALF_UP, localcontext
from fractions import Fraction
import re
from typing import Any

from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?")

DEFAULT_PERCENT_DECIMALS = 2
MIN_PERCENT_DECIMALS = 0
MAX_PERCENT_DECIMALS = 6


def normalize_percent_decimals(
    value: Any,
    *,
    default: int = DEFAULT_PERCENT_DECIMALS,
) -> int:
    """Validate and return percentage decimal precision in [0, 6]."""
    if value is None:
        return default
    if type(value) is not int or not (MIN_PERCENT_DECIMALS <= value <= MAX_PERCENT_DECIMALS):
        raise WorkbenchError(
            400,
            "INVALID_PERCENT_DECIMALS",
            f"占比小数位数须为 {MIN_PERCENT_DECIMALS} 至 {MAX_PERCENT_DECIMALS} 的整数",
        )
    return value


def _to_fraction(value: Any) -> Fraction | None:
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, Decimal):
        return Fraction(value) if value.is_finite() else None
    dec = as_decimal(value)
    return Fraction(dec) if dec is not None else None


def allocate_percentages(
    values: Sequence[Any],
    *,
    decimals: int = DEFAULT_PERCENT_DECIMALS,
    tie_keys: Sequence[str] | None = None,
) -> list[Decimal]:
    """Allocate non-negative parts to exact fixed-decimal percentages summing to 100%.

    Uses exact rational arithmetic (``Fraction``) with the Largest Remainder
    (Hamilton) method so rounded percentages sum to exactly ``100 * 10**decimals``
    base units without floating-point drift. Returns an empty list if ``values``
    is empty, contains any negative/non-numeric item, or sums to zero.
    """
    prec = normalize_percent_decimals(decimals)
    if not values:
        return []
    fracs: list[Fraction] = []
    for raw in values:
        frac = _to_fraction(raw)
        if frac is None or frac < 0:
            return []
        fracs.append(frac)
    total = sum(fracs, Fraction(0))
    if total <= 0:
        return []

    scale = 10**prec
    total_units = 100 * scale
    floors: list[int] = []
    remainders: list[Fraction] = []
    for frac in fracs:
        quota = (frac * total_units) / total
        floor_units = quota.numerator // quota.denominator
        floors.append(floor_units)
        remainders.append(quota - floor_units)

    remaining = total_units - sum(floors)
    if remaining > 0:
        keys = tie_keys if tie_keys is not None and len(tie_keys) == len(fracs) else None
        order = sorted(
            range(len(fracs)),
            key=lambda idx: (
                -remainders[idx],
                -fracs[idx],
                str(keys[idx]) if keys is not None else "",
                idx,
            ),
        )
        for idx in order[:remaining]:
            floors[idx] += 1

    return [Decimal(units).scaleb(-prec) for units in floors]


def format_percent(value: Decimal | int | float | str, decimals: int = DEFAULT_PERCENT_DECIMALS) -> str:
    """Format a percentage numeric value with fixed decimal places and trailing '%'."""
    prec = normalize_percent_decimals(decimals)
    if isinstance(value, Decimal):
        dec = value if value.is_finite() else None
    else:
        dec = as_decimal(value)
    if dec is None:
        return ""
    quant = Decimal(1) if prec == 0 else Decimal(1).scaleb(-prec)
    with localcontext() as ctx:
        ctx.prec = max(28, abs(dec.adjusted()) + prec + 8)
        quantized = dec.quantize(quant, rounding=ROUND_HALF_UP)
    if quantized == 0:
        quantized = Decimal(0).scaleb(-prec)
    return f"{quantized:f}%"


def total_percent_label(decimals: int = DEFAULT_PERCENT_DECIMALS) -> str:
    """Return exact 100% label matching ``decimals`` (e.g. '100.00%', '100.0000%', '100%')."""
    return format_percent(Decimal(100), decimals)


def resolve_metadata_percent_decimals(metadata: dict[str, Any] | None) -> int:
    """Read persisted percentage precision from aggregation metadata/derivation, defaulting to 2."""
    if not isinstance(metadata, dict):
        return DEFAULT_PERCENT_DECIMALS
    for container in (
        (metadata.get("derivation") or {}).get("definition") if isinstance(metadata.get("derivation"), dict) else None,
        metadata.get("aggregation") if isinstance(metadata.get("aggregation"), dict) else None,
        metadata,
    ):
        if isinstance(container, dict):
            raw = container.get("percent_decimals")
            if type(raw) is int and MIN_PERCENT_DECIMALS <= raw <= MAX_PERCENT_DECIMALS:
                return raw
            raw_camel = container.get("percentDecimals")
            if type(raw_camel) is int and MIN_PERCENT_DECIMALS <= raw_camel <= MAX_PERCENT_DECIMALS:
                return raw_camel
    return DEFAULT_PERCENT_DECIMALS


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
