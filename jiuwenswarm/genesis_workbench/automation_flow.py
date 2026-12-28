"""Definition v2.1 automation flow contract, 3-valued condition evaluator, revisions & compiler.

Keeps 100% compatibility with existing Definition v2 (`purpose: "verified"`) read-only plans
by isolating `purpose: "automation"` definitions while reusing JCS fingerprinting, ASCII keys,
and `catalog + lock` separation from `flow_contract.py`.
"""

from __future__ import annotations

import copy
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Callable, Literal

from pydantic import Field

from .automation_dependencies import (
    analyze_automation_dependencies,
    apply_dependency_cleanup_and_diff,
)
from .flow_contract import FlowError, _check_json, fingerprint
from .skills_recorder import RecordedControlHint, Teaching, TeachingStep
from .task_planning import digest
from .verification import StrictModel

AUTOMATION_VERIFIER = "automation_v2_1"
AUTOMATION_ABI = "workpal.automation.2.1"

DEFAULT_MAX_PAGES = 500
DEFAULT_MAX_ROWS = 5000
HARD_MAX_PAGES = 2000
HARD_MAX_ROWS = 20000
MAX_STEP_COUNT = 240
MAX_NESTING_DEPTH = 2
MAX_CONDITION_DEPTH = 3
MAX_STRATEGIES_PER_TARGET = 5

_ASCII_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_SAFE_TAG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
_SAFE_CLASS_RE = re.compile(r"^[A-Za-z_-][A-Za-z0-9_-]{0,47}$")
_SAFE_CSS_CHARS_RE = re.compile(r"^[A-Za-z0-9_.\-#\s>+~[\]=\"'|:()-]+$")
_FORBIDDEN_CSS_RE = re.compile(r"[\x00-\x1f;{}<@\\]|/\*|\*/|javascript:|expression\(|url\(", re.IGNORECASE)
_SAFE_ATTR_NAMES = frozenset({"name", "type", "title", "aria-label", "placeholder"})
_DATA_ATTR_RE = re.compile(r"^data-[a-z0-9_-]{1,40}$")
_MUTATING_LABEL_RE = re.compile(
    r"(提交|审核|审批|通过|驳回|删除|作废|确认|保存|发布|签章|归档|submit|approve|reject|delete|remove|confirm|save|publish)",
    re.IGNORECASE,
)

ALLOWED_AUTOMATION_OPS = frozenset({
    "browser.navigate",
    "browser.click",
    "browser.fill",
    "browser.select",
    "browser.check",
    "browser.wait_for",
    "browser.download",
    "data.extract_fields",
    "flow.if",
    "table.for_each_row",
    "dataset.for_each",
    "human.pause",
})

ALLOWED_COMPARATORS = frozenset({
    "eq", "neq", "contains", "not_contains", "starts_with",
    "is_empty", "not_empty", "gt", "gte", "lt", "lte", "in",
})
ALLOWED_ON_UNKNOWN = frozenset({"mark_uncertain_and_skip", "pause_human"})
ALLOWED_ROW_ERROR = frozenset({"skip_and_record", "pause_human", "abort"})
ALLOWED_MUTATION_MODES = frozenset({"in_place", "shrink_on_mutate", "auto_detect"})


class CompileTeachingRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    compile_mode: Literal["direct", "ai"] = "direct"
    name: str | None = Field(default=None, min_length=1, max_length=60)


class AutomationRevisionRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    expected_edit_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    action: Literal[
        "update_target",
        "upgrade_batch",
        "upgrade_dataset_batch",
        "insert_if",
        "insert_human_pause",
        "insert_extract_fields",
        "insert_download",
        "convert_pause_to_click",
        "insert_picked_click",
        "delete_step",
        "update_step",
        "set_ai_callable",
        "restore_revision",
    ]
    payload: dict[str, Any] = Field(default_factory=dict)
    preview_only: bool = False


def is_safe_css_selector(selector: str) -> bool:
    """Validate that a CSS selector conforms to the strict css_safe whitelist."""
    if not isinstance(selector, str):
        return False
    cleaned = selector.strip()
    if not cleaned or len(cleaned) > 200:
        return False
    if _FORBIDDEN_CSS_RE.search(cleaned):
        return False
    return bool(_SAFE_CSS_CHARS_RE.fullmatch(cleaned))


def validate_strategy(strategy: dict[str, Any]) -> None:
    """Validate a single TargetLocator strategy entry against the strict whitelist."""
    if not isinstance(strategy, dict):
        raise FlowError("invalid_strategy", stage="schema")
    by = strategy.get("by")
    if by in {"id", "test_id", "label", "alt"}:
        val = strategy.get("value")
        if not isinstance(val, str) or not val.strip() or len(val) > 120 or any(ord(c) < 32 for c in val):
            raise FlowError("invalid_locator_value", str(by), "schema")
        return
    if by == "role":
        role = strategy.get("role")
        name = strategy.get("name")
        if (not isinstance(role, str) or not _ASCII_KEY_RE.fullmatch(role)
                or not isinstance(name, str) or not name.strip() or len(name) > 120):
            raise FlowError("invalid_role_locator", "role", "schema")
        return
    if by == "text":
        val = strategy.get("value")
        tag = strategy.get("tag")
        match = strategy.get("match", "exact")
        if (not isinstance(val, str) or not val.strip() or len(val) > 120
                or match not in {"exact", "contains"}
                or (tag is not None and (not isinstance(tag, str) or not _SAFE_TAG_RE.fullmatch(tag)))):
            raise FlowError("invalid_text_locator", "text", "schema")
        return
    if by == "class_tokens":
        tag = strategy.get("tag")
        tokens = strategy.get("tokens")
        if (not isinstance(tokens, list) or not tokens or len(tokens) > 4
                or any(not isinstance(t, str) or not _SAFE_CLASS_RE.fullmatch(t) for t in tokens)
                or (tag is not None and (not isinstance(tag, str) or not _SAFE_TAG_RE.fullmatch(tag)))):
            raise FlowError("invalid_class_locator", "class_tokens", "schema")
        return
    if by == "attr":
        attr_name = strategy.get("name")
        val = strategy.get("value")
        if (not isinstance(attr_name, str)
                or (attr_name not in _SAFE_ATTR_NAMES and not _DATA_ATTR_RE.fullmatch(attr_name))
                or not isinstance(val, str) or not val.strip() or len(val) > 120):
            raise FlowError("invalid_attr_locator", "attr", "schema")
        return
    if by == "css_safe":
        if not is_safe_css_selector(strategy.get("selector", "")):
            raise FlowError("unsafe_css_selector", "css_safe", "schema")
        return
    raise FlowError("unsupported_locator_strategy", str(by), "schema")


def validate_condition(
    expr: Any,
    *,
    columns: dict[str, Any],
    targets: dict[str, Any],
    inputs: dict[str, Any],
    depth: int = 0,
) -> None:
    """Statically validate a structured 3-valued ConditionExpr AST (max depth 3)."""
    if depth > MAX_CONDITION_DEPTH or not isinstance(expr, dict):
        raise FlowError("invalid_condition", stage="schema")
    op = expr.get("op")
    if op in {"all", "any"}:
        items = expr.get("items")
        if not isinstance(items, list) or not items or len(items) > 12:
            raise FlowError("invalid_condition_group", op, "schema")
        for item in items:
            validate_condition(item, columns=columns, targets=targets, inputs=inputs, depth=depth + 1)
        return
    if op == "not":
        validate_condition(expr.get("item"), columns=columns, targets=targets, inputs=inputs, depth=depth + 1)
        return
    if op == "element_exists":
        target_ref = expr.get("target_ref")
        if not isinstance(target_ref, str) or target_ref not in targets:
            raise FlowError("unknown_condition_target", str(target_ref), "compile")
        within_ref = expr.get("within_ref")
        if within_ref is not None and within_ref != "$current_row" and within_ref not in targets:
            raise FlowError("unknown_condition_within", str(within_ref), "compile")
        return
    if op in {"cell_compare", "var_compare"}:
        comp = expr.get("comparator")
        if comp not in ALLOWED_COMPARATORS:
            raise FlowError("invalid_comparator", str(comp), "schema")
        if op == "cell_compare":
            col_ref = expr.get("column_ref")
            if not isinstance(col_ref, str) or col_ref not in columns:
                raise FlowError("unknown_column_ref", str(col_ref), "compile")
        else:
            var_ref = expr.get("var_ref")
            if not isinstance(var_ref, str) or not _ASCII_KEY_RE.fullmatch(var_ref):
                raise FlowError("invalid_var_ref", str(var_ref), "schema")
        if comp not in {"is_empty", "not_empty"}:
            val_binding = expr.get("value")
            if not isinstance(val_binding, dict):
                raise FlowError("invalid_condition_value", str(comp), "schema")
            src = val_binding.get("source")
            if src == "input":
                ref = val_binding.get("ref")
                if not isinstance(ref, str) or ref not in inputs:
                    raise FlowError("unknown_input_ref", str(ref), "compile")
            elif src == "constant":
                if "value" not in val_binding:
                    raise FlowError("missing_constant_value", str(comp), "schema")
            else:
                raise FlowError("invalid_value_source", str(src), "schema")
        return
    raise FlowError("unsupported_condition_op", str(op), "schema")


def _parse_decimal(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).replace(",", "").strip()
    if not text:
        return None
    try:
        dec = Decimal(text)
        return dec if dec.is_finite() else None
    except InvalidOperation:
        return None


def _resolve_binding_value(binding: dict[str, Any], inputs: dict[str, Any]) -> tuple[bool, Any]:
    src = binding.get("source")
    if src == "constant":
        return True, binding.get("value")
    if src == "input":
        ref = binding.get("ref")
        if ref in inputs:
            return True, inputs[ref]
        return False, None
    return False, None


