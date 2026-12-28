"""Unified operation observation, per-field extraction scoping, strict receipt validation & lossless export helpers (Round 3A).

Covers: G1-01..03, G1-05..06, G1-10..14, G1-18..19, G1-21 (design §3.1-3.3, §3.5).
Design borrowings:
- MiniSkydive runtime.py:479: strict action-vs-observation causality via correlation IDs (zero screen capture);
- open-skydive structured.py:53: exact key-set partitioning and strict type checks on structured replies;
- Skyvern runResultFields.ts:24/143/172: discriminated union (`value` vs `gap`) separating genuine `0`/`false`/`""` from `missing`/`ambiguous`/`not_a_number`/`redacted`/`truncated`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Literal

from .errors import WorkbenchError

DispatchState = Literal["not_dispatched", "dispatched", "unknown"]
ObservationState = Literal["satisfied", "pending", "contradicted", "inconclusive"]
ProgressState = Literal["advanced", "unchanged", "unknown"]
GapReason = Literal[
    "missing",
    "ambiguous",
    "scope_missing",
    "scope_ambiguous",
    "not_a_number",
    "redacted",
    "truncated",
    "restricted",
    "unknown",
]

_VALID_MISSING_REASONS = frozenset({
    "missing",
    "ambiguous",
    "scope_missing",
    "scope_ambiguous",
    "unknown",
})
_METADATA_EXPORT_HEADERS = frozenset({"序号", "步骤 ID", "来源行摘要", "时间(UTC)"})
_FORMULA_PREFIX_CHARS = ("=", "+", "-", "@", "\t", "\r")
_MAX_EXPORT_HEADER_LEN = 48
_MASKED_VALUE_RE = re.compile(r"^(?:\*{3,}|\[已脱敏\]|\[REDACTED\])$", re.IGNORECASE)


@dataclass(frozen=True)
class FieldReading:
    """Discriminated reading separating genuine values (`0`, `false`, `""`) from gaps (G1-18)."""

    kind: Literal["value", "gap"]
    value: Any = None
    reason: GapReason | None = None

    def to_dict(self) -> dict[str, Any]:
        if self.kind == "value":
            return {"kind": "value", "value": self.value}
        return {"kind": "gap", "reason": self.reason or "unknown"}


def classify_field_reading(
    raw_value: Any,
    *,
    present: bool = True,
    expect_numeric: bool = False,
    gap_reason: GapReason | None = None,
    restricted: bool = False,
    truncated: bool = False,
) -> FieldReading:
    """Classify a field observation without collapsing missing/restricted/unparseable into 0 or '' (G1-18)."""
    if restricted:
        return FieldReading(kind="gap", reason="restricted")
    if truncated:
        return FieldReading(kind="gap", reason="truncated")
    if gap_reason is not None:
        return FieldReading(kind="gap", reason=gap_reason)
    if not present or raw_value is None:
        return FieldReading(kind="gap", reason="missing")
    if isinstance(raw_value, str) and _MASKED_VALUE_RE.fullmatch(raw_value.strip()):
        return FieldReading(kind="gap", reason="redacted")
    if expect_numeric:
        if isinstance(raw_value, bool):
            return FieldReading(kind="gap", reason="not_a_number")
        text = str(raw_value).replace(",", "").strip()
        if not text:
            return FieldReading(kind="gap", reason="missing")
        try:
            dec = Decimal(text)
            if not dec.is_finite():
                return FieldReading(kind="gap", reason="not_a_number")
            return FieldReading(kind="value", value=dec)
        except InvalidOperation:
            return FieldReading(kind="gap", reason="not_a_number")
    # Preserve genuine "", "0", 0, "false", False distinctly as values!
    return FieldReading(kind="value", value=raw_value)


@dataclass(frozen=True)
class StepObservation:
    """Normalized internal observation produced by the adapter after a host call (§3.1)."""

    dispatch: DispatchState
    observation: ObservationState
    progress: ProgressState
    effect: Literal["read", "write"] = "read"
    correlation_id: str | None = None
    reason_code: str | None = None
    readings: dict[str, FieldReading] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dispatch": self.dispatch,
            "observation": self.observation,
            "progress": self.progress,
            "effect": self.effect,
            **({"correlation_id": self.correlation_id} if self.correlation_id else {}),
            **({"reason_code": self.reason_code} if self.reason_code else {}),
            **({"readings": {k: v.to_dict() for k, v in self.readings.items()}} if self.readings else {}),
        }


@dataclass(frozen=True)
class ValidatedExtractReceipt:
    """Validated result of one `data.extract_fields` host call (G1-06, G1-13, G1-18, G1-21)."""

    ok: bool
    error_code: str | None
    values_by_alias: dict[str, Any]
    missing: list[str]
    missing_reasons: dict[str, str]
    readings: dict[str, FieldReading]
    failed_required_aliases: list[str]
    single_heal_target_ref: str | None
    protocol_invalid: bool
    observation: StepObservation


def resolve_target_scope_payload(
    target_ref: str,
    *,
    targets: dict[str, Any],
    row_ctx: dict[str, Any] | None,
    effective_strategies: Any | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve one target's explicit scope chain (`$current_row` or container target).

    Returns `(scope_payload, error_code)`. Never falls back to page root when a target
    declares a `within_ref` that is missing, cyclic, or lacks row context (G1-19).
    """
    spec = targets.get(target_ref)
    if not isinstance(spec, dict):
        return None, "SCOPE_MISSING"
    within_ref = spec.get("within_ref")
    if not within_ref:
        return {}, None

    visited: set[str] = {target_ref}
    chain_strategies: list[list[dict[str, Any]]] = []
    cur = within_ref
    while cur:
        if cur == "$current_row":
            if not row_ctx:
                return None, "ROW_CONTEXT_MISSING"
            payload: dict[str, Any] = {"withinRow": row_ctx}
            if chain_strategies:
                # Innermost container resolved inside the row.
                payload["withinStrategies"] = chain_strategies[0]
            return payload, None
        if cur in visited or len(visited) > 8:
            return None, "SCOPE_CYCLE"
        visited.add(cur)
        parent = targets.get(cur)
        if not isinstance(parent, dict):
            return None, "SCOPE_MISSING"
        strats = (
            effective_strategies(cur)
            if callable(effective_strategies)
            else list(parent.get("strategies") or [])
        )
        if not strats:
            return None, "SCOPE_MISSING"
        chain_strategies.append(strats)
        cur = parent.get("within_ref")

    # Static container chain (outermost -> innermost; pass innermost or chain for DOM resolution).
    if len(chain_strategies) == 1:
        return {"withinStrategies": chain_strategies[0]}, None
    return {"withinStrategiesChain": list(reversed(chain_strategies))}, None