def evaluate_condition(
    expr: dict[str, Any],
    *,
    cells: dict[str, str] | None = None,
    cell_missing: set[str] | None = None,
    variables: dict[str, Any] | None = None,
    inputs: dict[str, Any] | None = None,
    probe_element: Callable[[str, str | None, bool, bool], Literal["true", "false", "unknown"]] | None = None,
) -> Literal["true", "false", "unknown"]:
    """Kleene 3-valued condition evaluator.

    Missing columns, invalid numeric strings, or ambiguous DOM probes yield `"unknown"`,
    never silently collapsing into `"true"` or `"false"`.
    """
    op = expr.get("op")
    cells_map = cells or {}
    missing_set = cell_missing or set()
    vars_map = variables or {}
    inputs_map = inputs or {}

    if op == "all":
        has_unknown = False
        for item in expr.get("items") or []:
            res = evaluate_condition(
                item, cells=cells_map, cell_missing=missing_set,
                variables=vars_map, inputs=inputs_map, probe_element=probe_element,
            )
            if res == "false":
                return "false"
            if res == "unknown":
                has_unknown = True
        return "unknown" if has_unknown else "true"

    if op == "any":
        has_unknown = False
        for item in expr.get("items") or []:
            res = evaluate_condition(
                item, cells=cells_map, cell_missing=missing_set,
                variables=vars_map, inputs=inputs_map, probe_element=probe_element,
            )
            if res == "true":
                return "true"
            if res == "unknown":
                has_unknown = True
        return "unknown" if has_unknown else "false"

    if op == "not":
        inner = evaluate_condition(
            expr["item"], cells=cells_map, cell_missing=missing_set,
            variables=vars_map, inputs=inputs_map, probe_element=probe_element,
        )
        if inner == "unknown":
            return "unknown"
        return "false" if inner == "true" else "true"

    if op == "element_exists":
        if probe_element is None:
            return "unknown"
        return probe_element(
            expr["target_ref"],
            expr.get("within_ref"),
            bool(expr.get("visible", True)),
            bool(expr.get("enabled", False)),
        )

    if op in {"cell_compare", "var_compare"}:
        if op == "cell_compare":
            col_ref = expr["column_ref"]
            if col_ref in missing_set or col_ref not in cells_map:
                return "unknown"
            left_raw = cells_map[col_ref]
        else:
            var_ref = expr["var_ref"]
            if var_ref not in vars_map:
                return "unknown"
            left_raw = vars_map[var_ref]

        left_str = str(left_raw) if left_raw is not None else ""
        if expr.get("trim", True):
            left_str = left_str.strip()

        comp = expr["comparator"]
        if comp == "is_empty":
            return "true" if left_str == "" else "false"
        if comp == "not_empty":
            return "true" if left_str != "" else "false"

        ok, right_raw = _resolve_binding_value(expr.get("value") or {}, inputs_map)
        if not ok:
            return "unknown"

        if comp in {"gt", "gte", "lt", "lte"}:
            dl = _parse_decimal(left_str)
            dr = _parse_decimal(right_raw)
            if dl is None or dr is None:
                return "unknown"
            if comp == "gt":
                return "true" if dl > dr else "false"
            if comp == "gte":
                return "true" if dl >= dr else "false"
            if comp == "lt":
                return "true" if dl < dr else "false"
            return "true" if dl <= dr else "false"

        if comp == "in":
            if not isinstance(right_raw, list):
                return "unknown"
            choices = [str(v).strip() if expr.get("trim", True) else str(v) for v in right_raw]
            return "true" if left_str in choices else "false"

        right_str = str(right_raw) if right_raw is not None else ""
        if expr.get("trim", True):
            right_str = right_str.strip()
        if comp == "eq":
            return "true" if left_str == right_str else "false"
        if comp == "neq":
            return "true" if left_str != right_str else "false"
        if comp == "contains":
            return "true" if right_str in left_str else "false"
        if comp == "not_contains":
            return "true" if right_str not in left_str else "false"
        if comp == "starts_with":
            return "true" if left_str.startswith(right_str) else "false"

    return "unknown"


def _build_css_from_path_dirs(hint: RecordedControlHint) -> str | None:
    if not hint.pathDirs:
        return None
    parts: list[str] = []
    for node in hint.pathDirs:
        seg = node.tag
        if node.classes:
            safe_cls = [c for c in node.classes[:2] if _SAFE_CLASS_RE.fullmatch(c)]
            if safe_cls:
                seg += "".join(f".{c}" for c in safe_cls)
        elif node.nth > 1:
            seg += f":nth-of-type({node.nth})"
        parts.append(seg)
    selector = " > ".join(parts)
    return selector if is_safe_css_selector(selector) else None


def build_target_from_hint(
    hint: RecordedControlHint | None,
    *,
    fallback_label: str,
) -> dict[str, Any]:
    """Convert a sanitized RecordedControlHint into a multi-strategy TargetLocator v2.1."""
    strategies: list[dict[str, Any]] = []
    if hint is not None:
        if hint.testId:
            strategies.append({"by": "test_id", "value": hint.testId})
        if hint.idAttr:
            strategies.append({"by": "id", "value": hint.idAttr})
        if hint.role and _ASCII_KEY_RE.fullmatch(hint.role) and hint.accessibleName:
            strategies.append({"by": "role", "role": hint.role, "name": hint.accessibleName, "exact": True})
        if hint.labelText:
            strategies.append({"by": "label", "value": hint.labelText})
        if hint.textExact and len(strategies) < MAX_STRATEGIES_PER_TARGET:
            strategies.append({"by": "text", "tag": hint.tag, "value": hint.textExact, "match": "exact"})
        if hint.dataAttrs and len(strategies) < MAX_STRATEGIES_PER_TARGET:
            for attr_name in ("data-action", "data-field", "placeholder", "name"):
                val = hint.dataAttrs.get(attr_name)
                if val and (attr_name in _SAFE_ATTR_NAMES or _DATA_ATTR_RE.fullmatch(attr_name)):
                    strategies.append({"by": "attr", "name": attr_name, "value": val})
                    break
        if hint.stableClasses and len(strategies) < MAX_STRATEGIES_PER_TARGET:
            safe_cls = [c for c in hint.stableClasses[:4] if _SAFE_CLASS_RE.fullmatch(c)]
            if safe_cls:
                strategies.append({"by": "class_tokens", "tag": hint.tag, "tokens": safe_cls})
        if len(strategies) < MAX_STRATEGIES_PER_TARGET:
            css_sel = _build_css_from_path_dirs(hint)
            if css_sel:
                strategies.append({"by": "css_safe", "selector": css_sel})

    strategies = strategies[:MAX_STRATEGIES_PER_TARGET]
    for strat in strategies:
        validate_strategy(strat)

    label = (
        (hint.accessibleName if hint else None)
        or (hint.labelText if hint else None)
        or (hint.textExact if hint else None)
        or fallback_label
    )
    return {
        "label": label[:80],
        "cardinality": "one",
        "frame_chain": [],
        "strategies": strategies,
        "in_table": bool(hint and hint.tableContext and hint.tableContext.inTable),
        **(
            {"column_header": hint.tableContext.columnHeader}
            if hint and hint.tableContext and hint.tableContext.columnHeader
            else {}
        ),
    }


def derive_risk_tier(steps: list[dict[str, Any]]) -> Literal["readonly", "prefill", "write_batch"]:
    """Authoritatively derive risk_tier on the server; clients cannot downgrade it."""
    has_prefill = False
    has_mutating = False

    def inspect(step_list: list[dict[str, Any]], in_loop: bool = False) -> None:
        nonlocal has_prefill, has_mutating
        for step in step_list:
            op = step.get("op")
            if op in {"table.for_each_row", "dataset.for_each"}:
                inspect(step.get("body") or [], in_loop=True)
            elif op == "flow.if":
                inspect(step.get("then") or [], in_loop=in_loop)
                inspect(step.get("else") or [], in_loop=in_loop)
            elif op == "browser.click":
                if step.get("mutating") is True:
                    has_mutating = True
                elif in_loop:
                    has_prefill = True
            elif op in {"browser.fill", "browser.select", "browser.check"}:
                if in_loop:
                    has_mutating = True
                else:
                    has_prefill = True

    inspect(steps)
    if has_mutating:
        return "write_batch"
    if has_prefill:
        return "prefill"
    return "readonly"


def _step_label_zh(step: TeachingStep, target_label: str) -> str:
    verb = {
        "click": "点击",
        "input": "填写",
        "select": "选择",
        "check": "勾选",
        "uncheck": "取消勾选",
        "clear": "清空",
        "enter": "按回车确认",
        "manual": "页面操作（需复核）",
    }.get(step.kind, "执行操作")
    return f"{verb}「{target_label}」"


def _collect_ops(steps: list[dict[str, Any]], out: set[str]) -> None:
    for step in steps:
        op = step.get("op")
        if isinstance(op, str):
            out.add(op)
        if op in {"table.for_each_row", "dataset.for_each"}:
            _collect_ops(step.get("body") or [], out)
        elif op == "flow.if":
            _collect_ops(step.get("then") or [], out)
            _collect_ops(step.get("else") or [], out)


def _has_extract_required_aliases(steps: list[dict[str, Any]]) -> bool:
    for step in steps:
        if step.get("op") == "data.extract_fields" and (step.get("required_aliases") or []):
            return True
        if step.get("op") in {"table.for_each_row", "dataset.for_each"} and _has_extract_required_aliases(step.get("body") or []):
            return True
        if step.get("op") == "flow.if" and (
            _has_extract_required_aliases(step.get("then") or [])
            or _has_extract_required_aliases(step.get("else") or [])
        ):
            return True
    return False


def _collect_existing_extract_aliases(steps: list[dict[str, Any]], out: set[str]) -> None:
    for step in steps:
        op = step.get("op")
        if op == "data.extract_fields":
            for f in step.get("fields") or []:
                if isinstance(f, dict) and isinstance(f.get("alias"), str) and f["alias"]:
                    out.add(f["alias"])
        elif op in {"table.for_each_row", "dataset.for_each"}:
            _collect_existing_extract_aliases(step.get("body") or [], out)
        elif op == "flow.if":
            _collect_existing_extract_aliases(step.get("then") or [], out)
            _collect_existing_extract_aliases(step.get("else") or [], out)


def _build_lock(body: dict[str, Any], catalog: dict[str, Any]) -> list[dict[str, str]]:
    resources: dict[tuple[str, str], Any] = {
        ("app", body["app_ref"]): catalog.get("entry_page") or {},
        ("verifier", AUTOMATION_VERIFIER): AUTOMATION_ABI,
    }
    ops: set[str] = set()
    _collect_ops(body["steps"], ops)
    for op in ops:
        resources[("op", op)] = AUTOMATION_ABI
    if _has_extract_required_aliases(body["steps"]):
        resources[("feature", "extract_required_aliases")] = AUTOMATION_ABI
    for target_id, target_spec in (catalog.get("targets") or {}).items():
        resources[("target", target_id)] = target_spec
    for col_id, col_spec in (catalog.get("columns") or {}).items():
        resources[("column", col_id)] = col_spec
    for ds_col_id, ds_col_spec in (catalog.get("dataset_columns") or {}).items():
        resources[("dataset_column", ds_col_id)] = ds_col_spec
    return [
        {"kind": kind, "key": key, "digest": digest([kind, key, value])}
        for (kind, key), value in sorted(resources.items())
    ]