def build_extract_fields_payload(
    step: dict[str, Any],
    *,
    targets: dict[str, Any],
    row_ctx: dict[str, Any] | None,
    expected_origin: str | None,
    correlation_id: str,
    effective_strategies: Any | None = None,
    step_scope_payload: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None, list[str], dict[str, str]]:
    """Build a per-field scoped DOM request for `data.extract_fields` (shared by single-step & full-run).

    Returns `(dom_payload, precheck_error_code, declared_aliases, alias_to_target_ref)`.
    """
    raw_fields = step.get("fields") or []
    if not isinstance(raw_fields, list) or not raw_fields:
        return None, "EXTRACT_FIELDS_EMPTY", [], {}

    declared_aliases: list[str] = []
    seen_aliases: set[str] = set()
    alias_to_target: dict[str, str] = {}
    fields_payload: list[dict[str, Any]] = []

    for f in raw_fields:
        if not isinstance(f, dict):
            return None, "EXTRACT_PROTOCOL_INVALID", [], {}
        alias = str(f.get("alias") or "").strip()
        tref = str(f.get("target_ref") or "").strip()
        if not alias or alias in seen_aliases:
            return None, "DUPLICATE_EXTRACT_ALIAS", [], {}
        if not tref or tref not in targets:
            return None, "UNKNOWN_EXTRACT_TARGET", [], {}
        seen_aliases.add(alias)
        declared_aliases.append(alias)
        alias_to_target[alias] = tref

        field_scope, scope_err = resolve_target_scope_payload(
            tref,
            targets=targets,
            row_ctx=row_ctx,
            effective_strategies=effective_strategies,
        )
        if scope_err is not None:
            return None, scope_err, declared_aliases, alias_to_target

        strats = (
            effective_strategies(tref)
            if callable(effective_strategies)
            else list(targets[tref].get("strategies") or [])
        )
        entry: dict[str, Any] = {
            "alias": alias,
            "extract": f.get("extract", "text"),
            "attrName": f.get("attr_name"),
            "strategies": strats,
        }
        if field_scope:
            entry["scope"] = field_scope
        fields_payload.append(entry)

    payload: dict[str, Any] = {
        "op": "data.extract_fields",
        "fields": fields_payload,
        "expectedOrigin": expected_origin,
        "actionCorrelationId": correlation_id,
        **(step_scope_payload or {}),
    }
    return payload, None, declared_aliases, alias_to_target