def _validate_steps_recursive(
    steps: Any,
    *,
    targets: dict[str, Any],
    columns: dict[str, Any],
    inputs: dict[str, Any],
    seen_ids: set[str],
    depth: int = 0,
    in_loop: bool = False,
) -> int:
    if not isinstance(steps, list) or not steps:
        raise FlowError("invalid_automation_steps", stage="schema")
    total = 0
    for step in steps:
        if not isinstance(step, dict):
            raise FlowError("invalid_step", stage="schema")
        step_id = step.get("id")
        op = step.get("op")
        if not isinstance(step_id, str) or not _ASCII_KEY_RE.fullmatch(step_id):
            raise FlowError("invalid_step_id", str(step_id), "schema")
        if step_id in seen_ids:
            raise FlowError("duplicate_step_id", step_id, "schema")
        seen_ids.add(step_id)
        if op not in ALLOWED_AUTOMATION_OPS:
            raise FlowError("unsupported_automation_op", str(op), "schema")
        total += 1
        if total > MAX_STEP_COUNT:
            raise FlowError("too_many_steps", step_id, "schema")

        target_ref = step.get("target_ref")
        if target_ref is not None and target_ref not in targets:
            raise FlowError("unknown_target_ref", str(target_ref), "compile")

        if op == "flow.if":
            if depth >= MAX_NESTING_DEPTH:
                raise FlowError("max_nesting_exceeded", step_id, "schema")
            validate_condition(step.get("when"), columns=columns, targets=targets, inputs=inputs)
            if step.get("on_unknown", "pause_human") not in ALLOWED_ON_UNKNOWN:
                raise FlowError("invalid_on_unknown", step_id, "schema")
            total += _validate_steps_recursive(
                step.get("then"),
                targets=targets, columns=columns, inputs=inputs,
                seen_ids=seen_ids, depth=depth + 1, in_loop=in_loop,
            )
            if step.get("else"):
                total += _validate_steps_recursive(
                    step.get("else"),
                    targets=targets, columns=columns, inputs=inputs,
                    seen_ids=seen_ids, depth=depth + 1, in_loop=in_loop,
                )
        elif op == "table.for_each_row":
            if in_loop or depth >= MAX_NESTING_DEPTH:
                raise FlowError("nested_loop_forbidden", step_id, "schema")
            for ref_field in ("table_ref", "row_ref"):
                ref_val = step.get(ref_field)
                if not isinstance(ref_val, str) or ref_val not in targets:
                    raise FlowError("unknown_table_target", f"{step_id}.{ref_field}", "compile")
            col_refs = step.get("column_refs")
            if not isinstance(col_refs, list) or any(c not in columns for c in col_refs):
                raise FlowError("unknown_column_refs", step_id, "compile")
            key_cols = step.get("key_column_refs", [])
            if not isinstance(key_cols, list) or any(c not in columns for c in key_cols):
                raise FlowError("unknown_key_column_refs", step_id, "compile")
            if step.get("filter") is not None:
                validate_condition(step["filter"], columns=columns, targets=targets, inputs=inputs)
            if step.get("post_assert") is not None:
                validate_condition(step["post_assert"], columns=columns, targets=targets, inputs=inputs)
            if step.get("list_mutation_mode", "auto_detect") not in ALLOWED_MUTATION_MODES:
                raise FlowError("invalid_mutation_mode", step_id, "schema")
            if step.get("on_row_error", "skip_and_record") not in ALLOWED_ROW_ERROR:
                raise FlowError("invalid_on_row_error", step_id, "schema")
            pagination = step.get("pagination") or {}
            if not isinstance(pagination, dict):
                raise FlowError("invalid_pagination", step_id, "schema")
            if pagination.get("mode") == "next_button":
                next_ref = pagination.get("next_ref")
                if not isinstance(next_ref, str) or next_ref not in targets:
                    raise FlowError("unknown_next_ref", step_id, "compile")
            mp = step.get("max_pages", DEFAULT_MAX_PAGES)
            mr = step.get("max_rows", DEFAULT_MAX_ROWS)
            if not isinstance(mp, int) or not (1 <= mp <= HARD_MAX_PAGES):
                raise FlowError("invalid_max_pages", step_id, "schema")
            if not isinstance(mr, int) or not (1 <= mr <= HARD_MAX_ROWS):
                raise FlowError("invalid_max_rows", step_id, "schema")
            total += _validate_steps_recursive(
                step.get("body"),
                targets=targets, columns=columns, inputs=inputs,
                seen_ids=seen_ids, depth=depth + 1, in_loop=True,
            )
        elif op == "dataset.for_each":
            if in_loop or depth >= MAX_NESTING_DEPTH:
                raise FlowError("nested_loop_forbidden", step_id, "schema")
            mr = step.get("max_rows", DEFAULT_MAX_ROWS)
            if not isinstance(mr, int) or not (1 <= mr <= HARD_MAX_ROWS):
                raise FlowError("invalid_max_rows", step_id, "schema")
            if step.get("on_row_error", "skip_and_record") not in ALLOWED_ROW_ERROR:
                raise FlowError("invalid_on_row_error", step_id, "schema")
            total += _validate_steps_recursive(
                step.get("body"),
                targets=targets, columns=columns, inputs=inputs,
                seen_ids=seen_ids, depth=depth + 1, in_loop=True,
            )
        elif op == "data.extract_fields":
            fields = step.get("fields")
            if not isinstance(fields, list) or not fields or len(fields) > 30:
                raise FlowError("invalid_extract_fields", step_id, "schema")
            step_aliases: set[str] = set()
            for f in fields:
                if not isinstance(f, dict):
                    raise FlowError("invalid_extract_field", step_id, "schema")
                alias = f.get("alias")
                tref = f.get("target_ref")
                if not isinstance(alias, str) or not _ASCII_KEY_RE.fullmatch(alias):
                    raise FlowError("invalid_extract_alias", str(alias), "schema")
                if alias in step_aliases:
                    raise FlowError("duplicate_extract_alias", alias, "schema")
                step_aliases.add(alias)
                if not isinstance(tref, str) or tref not in targets:
                    raise FlowError("unknown_extract_target", str(tref), "compile")
            if "required_aliases" in step:
                req_aliases = step.get("required_aliases")
                if not isinstance(req_aliases, list):
                    raise FlowError("invalid_required_aliases", step_id, "schema")
                seen_req: set[str] = set()
                for ra in req_aliases:
                    if not isinstance(ra, str) or not ra or ra in seen_req:
                        raise FlowError("invalid_required_aliases", str(ra), "schema")
                    if ra not in step_aliases:
                        raise FlowError("unknown_required_alias", ra, "compile")
                    seen_req.add(ra)
        elif op == "browser.download":
            if not isinstance(target_ref, str) or target_ref not in targets:
                raise FlowError("unknown_download_target", step_id, "compile")
    if total > MAX_STEP_COUNT:
        raise FlowError("too_many_steps", stage="schema")
    return total


def validate_automation_document(document: dict[str, Any], namespace: str) -> None:
    """Validate structural, ASCII-key, strategy-whitelist, nesting, risk_tier and lock invariants."""
    _check_json(document)
    revision = document.get("revision")
    catalog = document.get("catalog")
    if not isinstance(revision, dict) or not isinstance(catalog, dict):
        raise FlowError("invalid_automation_document", stage="schema")
    body = revision.get("definition")
    ref = revision.get("flow_ref")
    lock = revision.get("lock")
    if not isinstance(body, dict) or not isinstance(ref, dict) or not isinstance(lock, list):
        raise FlowError("invalid_automation_revision", stage="schema")
    if body.get("schema_version") != 2 or body.get("purpose") != "automation":
        raise FlowError("invalid_automation_purpose", stage="schema")
    targets = catalog.get("targets")
    if not isinstance(targets, dict):
        raise FlowError("invalid_targets_catalog", stage="schema")
    for target_id, target_spec in targets.items():
        if not _ASCII_KEY_RE.fullmatch(target_id) or not isinstance(target_spec, dict):
            raise FlowError("invalid_target_id", str(target_id), "schema")
        cardinality = target_spec.get("cardinality", "one")
        if cardinality not in {"one", "many"}:
            raise FlowError("invalid_target_cardinality", target_id, "schema")
        within_ref = target_spec.get("within_ref")
        if within_ref is not None and within_ref != "$current_row" and within_ref not in targets:
            raise FlowError("unknown_target_within", target_id, "compile")
        strategies = target_spec.get("strategies")
        if not isinstance(strategies, list) or len(strategies) > MAX_STRATEGIES_PER_TARGET:
            raise FlowError("invalid_target_strategies", target_id, "schema")
        for strat in strategies:
            validate_strategy(strat)
    columns = catalog.get("columns") or {}
    if not isinstance(columns, dict):
        raise FlowError("invalid_columns_catalog", stage="schema")
    for col_id, col_spec in columns.items():
        if not _ASCII_KEY_RE.fullmatch(col_id) or not isinstance(col_spec, dict):
            raise FlowError("invalid_column_id", str(col_id), "schema")
    inputs = body.get("inputs") or {}
    for key in inputs:
        if not _ASCII_KEY_RE.fullmatch(key):
            raise FlowError("invalid_input_key", str(key), "schema")

    seen_ids: set[str] = set()
    _validate_steps_recursive(
        body.get("steps"),
        targets=targets, columns=columns, inputs=inputs, seen_ids=seen_ids,
    )

    policy = body.get("policy") or {}
    if policy.get("risk_tier") != derive_risk_tier(body["steps"]):
        raise FlowError("risk_tier_mismatch", "policy.risk_tier", "compile")
    max_pages = policy.get("max_pages", DEFAULT_MAX_PAGES)
    max_rows = policy.get("max_rows", DEFAULT_MAX_ROWS)
    if not isinstance(max_pages, int) or not (1 <= max_pages <= HARD_MAX_PAGES):
        raise FlowError("invalid_max_pages", "policy.max_pages", "schema")
    if not isinstance(max_rows, int) or not (1 <= max_rows <= HARD_MAX_ROWS):
        raise FlowError("invalid_max_rows", "policy.max_rows", "schema")
    expected_lock = _build_lock(body, catalog)
    if lock != expected_lock:
        raise FlowError("lock_mismatch", "lock", "admission")
    expected_digest = fingerprint(body, lock)
    if ref.get("namespace") != namespace or ref.get("definition_digest") != expected_digest:
        raise FlowError("definition_digest_mismatch", "flow_ref", "admission")
    edit_meta = document.get("edit_meta")
    if edit_meta is not None:
        if not isinstance(edit_meta, dict):
            raise FlowError("invalid_edit_meta", "edit_meta", "schema")
        for ref_field in ("parent_draft_id", "restored_from_draft_id"):
            ref_val = edit_meta.get(ref_field)
            if ref_val is not None and (not isinstance(ref_val, str) or not re.fullmatch(r"wbd_[a-f0-9]{64}", ref_val)):
                raise FlowError("invalid_edit_meta", f"edit_meta.{ref_field}", "schema")
        act_val = edit_meta.get("action")
        if act_val is not None and (not isinstance(act_val, str) or not act_val.strip() or len(act_val) > 64):
            raise FlowError("invalid_edit_meta", "edit_meta.action", "schema")


def _seal_automation_revision(
    doc: dict[str, Any],
    *,
    namespace: str,
    task_id: str,
    next_revision: int,
) -> dict[str, Any]:
    """Recompute risk_tier, checks, lock, and definition_digest, then validate."""
    body = doc["revision"]["definition"]
    catalog = doc["catalog"]
    risk_tier = derive_risk_tier(body["steps"])
    policy = dict(body.get("policy") or {})
    policy["risk_tier"] = risk_tier
    body["policy"] = policy
    checks = ["origin_lock", "row_ledger"] if risk_tier == "write_batch" else ["origin_lock"]
    if any(s.get("op") == "table.for_each_row" and s.get("post_assert") for s in body["steps"]):
        if "post_assert" not in checks:
            checks.append("post_assert")
    if _has_extract_required_aliases(body["steps"]):
        if "extract_required_aliases" not in checks:
            checks.append("extract_required_aliases")
    body["require"] = {"outputs": [body["steps"][-1]["id"]], "checks": checks}
    lock = _build_lock(body, catalog)
    doc["revision"]["lock"] = lock
    doc["revision"]["flow_ref"] = {
        "namespace": namespace,
        "task_id": task_id,
        "revision": next_revision,
        "definition_digest": fingerprint(body, lock),
    }
    validate_automation_document(doc, namespace)
    return doc


def _select_contiguous_top_level_steps(
    top_steps: list[dict[str, Any]],
    raw_step_ids: Any,
    *,
    forbidden_ops: frozenset[str],
) -> tuple[int, int, list[dict[str, Any]]]:
    """Validate and slice a strictly contiguous top-level step range for batch upgrades (G5-09/G5-10)."""
    id_to_index = {str(s.get("id") or ""): i for i, s in enumerate(top_steps)}
    if raw_step_ids is None:
        selected_indices = [
            i for i, s in enumerate(top_steps) if s.get("op") not in forbidden_ops
        ]
        if not selected_indices:
            raise FlowError("no_steps_selected", "step_ids", "compile")
        first_idx, last_idx = selected_indices[0], selected_indices[-1]
        if selected_indices != list(range(first_idx, last_idx + 1)):
            raise FlowError("non_contiguous_step_selection", "step_ids", "schema")
        wrapped = [copy.deepcopy(top_steps[i]) for i in selected_indices]
        return first_idx, last_idx, wrapped

    if not isinstance(raw_step_ids, list) or len(raw_step_ids) == 0:
        raise FlowError("empty_step_selection", "step_ids", "schema")
    cleaned_ids: list[str] = []
    seen: set[str] = set()
    for raw_id in raw_step_ids:
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise FlowError("invalid_step_selection", "step_ids", "schema")
        sid = raw_id.strip()
        if sid in seen:
            raise FlowError("duplicate_step_selection", sid, "schema")
        seen.add(sid)
        cleaned_ids.append(sid)

    selected_indices: list[int] = []
    for sid in cleaned_ids:
        if sid not in id_to_index:
            raise FlowError("invalid_step_selection", sid, "compile")
        idx = id_to_index[sid]
        if top_steps[idx].get("op") in forbidden_ops:
            raise FlowError("nested_loop_forbidden", sid, "schema")
        selected_indices.append(idx)

    selected_indices.sort()
    first_idx, last_idx = selected_indices[0], selected_indices[-1]
    expected_range = list(range(first_idx, last_idx + 1))
    if selected_indices != expected_range:
        missing_idx = next(i for i in expected_range if i not in set(selected_indices))
        missing_id = str(top_steps[missing_idx].get("id") or "step_ids")
        raise FlowError("non_contiguous_step_selection", missing_id, "schema")

    wrapped = [copy.deepcopy(top_steps[i]) for i in selected_indices]
    return first_idx, last_idx, wrapped