def validate_extract_receipt(
    *,
    declared_aliases: list[str],
    required_aliases: list[str],
    alias_to_target: dict[str, str],
    response: dict[str, Any],
    expected_correlation_id: str | None = None,
) -> ValidatedExtractReceipt:
    """Strictly validate a host `data.extract_fields` response (open-skydive key-set discipline, G1-06/13/21).

    Protocol violations (extra keys, omitted keys, duplicate missing items, overlap between
    `extracted` and `missing`, invalid value types, or mismatched correlation ID) fail closed
    with `protocol_invalid=True`, publishing ZERO values and NEVER triggering target healing.
    """
    declared_set = set(declared_aliases)
    required_set = set(required_aliases)

    def _protocol_fail(code: str) -> ValidatedExtractReceipt:
        return ValidatedExtractReceipt(
            ok=False,
            error_code=code,
            values_by_alias={},
            missing=[],
            missing_reasons={},
            readings={},
            failed_required_aliases=[],
            single_heal_target_ref=None,
            protocol_invalid=True,
            observation=StepObservation(
                dispatch="not_dispatched",
                observation="contradicted",
                progress="unknown",
                effect="read",
                correlation_id=expected_correlation_id,
                reason_code=code,
            ),
        )

    if not isinstance(response, dict):
        return _protocol_fail("EXTRACT_PROTOCOL_INVALID")

    if not response.get("ok"):
        status = str(response.get("status") or "EXTRACT_FAILED").upper()
        return ValidatedExtractReceipt(
            ok=False,
            error_code=status,
            values_by_alias={},
            missing=list(declared_aliases),
            missing_reasons={a: "unknown" for a in declared_aliases},
            readings={a: FieldReading(kind="gap", reason="unknown") for a in declared_aliases},
            failed_required_aliases=[a for a in declared_aliases if a in required_set],
            single_heal_target_ref=None,
            protocol_invalid=False,
            observation=StepObservation(
                dispatch="not_dispatched",
                observation="inconclusive",
                progress="unchanged",
                effect="read",
                correlation_id=expected_correlation_id,
                reason_code=status,
            ),
        )

    observed = response.get("observed")
    if not isinstance(observed, dict):
        return _protocol_fail("EXTRACT_PROTOCOL_INVALID")

    # Verify actionCorrelationId if echoed by host (old hosts that omit it are allowed when not contradicted).
    echoed_corr = observed.get("actionCorrelationId") or response.get("actionCorrelationId")
    if expected_correlation_id and echoed_corr is not None and str(echoed_corr) != expected_correlation_id:
        return _protocol_fail("STALE_ACTION_RECEIPT")

    extracted = observed.get("extracted")
    raw_missing = observed.get("missing")
    if not isinstance(extracted, dict):
        return _protocol_fail("EXTRACT_PROTOCOL_INVALID")
    if raw_missing is None:
        raw_missing = []
    if not isinstance(raw_missing, list) or any(not isinstance(m, str) for m in raw_missing):
        return _protocol_fail("EXTRACT_PROTOCOL_INVALID")

    # No duplicate entries in `missing`.
    if len(set(raw_missing)) != len(raw_missing):
        return _protocol_fail("EXTRACT_PROTOCOL_INVALID")

    extracted_keys = set(extracted.keys())
    missing_keys = set(raw_missing)

    # Disjointness and exact partition of declared_aliases!
    if extracted_keys & missing_keys:
        return _protocol_fail("EXTRACT_PROTOCOL_INVALID")
    if (extracted_keys | missing_keys) != declared_set:
        return _protocol_fail("EXTRACT_PROTOCOL_INVALID")

    # Validate scalar value types (keep "", "0", 0, "false", False as valid values; reject None/list/dict!).
    values_by_alias: dict[str, Any] = {}
    for alias in declared_aliases:
        if alias in extracted:
            val = extracted[alias]
            if val is None or isinstance(val, (dict, list)):
                return _protocol_fail("EXTRACT_PROTOCOL_INVALID")
            values_by_alias[alias] = val

    raw_reasons = observed.get("missingReasons")
    missing_reasons: dict[str, str] = {}
    if raw_reasons is not None:
        if not isinstance(raw_reasons, dict):
            return _protocol_fail("EXTRACT_PROTOCOL_INVALID")
        for k, v in raw_reasons.items():
            if not isinstance(k, str) or k not in missing_keys:
                return _protocol_fail("EXTRACT_PROTOCOL_INVALID")
            reason_str = str(v or "unknown")
            if reason_str not in _VALID_MISSING_REASONS:
                return _protocol_fail("EXTRACT_PROTOCOL_INVALID")
            missing_reasons[k] = reason_str
    for m in raw_missing:
        missing_reasons.setdefault(m, "unknown")

    readings: dict[str, FieldReading] = {}
    for alias in declared_aliases:
        if alias in values_by_alias:
            readings[alias] = classify_field_reading(values_by_alias[alias], present=True)
        else:
            r_code = missing_reasons.get(alias, "unknown")
            readings[alias] = classify_field_reading(
                None,
                present=False,
                gap_reason=r_code if r_code in _VALID_MISSING_REASONS else "unknown",
            )

    failed_required = [a for a in declared_aliases if a in required_set and a in missing_keys]
    if failed_required:
        # Map to a single target_ref ONLY when exactly one required alias failed with a target-level reason.
        single_target: str | None = None
        if len(failed_required) == 1:
            sole = failed_required[0]
            if missing_reasons.get(sole) in {"missing", "ambiguous", "unknown"}:
                single_target = alias_to_target.get(sole)
        return ValidatedExtractReceipt(
            ok=False,
            error_code="EXTRACT_REQUIRED_MISSING",
            values_by_alias={},
            missing=list(raw_missing),
            missing_reasons=missing_reasons,
            readings=readings,
            failed_required_aliases=failed_required,
            single_heal_target_ref=single_target,
            protocol_invalid=False,
            observation=StepObservation(
                dispatch="not_dispatched",
                observation="contradicted",
                progress="unchanged",
                effect="read",
                correlation_id=expected_correlation_id,
                reason_code="EXTRACT_REQUIRED_MISSING",
                readings=readings,
            ),
        )

    return ValidatedExtractReceipt(
        ok=True,
        error_code=None,
        values_by_alias=values_by_alias,
        missing=list(raw_missing),
        missing_reasons=missing_reasons,
        readings=readings,
        failed_required_aliases=[],
        single_heal_target_ref=None,
        protocol_invalid=False,
        observation=StepObservation(
            dispatch="not_dispatched",
            observation="satisfied",
            progress="advanced" if values_by_alias else "unchanged",
            effect="read",
            correlation_id=expected_correlation_id,
            readings=readings,
        ),
    )