def _apply_revision_mutation(
    doc: dict[str, Any],
    request: AutomationRevisionRequest,
    namespace: str,
) -> dict[str, Any]:
    """Mutate a deep copy of `doc` according to `request` without sealing yet."""
    validate_automation_document(doc, namespace)
    updated = copy.deepcopy(doc)
    body = updated["revision"]["definition"]
    catalog = updated["catalog"]
    payload = request.payload

    if request.action == "update_target":
        target_id = str(payload.get("target_id") or "").strip()
        if target_id not in catalog["targets"]:
            raise FlowError("unknown_target_id", target_id, "compile")
        spec = dict(catalog["targets"][target_id])
        if "label" in payload:
            lbl = str(payload["label"] or "").strip()
            if not lbl or len(lbl) > 80:
                raise FlowError("invalid_target_label", target_id, "schema")
            spec["label"] = lbl
        if "cardinality" in payload:
            if payload["cardinality"] not in {"one", "many"}:
                raise FlowError("invalid_target_cardinality", target_id, "schema")
            spec["cardinality"] = payload["cardinality"]
        if "within_ref" in payload:
            wref = payload["within_ref"]
            if wref in (None, ""):
                spec.pop("within_ref", None)
            elif wref == "$current_row" or wref in catalog["targets"]:
                spec["within_ref"] = wref
            else:
                raise FlowError("unknown_target_within", str(wref), "compile")
        if "strategies" in payload:
            strategies = payload["strategies"]
            if not isinstance(strategies, list) or len(strategies) > MAX_STRATEGIES_PER_TARGET:
                raise FlowError("invalid_target_strategies", target_id, "schema")
            for strat in strategies:
                validate_strategy(strat)
                param_check = validate_reusable_parameterization({
                    "selector": strat.get("selector") if isinstance(strat, dict) else "",
                    "url": strat.get("url") if isinstance(strat, dict) else "",
                    "position_intent": strat.get("position_intent") if isinstance(strat, dict) else "",
                    "sort_by": strat.get("sort_by") if isinstance(strat, dict) else None,
                })
                if not param_check["ok"]:
                    raise FlowError(str(param_check["code"]), target_id, "schema")
            spec["strategies"] = strategies
        if "similar_evidence" in payload and isinstance(payload["similar_evidence"], dict):
            spec["similar_evidence"] = payload["similar_evidence"]
        catalog["targets"][target_id] = spec
        # Recompute review items for missing locator
        catalog["review_items"] = [
            item for item in (catalog.get("review_items") or [])
            if not (item.get("code") == "MISSING_LOCATOR" and item.get("target_ref") == target_id and spec["strategies"])
        ]

    elif request.action == "upgrade_batch":
        top_steps = body["steps"]
        first_idx, last_idx, wrapped = _select_contiguous_top_level_steps(
            top_steps,
            payload.get("step_ids") if "step_ids" in payload else None,
            forbidden_ops=frozenset({"table.for_each_row", "dataset.for_each"}),
        )

        # Bind wrapped steps' targets to $current_row unless already scoped to a dialog/container
        for s in wrapped:
            tref = s.get("target_ref")
            if tref and tref in catalog["targets"] and not catalog["targets"][tref].get("within_ref"):
                catalog["targets"][tref]["within_ref"] = "$current_row"

        # Register table / row / pagination targets
        table_strategies = payload.get("table_strategies") or [{"by": "css_safe", "selector": "table"}]
        row_strategies = payload.get("row_strategies") or [{"by": "css_safe", "selector": "tbody > tr"}]
        for strat in [*table_strategies, *row_strategies]:
            validate_strategy(strat)
            param_check = validate_reusable_parameterization({
                "selector": strat.get("selector") if isinstance(strat, dict) else "",
                "url": strat.get("url") if isinstance(strat, dict) else "",
            })
            if not param_check["ok"]:
                raise FlowError(str(param_check["code"]), "upgrade_batch", "schema")
        catalog["targets"]["t_batch_table"] = {
            "label": str(payload.get("table_label") or "业务数据列表")[:80],
            "cardinality": "one",
            "frame_chain": [],
            "strategies": table_strategies[:MAX_STRATEGIES_PER_TARGET],
        }
        catalog["targets"]["t_batch_row"] = {
            "label": str(payload.get("row_label") or "列表数据行")[:80],
            "cardinality": "many",
            "within_ref": "t_batch_table",
            "frame_chain": [],
            "strategies": row_strategies[:MAX_STRATEGIES_PER_TARGET],
        }

        columns = dict(catalog.get("columns") or {})
        col_refs: list[str] = []
        key_col_refs: list[str] = []

        key_header = str(payload.get("key_header") or "").strip()
        if key_header:
            columns["col_row_key"] = {"by": "header_match", "header": key_header[:64], "is_key": True}
            col_refs.append("col_row_key")
            key_col_refs.append("col_row_key")

        filter_expr = None
        filter_header = str(payload.get("filter_header") or "").strip()
        filter_comp = str(payload.get("filter_comparator") or "eq").strip()
        filter_val = payload.get("filter_value")
        if filter_header:
            columns["col_filter"] = {"by": "header_match", "header": filter_header[:64]}
            if "col_filter" not in col_refs:
                col_refs.append("col_filter")
            if filter_comp in {"is_empty", "not_empty"}:
                filter_expr = {"op": "cell_compare", "column_ref": "col_filter", "comparator": filter_comp, "trim": True}
            else:
                filter_expr = {
                    "op": "cell_compare",
                    "column_ref": "col_filter",
                    "comparator": filter_comp,
                    "value": {"source": "constant", "value": str(filter_val if filter_val is not None else "")},
                    "trim": True,
                }
        catalog["columns"] = columns

        # Optional confirm dialog auto-handling inside loop
        if payload.get("handle_confirm_dialog"):
            dialog_text = str(payload.get("confirm_button_text") or "确定").strip()[:40] or "确定"
            catalog["targets"]["t_confirm_dialog"] = {
                "label": "确认弹窗",
                "cardinality": "one",
                "frame_chain": [],
                "strategies": [
                    {"by": "role", "role": "dialog", "name": "提示", "exact": False},
                    {"by": "class_tokens", "tag": "div", "tokens": ["el-message-box"]},
                    {"by": "class_tokens", "tag": "div", "tokens": ["ant-modal"]},
                ],
            }
            catalog["targets"]["t_confirm_ok"] = {
                "label": f"弹窗「{dialog_text}」按钮",
                "cardinality": "one",
                "within_ref": "t_confirm_dialog",
                "frame_chain": [],
                "strategies": [
                    {"by": "role", "role": "button", "name": dialog_text, "exact": True},
                    {"by": "text", "tag": "button", "value": dialog_text, "match": "exact"},
                ],
            }
            confirm_seq = len(wrapped) + 1
            if_step_id = f"if_confirm_{confirm_seq}"
            click_confirm_id = f"click_confirm_{confirm_seq}"
            wait_confirm_id = f"wait_confirm_{confirm_seq}"
            wrapped.append({
                "id": if_step_id,
                "op": "flow.if",
                "when": {"op": "element_exists", "target_ref": "t_confirm_dialog", "visible": True},
                "on_unknown": "pause_human",
                "then": [
                    {"id": click_confirm_id, "op": "browser.click", "target_ref": "t_confirm_ok", "mutating": True},
                    {"id": wait_confirm_id, "op": "browser.wait_for", "until": "hidden", "target_ref": "t_confirm_dialog", "timeout_ms": 8000},
                ],
            })
            catalog.setdefault("step_labels", {})[if_step_id] = "如果出现「确认弹窗」"
            catalog["step_labels"][click_confirm_id] = f"点击弹窗「{dialog_text}」"
            catalog["step_labels"][wait_confirm_id] = "等待确认弹窗关闭"

        pagination_mode = str(payload.get("pagination_mode") or "next_button")
        pagination: dict[str, Any] = {"mode": "current_page"}
        if pagination_mode == "next_button":
            next_strategies = payload.get("next_strategies") or [
                {"by": "role", "role": "button", "name": "下一页", "exact": False},
                {"by": "role", "role": "link", "name": "下一页", "exact": False},
                {"by": "class_tokens", "tokens": ["btn-next"]},
                {"by": "text", "value": "下一页", "match": "contains"},
            ]
            for strat in next_strategies:
                validate_strategy(strat)
                param_check = validate_reusable_parameterization({
                    "selector": strat.get("selector") if isinstance(strat, dict) else "",
                    "url": strat.get("url") if isinstance(strat, dict) else "",
                })
                if not param_check["ok"]:
                    raise FlowError(str(param_check["code"]), "t_batch_next", "schema")
            catalog["targets"]["t_batch_next"] = {
                "label": "下一页按钮",
                "cardinality": "one",
                "frame_chain": [],
                "strategies": next_strategies[:MAX_STRATEGIES_PER_TARGET],
            }
            pagination = {
                "mode": "next_button",
                "next_ref": "t_batch_next",
                "wait_after_ms": int(payload.get("wait_after_ms") or 800),
                "min_page_turn_interval_ms": 300,
                "stop_when_disabled": True,
            }

        max_pages = int(payload.get("max_pages") or DEFAULT_MAX_PAGES)
        max_rows = int(payload.get("max_rows") or DEFAULT_MAX_ROWS)
        batch_id = "batch_rows_1"
        existing_ids = {s["id"] for s in top_steps}
        suffix = 1
        while batch_id in existing_ids:
            suffix += 1
            batch_id = f"batch_rows_{suffix}"

        batch_step: dict[str, Any] = {
            "id": batch_id,
            "op": "table.for_each_row",
            "table_ref": "t_batch_table",
            "row_ref": "t_batch_row",
            "column_refs": col_refs,
            "key_column_refs": key_col_refs,
            "list_mutation_mode": str(payload.get("list_mutation_mode") or "auto_detect"),
            "pagination": pagination,
            "max_pages": max_pages,
            "max_rows": max_rows,
            "on_row_error": str(payload.get("on_row_error") or "skip_and_record"),
            "body": wrapped,
        }
        if filter_expr is not None:
            batch_step["filter"] = filter_expr

        body["steps"] = [*top_steps[:first_idx], batch_step, *top_steps[last_idx + 1:]]
        body.setdefault("policy", {})["max_pages"] = max(body.get("policy", {}).get("max_pages", DEFAULT_MAX_PAGES), max_pages)
        body["policy"]["max_rows"] = max(body.get("policy", {}).get("max_rows", DEFAULT_MAX_ROWS), max_rows)
        title_cond = f"（{filter_header} {filter_comp} {filter_val}）" if filter_header else ""
        catalog.setdefault("step_labels", {})[batch_id] = f"跨页表格批处理{title_cond}"

    elif request.action == "upgrade_dataset_batch":
        top_steps = body["steps"]
        first_idx, last_idx, wrapped = _select_contiguous_top_level_steps(
            top_steps,
            payload.get("step_ids") if "step_ids" in payload else None,
            forbidden_ops=frozenset({"table.for_each_row", "dataset.for_each"}),
        )

        dataset_id = str(payload.get("dataset_id") or "").strip()
        if dataset_id and not re.fullmatch(r"^ds_[0-9a-f]{24}$", dataset_id):
            raise FlowError("invalid_dataset_id", dataset_id, "schema")

        # Map step inputs (or explicit field_mapping: {step_id_or_arg_key: column_header}) to ASCII ds_col_* keys
        raw_mapping = payload.get("field_mapping")
        if not isinstance(raw_mapping, dict):
            raw_mapping = {}
        ds_columns = dict(catalog.get("dataset_columns") or {})
        header_to_col: dict[str, str] = {
            str(spec.get("header") or ""): col_id
            for col_id, spec in ds_columns.items()
            if isinstance(spec, dict)
        }

        def ensure_ds_col(header_text: str) -> str:
            hdr = str(header_text or "").strip()[:64]
            if not hdr:
                raise FlowError("empty_dataset_column", "field_mapping", "schema")
            if hdr in header_to_col:
                return header_to_col[hdr]
            idx = len(ds_columns) + 1
            col_key = f"ds_col_{idx}"
            while col_key in ds_columns:
                idx += 1
                col_key = f"ds_col_{idx}"
            ds_columns[col_key] = {"header": hdr}
            header_to_col[hdr] = col_key
            return col_key

        for s in wrapped:
            op_s = s.get("op")
            if op_s not in {"browser.fill", "browser.select"}:
                continue
            b_key = "value_binding" if op_s == "browser.fill" else "option_binding"
            binding = s.get(b_key) or {}
            arg_ref = binding.get("ref") if binding.get("source") == "input" else None
            mapped_header = raw_mapping.get(s["id"]) or (raw_mapping.get(arg_ref) if arg_ref else None)
            if mapped_header:
                col_key = ensure_ds_col(str(mapped_header))
                s[b_key] = {"source": "row_field", "ref": col_key}

        key_header = str(payload.get("key_header") or "").strip()
        key_col_ref = ensure_ds_col(key_header) if key_header else None
        catalog["dataset_columns"] = ds_columns

        max_rows = int(payload.get("max_rows") or DEFAULT_MAX_ROWS)
        loop_id = "dataset_batch_1"
        existing_ids = {s["id"] for s in top_steps}
        suffix = 1
        while loop_id in existing_ids:
            suffix += 1
            loop_id = f"dataset_batch_{suffix}"

        ds_step: dict[str, Any] = {
            "id": loop_id,
            "op": "dataset.for_each",
            "dataset_ref": dataset_id or "runtime_upload",
            "max_rows": max_rows,
            "on_row_error": str(payload.get("on_row_error") or "skip_and_record"),
            "body": wrapped,
        }
        if key_col_ref:
            ds_step["key_column_ref"] = key_col_ref
        body["steps"] = [*top_steps[:first_idx], ds_step, *top_steps[last_idx + 1:]]
        body.setdefault("policy", {})["max_rows"] = max(body.get("policy", {}).get("max_rows", DEFAULT_MAX_ROWS), max_rows)
        ds_label = str(payload.get("dataset_filename") or "Excel/CSV 数据表").strip()[:36]
        catalog.setdefault("step_labels", {})[loop_id] = f"跨源批量录入（{ds_label}）"

    elif request.action == "insert_extract_fields":
        parent_loop_id = payload.get("parent_loop_id")
        raw_fields = payload.get("fields")
        if not isinstance(raw_fields, list) or not raw_fields:
            raise FlowError("invalid_extract_fields", "fields", "schema")
        if len(raw_fields) > 20:
            raise FlowError("too_many_extract_fields", "fields", "schema")
        if "required_aliases" in payload:
            raw_req_aliases = payload.get("required_aliases")
            if not isinstance(raw_req_aliases, list) or any(
                not isinstance(x, str) or not x.strip() for x in raw_req_aliases
            ):
                raise FlowError("invalid_required_aliases", "required_aliases", "schema")
            normalized_req_payload = [x.strip().lower() for x in raw_req_aliases]
            if len(set(normalized_req_payload)) != len(normalized_req_payload):
                raise FlowError("duplicate_required_aliases", "required_aliases", "schema")
        else:
            normalized_req_payload = None

        seen_ids: set[str] = set()
        _validate_steps_recursive(
            body["steps"], targets=catalog["targets"], columns=catalog.get("columns") or {},
            inputs=body.get("inputs") or {}, seen_ids=seen_ids,
        )
        existing_aliases: set[str] = set()
        _collect_existing_extract_aliases(body["steps"], existing_aliases)

        seq = len(seen_ids) + 1
        ext_id = f"extract_fields_{seq}"
        while ext_id in seen_ids:
            seq += 1
            ext_id = f"extract_fields_{seq}"

        built_fields: list[dict[str, Any]] = []
        field_labels: list[str] = []
        step_alias_seen: set[str] = set()
        item_required_flags: dict[str, bool | None] = {}
        step_label_map: dict[str, dict[str, str]] = {}

        for idx, item in enumerate(raw_fields, 1):
            if not isinstance(item, dict):
                raise FlowError("invalid_extract_field", "fields", "schema")
            label = str(item.get("label") or f"字段{idx}").strip()[:48] or f"字段{idx}"
            source_label = str(item.get("source_label") or "").strip()[:32]
            raw_alias = item.get("alias")
            if raw_alias is not None and str(raw_alias).strip():
                alias = str(raw_alias).strip().lower()
                if not _ASCII_KEY_RE.fullmatch(alias):
                    raise FlowError("invalid_extract_alias", alias, "schema")
            else:
                alias = f"field_{seq}_{idx}"
                while alias in step_alias_seen or alias in existing_aliases:
                    seq += 1
                    alias = f"field_{seq}_{idx}"

            if alias in step_alias_seen:
                raise FlowError("duplicate_extract_alias", alias, "schema")
            if alias in existing_aliases:
                raise FlowError("cross_step_duplicate_extract_alias", alias, "compile")
            step_alias_seen.add(alias)

            if "required" in item:
                if not isinstance(item["required"], bool):
                    raise FlowError("invalid_required_aliases", alias, "schema")
                item_required_flags[alias] = item["required"]
            else:
                item_required_flags[alias] = None

            extract_mode = str(item.get("extract") or "text")
            if extract_mode not in {"text", "value", "attr"}:
                extract_mode = "text"
            t_id = str(item.get("target_ref") or "").strip()
            if not t_id or t_id not in catalog["targets"]:
                t_id = f"t_ext_{seq}_{idx}"
                while t_id in catalog["targets"]:
                    seq += 1
                    t_id = f"t_ext_{seq}_{idx}"
                strats = item.get("strategies")
                if not isinstance(strats, list) or not strats:
                    selector = str(item.get("selector") or "").strip()
                    strats = (
                        [{"by": "css_safe", "selector": selector}]
                        if selector
                        else [{"by": "text", "value": label, "match": "contains"}]
                    )
                for st in strats:
                    validate_strategy(st)
                within_val = item.get("within_ref")
                if within_val is None and item.get("within_row"):
                    within_val = "$current_row"
                catalog["targets"][t_id] = {
                    "label": label,
                    "cardinality": "one",
                    "frame_chain": [],
                    "strategies": strats[:MAX_STRATEGIES_PER_TARGET],
                    **({"within_ref": within_val} if within_val else {}),
                }
            entry: dict[str, Any] = {
                "alias": alias,
                "target_ref": t_id,
                "extract": extract_mode,
            }
            if extract_mode == "attr" and item.get("attr_name"):
                entry["attr_name"] = str(item["attr_name"]).strip()[:40]
            built_fields.append(entry)
            field_labels.append(label)
            step_label_map[alias] = {"label": label, **({"source_label": source_label} if source_label else {})}
            # Preserve legacy flat extract_labels without clobbering earlier steps' titles.
            catalog.setdefault("extract_labels", {}).setdefault(alias, label)

        # Reconcile item-level `required` flags and step-level `required_aliases` without contradictions (G1-21).
        resolved_required: list[str] = []
        if normalized_req_payload is not None:
            for ra in normalized_req_payload:
                if ra not in step_alias_seen:
                    raise FlowError("unknown_required_alias", ra, "compile")
                if item_required_flags.get(ra) is False:
                    raise FlowError("conflicting_required_aliases", ra, "schema")
            for alias, flag in item_required_flags.items():
                if flag is True and alias not in normalized_req_payload:
                    raise FlowError("conflicting_required_aliases", alias, "schema")
            resolved_required = list(normalized_req_payload)
        else:
            resolved_required = [f["alias"] for f in built_fields if item_required_flags.get(f["alias"]) is True]

        catalog.setdefault("extract_step_labels", {})[ext_id] = step_label_map
        ext_step: dict[str, Any] = {
            "id": ext_id,
            "op": "data.extract_fields",
            "fields": built_fields,
        }
        if resolved_required:
            ext_step["required_aliases"] = resolved_required
        catalog.setdefault("step_labels", {})[ext_id] = f"抽取页面字段（{'、'.join(field_labels[:3])}）"
        if parent_loop_id:
            loop_step = next(
                (s for s in body["steps"] if s["id"] == parent_loop_id and s.get("op") in {"table.for_each_row", "dataset.for_each"}),
                None,
            )
            if not loop_step:
                raise FlowError("unknown_parent_loop", str(parent_loop_id), "compile")
            loop_step["body"].append(ext_step)
        else:
            body["steps"].append(ext_step)

    elif request.action == "insert_download":
        parent_loop_id = payload.get("parent_loop_id")
        dl_label = str(payload.get("label") or "下载附件").strip()[:60] or "下载附件"
        seen_ids: set[str] = set()
        _validate_steps_recursive(
            body["steps"], targets=catalog["targets"], columns=catalog.get("columns") or {},
            inputs=body.get("inputs") or {}, seen_ids=seen_ids,
        )
        seq = len(seen_ids) + 1
        dl_id = f"download_{seq}"
        while dl_id in seen_ids:
            seq += 1
            dl_id = f"download_{seq}"
        t_id = str(payload.get("target_ref") or "").strip()
        if not t_id or t_id not in catalog["targets"]:
            t_id = f"t_dl_{seq}"
            strats = payload.get("strategies") or [
                {"by": "role", "role": "button", "name": dl_label, "exact": False},
                {"by": "text", "value": dl_label, "match": "contains"},
            ]
            for st in strats:
                validate_strategy(st)
            catalog["targets"][t_id] = {
                "label": dl_label,
                "cardinality": "one",
                "frame_chain": [],
                "strategies": strats[:MAX_STRATEGIES_PER_TARGET],
                **({"within_ref": "$current_row"} if payload.get("within_row") else {}),
            }
        dl_step = {
            "id": dl_id, "op": "browser.download", "target_ref": t_id,
            "controlled_export": True, "required_full": False,
        }
        catalog.setdefault("step_labels", {})[dl_id] = f"触发下载「{dl_label}」"
        if parent_loop_id:
            loop_step = next(
                (s for s in body["steps"] if s["id"] == parent_loop_id and s.get("op") in {"table.for_each_row", "dataset.for_each"}),
                None,
            )
            if not loop_step:
                raise FlowError("unknown_parent_loop", str(parent_loop_id), "compile")
            loop_step["body"].append(dl_step)
        else:
            body["steps"].append(dl_step)

    elif request.action == "insert_if":
        parent_loop_id = payload.get("parent_loop_id")
        cond_kind = str(payload.get("condition_kind") or "element_exists")
        target_label = str(payload.get("target_label") or "确认弹窗").strip()[:60] or "确认弹窗"
        action_label = str(payload.get("action_label") or "确定").strip()[:60] or "确定"

        seen_ids: set[str] = set()
        _validate_steps_recursive(
            body["steps"], targets=catalog["targets"], columns=catalog.get("columns") or {},
            inputs=body.get("inputs") or {}, seen_ids=seen_ids,
        )
        seq = len(seen_ids) + 1
        if_id = f"if_branch_{seq}"
        while if_id in seen_ids:
            seq += 1
            if_id = f"if_branch_{seq}"

        if cond_kind == "cell_compare":
            col_header = str(payload.get("column_header") or "状态").strip()[:64]
            comp = str(payload.get("comparator") or "eq").strip()
            val = str(payload.get("value") or "")
            col_key = f"col_if_{seq}"
            catalog.setdefault("columns", {})[col_key] = {"by": "header_match", "header": col_header}
            when_expr: dict[str, Any] = {
                "op": "cell_compare",
                "column_ref": col_key,
                "comparator": comp,
                "trim": True,
                **({} if comp in {"is_empty", "not_empty"} else {"value": {"source": "constant", "value": val}}),
            }
            if_label = f"如果「{col_header}」{comp} {val}"
        else:
            t_cond_id = f"t_if_cond_{seq}"
            cond_strategies = payload.get("cond_strategies") or [
                {"by": "text", "value": target_label, "match": "contains"},
            ]
            for strat in cond_strategies:
                validate_strategy(strat)
            catalog["targets"][t_cond_id] = {
                "label": target_label,
                "cardinality": "one",
                "frame_chain": [],
                "strategies": cond_strategies[:MAX_STRATEGIES_PER_TARGET],
            }
            when_expr = {"op": "element_exists", "target_ref": t_cond_id, "visible": True}
            if_label = f"如果出现「{target_label}」"

        t_act_id = f"t_if_act_{seq}"
        act_strategies = payload.get("action_strategies") or [
            {"by": "role", "role": "button", "name": action_label, "exact": True},
            {"by": "text", "tag": "button", "value": action_label, "match": "exact"},
        ]
        for strat in act_strategies:
            validate_strategy(strat)
        catalog["targets"][t_act_id] = {
            "label": action_label,
            "cardinality": "one",
            "frame_chain": [],
            "strategies": act_strategies[:MAX_STRATEGIES_PER_TARGET],
        }
        then_step_id = f"then_click_{seq}"
        if_step = {
            "id": if_id,
            "op": "flow.if",
            "when": when_expr,
            "on_unknown": "mark_uncertain_and_skip" if parent_loop_id else "pause_human",
            "then": [
                {
                    "id": then_step_id,
                    "op": "browser.click",
                    "target_ref": t_act_id,
                    "mutating": bool(payload.get("mutating", _MUTATING_LABEL_RE.search(action_label))),
                },
            ],
        }
        catalog.setdefault("step_labels", {})[if_id] = if_label
        catalog["step_labels"][then_step_id] = f"点击「{action_label}」"

        if parent_loop_id:
            loop_step = next(
                (s for s in body["steps"] if s["id"] == parent_loop_id and s.get("op") in {"table.for_each_row", "dataset.for_each"}),
                None,
            )
            if not loop_step:
                raise FlowError("unknown_parent_loop", str(parent_loop_id), "compile")
            if cond_kind == "cell_compare":
                col_key_added = when_expr["column_ref"]
                if col_key_added not in loop_step.setdefault("column_refs", []):
                    loop_step["column_refs"].append(col_key_added)
            loop_step["body"].append(if_step)
        else:
            body["steps"].append(if_step)

    elif request.action == "insert_human_pause":
        parent_loop_id = payload.get("parent_loop_id")
        instruction = str(payload.get("instruction") or "请手动完成验证码或签章确认，完成后点击「继续执行」").strip()[:200]
        reason_code = str(payload.get("reason_code") or "manual_verification").strip()[:40] or "manual_verification"
        seen_ids: set[str] = set()
        _validate_steps_recursive(
            body["steps"], targets=catalog["targets"], columns=catalog.get("columns") or {},
            inputs=body.get("inputs") or {}, seen_ids=seen_ids,
        )
        seq = len(seen_ids) + 1
        pause_id = f"human_pause_{seq}"
        while pause_id in seen_ids:
            seq += 1
            pause_id = f"human_pause_{seq}"
        pause_step = {
            "id": pause_id,
            "op": "human.pause",
            "reason_code": reason_code,
            "instruction": instruction,
        }
        catalog.setdefault("step_labels", {})[pause_id] = f"人工接管：{instruction[:24]}"
        if parent_loop_id:
            loop_step = next(
                (s for s in body["steps"] if s["id"] == parent_loop_id and s.get("op") in {"table.for_each_row", "dataset.for_each"}),
                None,
            )
            if not loop_step:
                raise FlowError("unknown_parent_loop", str(parent_loop_id), "compile")
            loop_step["body"].insert(0, pause_step)
        else:
            body["steps"].insert(0, pause_step)

    elif request.action == "update_step":
        target_step_id = str(payload.get("step_id") or "").strip()

        def mutate(step_list: list[dict[str, Any]]) -> bool:
            for s in step_list:
                if s["id"] == target_step_id:
                    if "mutating" in payload and s.get("op") == "browser.click":
                        s["mutating"] = bool(payload["mutating"])
                    if "label" in payload:
                        lbl = str(payload["label"] or "").strip()
                        if lbl and len(lbl) <= 80:
                            catalog.setdefault("step_labels", {})[target_step_id] = lbl
                    if "max_pages" in payload and s.get("op") == "table.for_each_row":
                        s["max_pages"] = int(payload["max_pages"])
                    if "max_rows" in payload and s.get("op") in {"table.for_each_row", "dataset.for_each"}:
                        s["max_rows"] = int(payload["max_rows"])
                    return True
                if s.get("op") in {"table.for_each_row", "dataset.for_each"} and mutate(s.get("body") or []):
                    return True
                if s.get("op") == "flow.if":
                    if mutate(s.get("then") or []) or mutate(s.get("else") or []):
                        return True
            return False

        if not mutate(body["steps"]):
            raise FlowError("unknown_step_id", target_step_id, "compile")

    elif request.action == "convert_pause_to_click":
        target_step_id = str(payload.get("step_id") or "").strip()
        convert_all = bool(payload.get("convert_all"))
        converted_ids: set[str] = set()

        def convert_list(step_list: list[dict[str, Any]]) -> None:
            for idx, s in enumerate(step_list):
                op_s = s.get("op")
                if op_s == "human.pause":
                    tref = s.get("target_ref")
                    matches_req = convert_all or (target_step_id and s.get("id") == target_step_id)
                    if matches_req and isinstance(tref, str) and tref in catalog["targets"]:
                        t_label = str(catalog["targets"][tref].get("label") or tref)
                        is_mut = bool(payload.get("mutating")) if "mutating" in payload else bool(_MUTATING_LABEL_RE.search(t_label))
                        step_list[idx] = {
                            "id": s["id"],
                            "op": "browser.click",
                            "target_ref": tref,
                            "mutating": is_mut,
                        }
                        catalog.setdefault("step_labels", {})[s["id"]] = f"点击「{t_label}」"
                        converted_ids.add(s["id"])
                elif op_s in {"table.for_each_row", "dataset.for_each"}:
                    convert_list(s.get("body") or [])
                elif op_s == "flow.if":
                    convert_list(s.get("then") or [])
                    convert_list(s.get("else") or [])

        convert_list(body["steps"])
        if not converted_ids:
            raise FlowError("no_convertible_pause_steps", target_step_id or "convert_all", "compile")
        catalog["review_items"] = [
            item for item in (catalog.get("review_items") or [])
            if not (item.get("code") == "MANUAL_STEP" and item.get("step_id") in converted_ids)
        ]

    elif request.action == "insert_picked_click":
        raw_strategies = payload.get("strategies")
        if not isinstance(raw_strategies, list) or not raw_strategies or len(raw_strategies) > MAX_STRATEGIES_PER_TARGET:
            raise FlowError("invalid_target_strategies", "strategies", "schema")
        for strat in raw_strategies:
            validate_strategy(strat)
        label = str(payload.get("label") or "页面控件").strip()[:80] or "页面控件"
        before_step_id = str(payload.get("before_step_id") or "").strip()
        after_step_id = str(payload.get("after_step_id") or "").strip()

        seen_ids: set[str] = set()
        _validate_steps_recursive(
            body["steps"], targets=catalog["targets"], columns=catalog.get("columns") or {},
            inputs=body.get("inputs") or {}, seen_ids=seen_ids,
        )
        seq = len(seen_ids) + 1
        new_step_id = f"step_pick_{seq}"
        while new_step_id in seen_ids:
            seq += 1
            new_step_id = f"step_pick_{seq}"
        t_seq = len(catalog["targets"]) + 1
        new_target_id = f"t_pick_{t_seq}"
        while new_target_id in catalog["targets"]:
            t_seq += 1
            new_target_id = f"t_pick_{t_seq}"

        catalog["targets"][new_target_id] = {
            "label": label,
            "cardinality": "one",
            "frame_chain": [],
            "strategies": list(raw_strategies),
            "in_table": False,
        }
        is_mut = bool(payload.get("mutating")) if "mutating" in payload else bool(_MUTATING_LABEL_RE.search(label))
        new_step = {
            "id": new_step_id,
            "op": "browser.click",
            "target_ref": new_target_id,
            "mutating": is_mut,
        }
        catalog.setdefault("step_labels", {})[new_step_id] = f"点击「{label}」"

        def insert_into(step_list: list[dict[str, Any]]) -> bool:
            for idx, s in enumerate(step_list):
                if before_step_id and s.get("id") == before_step_id:
                    step_list.insert(idx, new_step)
                    return True
                if after_step_id and s.get("id") == after_step_id:
                    step_list.insert(idx + 1, new_step)
                    return True
                op_s = s.get("op")
                if op_s in {"table.for_each_row", "dataset.for_each"} and insert_into(s.get("body") or []):
                    return True
                if op_s == "flow.if":
                    if insert_into(s.get("then") or []) or insert_into(s.get("else") or []):
                        return True
            return False

        if before_step_id or after_step_id:
            if not insert_into(body["steps"]):
                raise FlowError("unknown_step_id", before_step_id or after_step_id, "compile")
        else:
            body["steps"].append(new_step)

    elif request.action == "delete_step":
        target_step_id = str(payload.get("step_id") or "").strip()
        if not target_step_id:
            raise FlowError("unknown_step_id", "step_id", "schema")

        def remove_from(step_list: list[dict[str, Any]]) -> tuple[bool, bool]:
            for idx, s in enumerate(step_list):
                if s.get("id") == target_step_id:
                    if len(step_list) <= 1:
                        return True, False
                    step_list.pop(idx)
                    return True, True
                op_s = s.get("op")
                if op_s in {"table.for_each_row", "dataset.for_each"}:
                    found, deleted = remove_from(s.get("body") or [])
                    if found:
                        return found, deleted
                elif op_s == "flow.if":
                    found, deleted = remove_from(s.get("then") or [])
                    if found:
                        return found, deleted
                    found, deleted = remove_from(s.get("else") or [])
                    if found:
                        return found, deleted
            return False, False

        found_step, deleted_step = remove_from(body["steps"])
        if not found_step:
            raise FlowError("unknown_step_id", target_step_id, "compile")
        if not deleted_step:
            raise FlowError("cannot_delete_last_step", target_step_id, "compile")
        (catalog.get("step_labels") or {}).pop(target_step_id, None)
        (catalog.get("extract_step_labels") or {}).pop(target_step_id, None)
        catalog["review_items"] = [
            item for item in (catalog.get("review_items") or [])
            if item.get("step_id") != target_step_id
        ]

    elif request.action == "set_ai_callable":
        policy = dict(body.get("policy") or {})
        policy["ai_callable"] = bool(payload.get("ai_callable", True))
        if "ai_description" in payload:
            desc = str(payload.get("ai_description") or "").strip()[:240]
            policy["ai_description"] = desc
        body["policy"] = policy

    return updated


def preview_automation_revision(
    doc: dict[str, Any],
    request: AutomationRevisionRequest,
    namespace: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run an in-memory revision mutation + dependency impact analysis without mutating storage."""
    updated = _apply_revision_mutation(doc, request, namespace)
    impact = apply_dependency_cleanup_and_diff(updated, before_doc=doc)
    return updated, impact


def apply_automation_revision(
    doc: dict[str, Any],
    request: AutomationRevisionRequest,
    namespace: str,
) -> dict[str, Any]:
    """Apply a structured M2/M3 authoring mutation, prune proven compiler-unused inputs, and seal revision r+1."""
    updated = _apply_revision_mutation(doc, request, namespace)
    impact = apply_dependency_cleanup_and_diff(updated, before_doc=doc)
    if impact["blocking_reasons"]:
        first = impact["blocking_reasons"][0]
        raise FlowError(
            "dangling_reference",
            f"{first['step_id']}.{first['ref']}",
            "compile",
        )
    ref = updated["revision"]["flow_ref"]
    return _seal_automation_revision(
        updated,
        namespace=namespace,
        task_id=ref["task_id"],
        next_revision=int(ref["revision"]) + 1,
    )


def _is_custom_dropdown_trigger(hint: RecordedControlHint | None) -> bool:
    if hint is None:
        return False
    if hint.role == "combobox":
        return True
    classes = set(hint.stableClasses or [])
    if classes & {"el-select", "ant-select", "el-cascader", "ant-cascader"}:
        return True
    for node in (hint.pathDirs or []):
        node_classes = set(node.classes or [])
        if node_classes & {"el-select", "ant-select", "el-cascader", "ant-cascader"}:
            return True
    if hint.tag == "input":
        ph = str((hint.dataAttrs or {}).get("placeholder") or "")
        if ph.startswith(("请选择", "选择", "Select", "Choose")):
            return True
    return False


def _is_custom_dropdown_option(hint: RecordedControlHint | None) -> bool:
    if hint is None or not (hint.textExact or "").strip():
        return False
    if hint.role == "option":
        return True
    classes = set(hint.stableClasses or [])
    if classes & {"el-select-dropdown__item", "ant-select-item-option", "el-cascader-node", "ant-cascader-menu-item"}:
        return True
    for node in (hint.pathDirs or []):
        if set(node.classes or []) & {"el-select-dropdown__item", "ant-select-item-option", "el-cascader-node"}:
            return True
    return False


def compile_teaching_note(
    *,
    name: str,
    teaching: Teaching,
    source_draft_id: str,
    namespace: str,
    app_id: str,
    compile_mode: Literal["direct", "ai"] = "direct",
) -> tuple[str, dict[str, Any]]:
    """Compile a TeachingNote into a validated Definition v2.1 automation document."""
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 60:
        raise FlowError("invalid_name", "name", "schema")
    if not teaching.steps:
        raise FlowError("empty_teaching_steps", "steps", "compile")

    controls = teaching.controls or {}
    targets: dict[str, dict[str, Any]] = {}
    control_to_target: dict[str, str] = {}
    inputs: dict[str, dict[str, Any]] = {}
    input_meta: dict[str, dict[str, Any]] = {}
    step_labels: dict[str, str] = {}
    review_items: list[dict[str, str]] = []
    steps: list[dict[str, Any]] = []

    arg_seq = 0
    step_seq = 0
    raw_steps = list(teaching.steps)
    i = 0
    while i < len(raw_steps):
        tstep = raw_steps[i]
        step_seq += 1
        step_id = f"step_{step_seq}"
        control_key = tstep.control_ref or f"c_{tstep.frame}_{tstep.control}"
        hint = controls.get(tstep.control_ref) if tstep.control_ref else None

        # Merge [click(custom dropdown trigger) + click/manual(dropdown option)] into a single
        # parameterizable browser.select step so both single-step playback and Excel batch entry work!
        next_step = raw_steps[i + 1] if (i + 1) < len(raw_steps) else None
        next_hint = (
            controls.get(next_step.control_ref)
            if next_step is not None and next_step.control_ref
            else None
        )
        if (
            tstep.kind == "click"
            and next_step is not None
            and next_step.kind in {"click", "manual"}
            and _is_custom_dropdown_trigger(hint)
            and _is_custom_dropdown_option(next_hint)
        ):
            if control_key in control_to_target:
                target_id = control_to_target[control_key]
                target_spec = targets[target_id]
            else:
                target_id = f"t_{len(targets) + 1}"
                fallback_label = f"页面 {tstep.frame} · 控件 {tstep.control}"
                target_spec = build_target_from_hint(hint, fallback_label=fallback_label)
                targets[target_id] = target_spec
                control_to_target[control_key] = target_id
                if not target_spec["strategies"]:
                    review_items.append({
                        "step_id": step_id,
                        "target_ref": target_id,
                        "code": "MISSING_LOCATOR",
                        "message": f"步骤 {step_seq}（{target_spec['label']}）缺少稳定定位器，请在页面重新拾取并高亮验证。",
                    })
            option_text = str(next_hint.textExact or "").strip()[:80]
            trigger_label = target_spec["label"]
            step_labels[step_id] = f"选择「{trigger_label}」→ {option_text}"
            steps.append({
                "id": step_id,
                "op": "browser.select",
                "target_ref": target_id,
                "option_binding": {"source": "constant", "value": option_text},
                "mode": "custom",
            })
            i += 2
            continue

        if control_key in control_to_target:
            target_id = control_to_target[control_key]
            target_spec = targets[target_id]
        else:
            target_id = f"t_{len(targets) + 1}"
            fallback_label = f"页面 {tstep.frame} · 控件 {tstep.control}"
            target_spec = build_target_from_hint(hint, fallback_label=fallback_label)
            targets[target_id] = target_spec
            control_to_target[control_key] = target_id
            if not target_spec["strategies"]:
                review_items.append({
                    "step_id": step_id,
                    "target_ref": target_id,
                    "code": "MISSING_LOCATOR",
                    "message": f"步骤 {step_seq}（{target_spec['label']}）缺少稳定定位器，请在页面重新拾取并高亮验证。",
                })

        target_label = target_spec["label"]
        step_labels[step_id] = _step_label_zh(tstep, target_label)

        if tstep.kind == "click":
            is_mutating = bool(_MUTATING_LABEL_RE.search(target_label))
            steps.append({
                "id": step_id,
                "op": "browser.click",
                "target_ref": target_id,
                "mutating": is_mutating,
            })
            if is_mutating:
                review_items.append({
                    "step_id": step_id,
                    "target_ref": target_id,
                    "code": "MUTATING_STEP",
                    "message": f"步骤 {step_seq}「{target_label}」已自动识别为写入操作，正式执行前需预演/试跑确认。",
                })
        elif tstep.kind == "input":
            arg_seq += 1
            arg_key = f"arg_{arg_seq}"
            inputs[arg_key] = {"type": "string"}
            input_meta[arg_key] = {"label": target_label, "required": True, "origin": "compiler_generated"}
            steps.append({
                "id": step_id,
                "op": "browser.fill",
                "target_ref": target_id,
                "value_binding": {"source": "input", "ref": arg_key},
                "clear_first": True,
            })
        elif tstep.kind == "select":
            arg_seq += 1
            arg_key = f"arg_{arg_seq}"
            inputs[arg_key] = {"type": "string"}
            input_meta[arg_key] = {"label": target_label, "required": True, "origin": "compiler_generated"}
            steps.append({
                "id": step_id,
                "op": "browser.select",
                "target_ref": target_id,
                "option_binding": {"source": "input", "ref": arg_key},
                "mode": "native",
            })
        elif tstep.kind in {"check", "uncheck"}:
            steps.append({
                "id": step_id,
                "op": "browser.check",
                "target_ref": target_id,
                "checked": tstep.kind == "check",
            })
        elif tstep.kind == "clear":
            steps.append({
                "id": step_id,
                "op": "browser.fill",
                "target_ref": target_id,
                "value_binding": {"source": "constant", "value": ""},
                "clear_first": True,
            })
        elif tstep.kind == "enter":
            steps.append({
                "id": step_id,
                "op": "browser.click",
                "target_ref": target_id,
                "mutating": False,
            })
        else:
            steps.append({
                "id": step_id,
                "op": "human.pause",
                "target_ref": target_id,
                "reason_code": "manual_step_review",
            })
            review_items.append({
                "step_id": step_id,
                "target_ref": target_id,
                "code": "MANUAL_STEP",
                "message": f"步骤 {step_seq} 为录制时未识别语义的人工操作，请确认目标或改为人工接管步骤。",
            })
        i += 1

    if teaching.gaps:
        review_items.append({
            "step_id": steps[0]["id"],
            "target_ref": "",
            "code": "RECORDING_GAPS",
            "message": f"原始示教包含 {len(teaching.gaps)} 处录制中断/敏感提示，请核对步骤完整性。",
        })

    risk_tier = derive_risk_tier(steps)
    body: dict[str, Any] = {
        "schema_version": 2,
        "app_ref": "local_app",
        "purpose": "automation",
        "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
        "inputs": inputs,
        "policy": {
            "risk_tier": risk_tier,
            "require_dry_run_preview": True,
            "sample_trial_count": 3,
            "max_pages": DEFAULT_MAX_PAGES,
            "max_rows": DEFAULT_MAX_ROWS,
            "max_step_attempts": 1,
            "max_heals_per_run": 3,
            "enable_execution_mask": True,
        },
        "steps": steps,
        "require": {
            "outputs": [steps[-1]["id"]],
            "checks": ["origin_lock", "row_ledger"] if risk_tier == "write_batch" else ["origin_lock"],
        },
    }
    catalog: dict[str, Any] = {
        "app_id": app_id,
        "entry_page": {"path_prefix": teaching.page_path or "/"},
        "input_meta": input_meta,
        "step_labels": step_labels,
        "columns": {},
        "targets": targets,
        "review_items": review_items,
        "source_teaching_id": source_draft_id,
        "compile_mode": compile_mode,
    }
    lock = _build_lock(body, catalog)
    task_id = "task_" + digest([namespace, "automation_teaching", source_draft_id, clean_name])[:48]
    flow_ref = {
        "namespace": namespace,
        "task_id": task_id,
        "revision": 1,
        "definition_digest": fingerprint(body, lock),
    }
    document = {
        "revision": {"flow_ref": flow_ref, "definition": body, "lock": lock},
        "catalog": catalog,
        "name": clean_name,
        "teaching": teaching.model_dump(exclude_none=True),
    }
    validate_automation_document(document, namespace)
    return task_id, document


def describe_automation_draft(
    key: str,
    doc: dict[str, Any],
    head: dict[str, Any],
    namespace: str,
) -> dict[str, Any]:
    """Produce a TaskDraft-compatible directory view for a `purpose: "automation"` draft."""
    validate_automation_document(doc, namespace)
    revision = doc["revision"]
    body = revision["definition"]
    catalog = doc["catalog"]
    analysis = analyze_automation_dependencies(doc)
    parameters = [
        {
            "target": item["ref"],
            "type": item["type"],
            "mode": "ask",
            "label": item["label"],
            "required": item["required"],
            "origin": item["origin"],
            "status": item["status"],
        }
        for item in analysis.effective_inputs
    ]
    return {
        "draft_id": key,
        "runnable": False,
        "status": "draft",
        "purpose": "automation",
        "prompt": doc["name"],
        "flow_ref": revision["flow_ref"],
        "definition": body,
        "catalog": {
            "entry_page": catalog.get("entry_page"),
            "targets": catalog.get("targets") or {},
            "columns": catalog.get("columns") or {},
            "dataset_columns": catalog.get("dataset_columns") or {},
            "extract_labels": catalog.get("extract_labels") or {},
            "extract_step_labels": catalog.get("extract_step_labels") or {},
            "step_labels": catalog.get("step_labels") or {},
            "input_meta": catalog.get("input_meta") or {},
            "effective_inputs": analysis.effective_inputs,
            "review_items": catalog.get("review_items") or [],
            "source_teaching_id": catalog.get("source_teaching_id"),
            "compile_mode": catalog.get("compile_mode", "direct"),
        },
        "summary": {
            "destination": "local",
            "name": doc["name"],
            "risk_tier": (body.get("policy") or {}).get("risk_tier", "readonly"),
            "ai_callable": bool((body.get("policy") or {}).get("ai_callable", True)),
            "ai_description": str((body.get("policy") or {}).get("ai_description") or ""),
            "parameters": parameters,
            "goals": [],
            "context": [],
            "exclusions": [],
            "sources": [],
            "teaching": doc.get("teaching"),
        },
        "edit_version": digest(head),
        "editable": key == head["current"],
        "pending": None,
        "pending_summary": None,
        "activation": {"status": "testing", "passed": 0},
    }


# ---------------------------------------------------------------------------
# F-1: Reusable Parameterization Guard (blocks literals, ephemeral IDs, query URLs, static positions)
# ---------------------------------------------------------------------------

_TEMPLATE_PARAM_RE = re.compile(r"^\{\{[A-Za-z_][A-Za-z0-9_.-]{0,63}\}\}$")
_LITERAL_BIZ_ID_RE = re.compile(r"^(?:[A-Z]{2,6}[-_]?\d{4,}[-_\d]*|\d{6,})$")
_EPHEMERAL_NODE_ID_RE = re.compile(
    r"(?::r[0-9a-z]+:|#el-id-\d+-\d+|#[a-z_-]*[0-9a-f]{8,}[-0-9a-f]*\b)",
    re.I,
)
_STATIC_CSS_POS_RE = re.compile(r":nth-(?:child|of-type)\(\s*\d+\s*\)", re.I)
_STATIC_TEXT_POS_RE = re.compile(r"^(?:最新(?:一条|一笔)?|第\s*\d+\s*(?:条|行|笔)|latest|first\s+row)$", re.I)
_PERSONAL_FIELD_RE = re.compile(r"(?:name|owner|assignee|approver|applicant|customer|姓名|经办人|负责人|审批人|申请人)", re.I)


def validate_reusable_parameterization(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate that a persisted recipe/revision uses parameterized rules instead of live literals (F06)."""
    if not isinstance(payload, dict):
        return {"ok": False, "code": "INVALID_PARAMETERIZATION_PAYLOAD"}

    selector = str(payload.get("selector") or "").strip()
    if selector:
        if _EPHEMERAL_NODE_ID_RE.search(selector):
            return {"ok": False, "code": "EPHEMERAL_NODE_ID_FORBIDDEN"}
        if _STATIC_CSS_POS_RE.search(selector):
            return {"ok": False, "code": "STATIC_POSITION_FORBIDDEN"}

    url = str(payload.get("url") or "").strip()
    if url and "?" in url:
        return {"ok": False, "code": "PARAMETERIZED_URL_REQUIRED"}

    pos_intent = str(payload.get("position_intent") or "").strip()
    if pos_intent and _STATIC_TEXT_POS_RE.search(pos_intent):
        sort_by = payload.get("sort_by")
        if not isinstance(sort_by, dict) or not str(sort_by.get("field") or "").strip():
            return {"ok": False, "code": "STATIC_POSITION_FORBIDDEN"}

    raw_val = payload.get("value")
    field_name = str(payload.get("field") or "").strip()
    if isinstance(raw_val, str) and raw_val.strip():
        val = raw_val.strip()
        if not _TEMPLATE_PARAM_RE.fullmatch(val):
            if _LITERAL_BIZ_ID_RE.fullmatch(val):
                return {"ok": False, "code": "LITERAL_BUSINESS_ID_FORBIDDEN"}
            if field_name and _PERSONAL_FIELD_RE.search(field_name):
                return {"ok": False, "code": "UNDECLARED_LITERAL_FORBIDDEN"}

    return {"ok": True, "code": None}