def _safe_header_cell(text: str) -> str:
    if text and text[0] in _FORMULA_PREFIX_CHARS:
        return "'" + text
    return text


def disambiguate_export_headers(
    column_specs: list[dict[str, Any]],
) -> list[tuple[tuple[str, str], str]]:
    """Produce guaranteed-unique, formula-safe Excel headers keyed by `(step_id, alias)` (G1-11/G1-14).

    1. Uses `label` when unique.
    2. Uses `source_label · label` when two columns share `label` and have distinct `source_label`.
    3. Avoids collisions with reserved metadata columns (`序号`, `步骤 ID`, `来源行摘要`, `时间(UTC)`),
       truncation collisions (<= 48 chars), and formula-prefix normalization collisions by reserving
       suffix length and checking uniqueness AFTER `_safe_header_cell`.
    """
    label_counts: dict[str, int] = {}
    for spec in column_specs:
        lbl = str(spec.get("label") or spec.get("alias") or "").strip()
        label_counts[lbl] = label_counts.get(lbl, 0) + 1

    used: set[str] = set(_METADATA_EXPORT_HEADERS)
    result: list[tuple[tuple[str, str], str]] = []

    for spec in column_specs:
        step_id = str(spec.get("step_id") or "")
        alias = str(spec.get("alias") or "")
        raw_label = str(spec.get("label") or alias or "字段").strip() or "字段"
        source_label = str(spec.get("source_label") or "").strip()

        if label_counts.get(raw_label, 0) > 1 and source_label:
            base = f"{source_label} · {raw_label}"
        else:
            base = raw_label

        # Truncate and apply formula guard before uniqueness check.
        cand = _safe_header_cell(base[:_MAX_EXPORT_HEADER_LEN])
        if cand not in used:
            used.add(cand)
            result.append(((step_id, alias), cand))
            continue

        suffix = 2
        while True:
            sfx = f" ({suffix})"
            prefix_cap = max(1, _MAX_EXPORT_HEADER_LEN - len(sfx))
            trial = _safe_header_cell(base[:prefix_cap] + sfx)
            if trial not in used:
                used.add(trial)
                result.append(((step_id, alias), trial))
                break
            suffix += 1

    return result
