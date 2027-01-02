"""Pure static dependency analyzer for Workbench automation flows (Round 2B / G5-02..04, G5-15).

Walks executable steps, loops, conditional branches (`then`/`else`), conditions
(`when`/`filter`/`post_assert`), and `data.extract_fields` producers to compute:
- structured runtime inputs (`source == "input"`),
- per-row field references (`source == "row_field"`),
- lexically reachable produced variables vs dangling `var_compare` consumers,
- dangling `target_ref` / `within_ref` / `column_ref` / `input` references,
- safe compiler-generated unused input pruning (never guessing by `arg_` prefix).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DependencyAnalysis:
    """Single-source-of-truth static dependency report for one automation document."""

    input_refs: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    row_field_refs: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    produced_vars: dict[str, list[str]] = field(default_factory=dict)
    dangling_var_refs: list[dict[str, str]] = field(default_factory=list)
    dangling_input_refs: list[dict[str, str]] = field(default_factory=list)
    dangling_target_refs: list[dict[str, str]] = field(default_factory=list)
    dangling_column_refs: list[dict[str, str]] = field(default_factory=list)
    has_batch_loop: bool = False
    effective_inputs: list[dict[str, Any]] = field(default_factory=list)

    @property
    def blocking_reasons(self) -> list[dict[str, str]]:
        reasons: list[dict[str, str]] = []
        for item in self.dangling_var_refs:
            reasons.append({
                "kind": "dangling_var",
                "step_id": item["step_id"],
                "ref": item["var_ref"],
                "usage": item.get("usage", "condition"),
                "message": f"步骤 {item['step_id']} 引用了未产生或不可达的变量「{item['var_ref']}」",
            })
        for item in self.dangling_input_refs:
            reasons.append({
                "kind": "dangling_input",
                "step_id": item["step_id"],
                "ref": item["ref"],
                "usage": item.get("usage", "binding"),
                "message": f"步骤 {item['step_id']} 引用了未声明的输入参数「{item['ref']}」",
            })
        for item in self.dangling_target_refs:
            reasons.append({
                "kind": "dangling_target",
                "step_id": item["step_id"],
                "ref": item["ref"],
                "usage": item.get("usage", "target_ref"),
                "message": f"步骤 {item['step_id']} 引用了不存在的目标控件「{item['ref']}」",
            })
        for item in self.dangling_column_refs:
            reasons.append({
                "kind": "dangling_column",
                "step_id": item["step_id"],
                "ref": item["ref"],
                "usage": item.get("usage", "column_ref"),
                "message": f"步骤 {item['step_id']} 引用了不存在的列标识「{item['ref']}」",
            })
        return reasons


def _record_binding(
    binding: Any,
    *,
    step_id: str,
    scope: str,
    usage: str,
    target_ref: str | None = None,
    declared_inputs: dict[str, Any],
    columns: dict[str, Any],
    dataset_columns: dict[str, Any],
    input_refs: dict[str, list[dict[str, str]]],
    row_field_refs: dict[str, list[dict[str, str]]],
    dangling_input_refs: list[dict[str, str]],
    dangling_column_refs: list[dict[str, str]],
) -> None:
    if not isinstance(binding, dict):
        return
    src = binding.get("source")
    ref = binding.get("ref")
    if not isinstance(ref, str) or not ref.strip():
        return
    clean_ref = ref.strip()
    entry: dict[str, str] = {"step_id": step_id, "scope": scope, "usage": usage}
    if target_ref:
        entry["target_ref"] = target_ref
    if src == "input":
        input_refs.setdefault(clean_ref, []).append(entry)
        if clean_ref not in declared_inputs:
            dangling_input_refs.append({"step_id": step_id, "ref": clean_ref, "usage": usage})
    elif src == "row_field":
        row_field_refs.setdefault(clean_ref, []).append(entry)
        if clean_ref not in columns and clean_ref not in dataset_columns:
            dangling_column_refs.append({"step_id": step_id, "ref": clean_ref, "usage": usage})


def _walk_condition(
    expr: Any,
    *,
    step_id: str,
    scope: str,
    usage: str,
    available_vars: set[str],
    declared_inputs: dict[str, Any],
    targets: dict[str, Any],
    columns: dict[str, Any],
    dataset_columns: dict[str, Any],
    input_refs: dict[str, list[dict[str, str]]],
    row_field_refs: dict[str, list[dict[str, str]]],
    dangling_var_refs: list[dict[str, str]],
    dangling_input_refs: list[dict[str, str]],
    dangling_target_refs: list[dict[str, str]],
    dangling_column_refs: list[dict[str, str]],
) -> None:
    if not isinstance(expr, dict):
        return
    op = expr.get("op")
    if op in {"all", "any"}:
        for item in expr.get("items") or []:
            _walk_condition(
                item,
                step_id=step_id,
                scope=scope,
                usage=usage,
                available_vars=available_vars,
                declared_inputs=declared_inputs,
                targets=targets,
                columns=columns,
                dataset_columns=dataset_columns,
                input_refs=input_refs,
                row_field_refs=row_field_refs,
                dangling_var_refs=dangling_var_refs,
                dangling_input_refs=dangling_input_refs,
                dangling_target_refs=dangling_target_refs,
                dangling_column_refs=dangling_column_refs,
            )
        return
    if op == "not":
        _walk_condition(
            expr.get("item"),
            step_id=step_id,
            scope=scope,
            usage=usage,
            available_vars=available_vars,
            declared_inputs=declared_inputs,
            targets=targets,
            columns=columns,
            dataset_columns=dataset_columns,
            input_refs=input_refs,
            row_field_refs=row_field_refs,
            dangling_var_refs=dangling_var_refs,
            dangling_input_refs=dangling_input_refs,
            dangling_target_refs=dangling_target_refs,
            dangling_column_refs=dangling_column_refs,
        )
        return
    if op == "element_exists":
        tref = expr.get("target_ref")
        if isinstance(tref, str) and tref and tref not in targets:
            dangling_target_refs.append({"step_id": step_id, "ref": tref, "usage": usage})
        wref = expr.get("within_ref")
        if isinstance(wref, str) and wref and wref != "$current_row" and wref not in targets:
            dangling_target_refs.append({"step_id": step_id, "ref": wref, "usage": f"{usage}.within_ref"})
        return
    if op == "cell_compare":
        cref = expr.get("column_ref")
        if isinstance(cref, str) and cref and cref not in columns:
            dangling_column_refs.append({"step_id": step_id, "ref": cref, "usage": usage})
        _record_binding(
            expr.get("value"),
            step_id=step_id,
            scope=scope,
            usage=usage,
            declared_inputs=declared_inputs,
            columns=columns,
            dataset_columns=dataset_columns,
            input_refs=input_refs,
            row_field_refs=row_field_refs,
            dangling_input_refs=dangling_input_refs,
            dangling_column_refs=dangling_column_refs,
        )
        return
    if op == "var_compare":
        vref = expr.get("var_ref")
        if isinstance(vref, str) and vref.strip() and vref.strip() not in available_vars:
            dangling_var_refs.append({"step_id": step_id, "var_ref": vref.strip(), "usage": usage})
        _record_binding(
            expr.get("value"),
            step_id=step_id,
            scope=scope,
            usage=usage,
            declared_inputs=declared_inputs,
            columns=columns,
            dataset_columns=dataset_columns,
            input_refs=input_refs,
            row_field_refs=row_field_refs,
            dangling_input_refs=dangling_input_refs,
            dangling_column_refs=dangling_column_refs,
        )


def _extract_body_and_catalog(doc_or_view: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    if isinstance(doc_or_view.get("revision"), dict) and isinstance(doc_or_view["revision"].get("definition"), dict):
        body = doc_or_view["revision"]["definition"]
    elif isinstance(doc_or_view.get("definition"), dict):
        body = doc_or_view["definition"]
    else:
        body = {}
    catalog = doc_or_view.get("catalog") if isinstance(doc_or_view.get("catalog"), dict) else {}
    return body, catalog


def analyze_automation_dependencies(doc_or_view: dict[str, Any]) -> DependencyAnalysis:
    """Analyze an automation document or directory view into a single authoritative dependency model."""
    body, catalog = _extract_body_and_catalog(doc_or_view)
    steps = body.get("steps") if isinstance(body.get("steps"), list) else []
    declared_inputs = body.get("inputs") if isinstance(body.get("inputs"), dict) else {}
    input_meta = catalog.get("input_meta") if isinstance(catalog.get("input_meta"), dict) else {}
    targets = catalog.get("targets") if isinstance(catalog.get("targets"), dict) else {}
    columns = catalog.get("columns") if isinstance(catalog.get("columns"), dict) else {}
    dataset_columns = catalog.get("dataset_columns") if isinstance(catalog.get("dataset_columns"), dict) else {}

    input_refs: dict[str, list[dict[str, str]]] = {}
    row_field_refs: dict[str, list[dict[str, str]]] = {}
    produced_vars: dict[str, list[str]] = {}
    dangling_var_refs: list[dict[str, str]] = []
    dangling_input_refs: list[dict[str, str]] = []
    dangling_target_refs: list[dict[str, str]] = []
    dangling_column_refs: list[dict[str, str]] = []
    has_batch_loop = False

    def check_target(tref: Any, step_id: str, usage: str) -> None:
        if isinstance(tref, str) and tref:
            if tref not in targets:
                dangling_target_refs.append({"step_id": step_id, "ref": tref, "usage": usage})
            else:
                wref = targets[tref].get("within_ref") if isinstance(targets[tref], dict) else None
                if isinstance(wref, str) and wref and wref != "$current_row" and wref not in targets:
                    dangling_target_refs.append({"step_id": step_id, "ref": wref, "usage": f"{usage}.within_ref"})

    def walk_steps(step_list: list[Any], scope: str, incoming_vars: set[str]) -> set[str]:
        nonlocal has_batch_loop
        avail = set(incoming_vars)
        for raw in step_list:
            if not isinstance(raw, dict):
                continue
            step_id = str(raw.get("id") or "")
            op = str(raw.get("op") or "")
            check_target(raw.get("target_ref"), step_id, "target_ref")

            if op == "browser.fill":
                _record_binding(
                    raw.get("value_binding"),
                    step_id=step_id,
                    scope=scope,
                    usage="value_binding",
                    target_ref=str(raw.get("target_ref") or "") or None,
                    declared_inputs=declared_inputs,
                    columns=columns,
                    dataset_columns=dataset_columns,
                    input_refs=input_refs,
                    row_field_refs=row_field_refs,
                    dangling_input_refs=dangling_input_refs,
                    dangling_column_refs=dangling_column_refs,
                )
            elif op == "browser.select":
                _record_binding(
                    raw.get("option_binding"),
                    step_id=step_id,
                    scope=scope,
                    usage="option_binding",
                    target_ref=str(raw.get("target_ref") or "") or None,
                    declared_inputs=declared_inputs,
                    columns=columns,
                    dataset_columns=dataset_columns,
                    input_refs=input_refs,
                    row_field_refs=row_field_refs,
                    dangling_input_refs=dangling_input_refs,
                    dangling_column_refs=dangling_column_refs,
                )
            elif op == "data.extract_fields":
                for f_spec in raw.get("fields") or []:
                    if not isinstance(f_spec, dict):
                        continue
                    check_target(f_spec.get("target_ref"), step_id, "extract.target_ref")
                    alias = str(f_spec.get("alias") or "").strip()
                    if alias:
                        produced_vars.setdefault(alias, []).append(step_id)
                        avail.add(alias)
            elif op == "flow.if":
                _walk_condition(
                    raw.get("when"),
                    step_id=step_id,
                    scope=scope,
                    usage="when",
                    available_vars=avail,
                    declared_inputs=declared_inputs,
                    targets=targets,
                    columns=columns,
                    dataset_columns=dataset_columns,
                    input_refs=input_refs,
                    row_field_refs=row_field_refs,
                    dangling_var_refs=dangling_var_refs,
                    dangling_input_refs=dangling_input_refs,
                    dangling_target_refs=dangling_target_refs,
                    dangling_column_refs=dangling_column_refs,
                )
                then_out = walk_steps(raw.get("then") or [], f"if:{step_id}:then", avail)
                else_steps = raw.get("else") or []
                if else_steps:
                    else_out = walk_steps(else_steps, f"if:{step_id}:else", avail)
                    avail = then_out & else_out
            elif op == "table.for_each_row":
                has_batch_loop = True
                check_target(raw.get("table_ref"), step_id, "table_ref")
                check_target(raw.get("row_ref"), step_id, "row_ref")
                pagination = raw.get("pagination") if isinstance(raw.get("pagination"), dict) else {}
                if pagination.get("mode") == "next_button":
                    check_target(pagination.get("next_ref"), step_id, "pagination.next_ref")
                for col_r in raw.get("column_refs") or []:
                    if isinstance(col_r, str) and col_r not in columns:
                        dangling_column_refs.append({"step_id": step_id, "ref": col_r, "usage": "column_refs"})
                for col_r in raw.get("key_column_refs") or []:
                    if isinstance(col_r, str) and col_r not in columns:
                        dangling_column_refs.append({"step_id": step_id, "ref": col_r, "usage": "key_column_refs"})
                if raw.get("filter") is not None:
                    _walk_condition(
                        raw.get("filter"),
                        step_id=step_id,
                        scope=f"loop:{step_id}",
                        usage="filter",
                        available_vars=avail,
                        declared_inputs=declared_inputs,
                        targets=targets,
                        columns=columns,
                        dataset_columns=dataset_columns,
                        input_refs=input_refs,
                        row_field_refs=row_field_refs,
                        dangling_var_refs=dangling_var_refs,
                        dangling_input_refs=dangling_input_refs,
                        dangling_target_refs=dangling_target_refs,
                        dangling_column_refs=dangling_column_refs,
                    )
                body_out = walk_steps(raw.get("body") or [], f"loop:{step_id}", avail)
                if raw.get("post_assert") is not None:
                    _walk_condition(
                        raw.get("post_assert"),
                        step_id=step_id,
                        scope=f"loop:{step_id}",
                        usage="post_assert",
                        available_vars=body_out,
                        declared_inputs=declared_inputs,
                        targets=targets,
                        columns=columns,
                        dataset_columns=dataset_columns,
                        input_refs=input_refs,
                        row_field_refs=row_field_refs,
                        dangling_var_refs=dangling_var_refs,
                        dangling_input_refs=dangling_input_refs,
                        dangling_target_refs=dangling_target_refs,
                        dangling_column_refs=dangling_column_refs,
                    )
            elif op == "dataset.for_each":
                has_batch_loop = True
                kref = raw.get("key_column_ref")
                if isinstance(kref, str) and kref and kref not in dataset_columns:
                    dangling_column_refs.append({"step_id": step_id, "ref": kref, "usage": "key_column_ref"})
                walk_steps(raw.get("body") or [], f"loop:{step_id}", avail)
        return avail

    walk_steps(steps, "top_level", set())
    experience = (body.get("policy") or {}).get("experience")
    if experience and experience.get("match_field"):
        input_refs["match_text"] = [{
            "step_id": steps[0]["id"], "usage": "experience_match", "scope": "top_level",
            "target_ref": "t_" + experience["match_field"],
        }]

    # Build ordered effective runtime inputs list (declaration order first, then any extra referenced/meta keys).
    ordered_keys: list[str] = []
    seen_keys: set[str] = set()
    for key in declared_inputs:
        if isinstance(key, str) and key.strip() and key not in seen_keys:
            seen_keys.add(key)
            ordered_keys.append(key)
    for key in input_refs:
        if key not in seen_keys:
            seen_keys.add(key)
            ordered_keys.append(key)
    for key, meta_entry in input_meta.items():
        if isinstance(key, str) and key.strip() and key not in seen_keys and isinstance(meta_entry, dict):
            # Only preserve unreferenced meta entries if NOT compiler-generated.
            if meta_entry.get("origin") == "compiler_generated" and meta_entry.get("explicit_contract") is not True:
                continue
            seen_keys.add(key)
            ordered_keys.append(key)

    effective_inputs: list[dict[str, Any]] = []
    for key in ordered_keys:
        decl = declared_inputs.get(key) if isinstance(declared_inputs.get(key), dict) else {}
        meta_entry = input_meta.get(key) if isinstance(input_meta.get(key), dict) else {}
        refs = input_refs.get(key, [])
        origin = str(meta_entry.get("origin") or "unknown")
        if origin not in {"compiler_generated", "user_declared", "unknown"}:
            origin = "unknown"
        referenced = len(refs) > 0
        # Resolve fallback label from the first referenced target if input_meta has no label.
        label = str(meta_entry.get("label") or "").strip()
        if not label:
            for r in refs:
                t_ref = r.get("target_ref")
                if t_ref and isinstance(targets.get(t_ref), dict):
                    t_lbl = str(targets[t_ref].get("label") or "").strip()
                    if t_lbl:
                        label = t_lbl
                        break
        if not label:
            label = key
        effective_inputs.append({
            "ref": key,
            "type": str(decl.get("type") or "string"),
            "label": label[:60],
            "required": meta_entry.get("required") is not False,
            "origin": origin,
            "explicit_contract": bool(meta_entry.get("explicit_contract", False)),
            "referenced": referenced,
            "references": refs,
            "status": "active" if referenced else "unused_preserved",
        })

    return DependencyAnalysis(
        input_refs=input_refs,
        row_field_refs=row_field_refs,
        produced_vars=produced_vars,
        dangling_var_refs=dangling_var_refs,
        dangling_input_refs=dangling_input_refs,
        dangling_target_refs=dangling_target_refs,
        dangling_column_refs=dangling_column_refs,
        has_batch_loop=has_batch_loop,
        effective_inputs=effective_inputs,
    )


def _trusted_input_origin(key: str, trusted_doc: dict[str, Any]) -> tuple[str, bool]:
    """Read input origin & explicit_contract solely from the trusted persisted pre-revision document."""
    _, catalog = _extract_body_and_catalog(trusted_doc)
    meta = (catalog.get("input_meta") or {}).get(key)
    if not isinstance(meta, dict):
        return "unknown", False
    origin = str(meta.get("origin") or "unknown")
    if origin not in {"compiler_generated", "user_declared", "unknown"}:
        origin = "unknown"
    return origin, bool(meta.get("explicit_contract", False))


def apply_dependency_cleanup_and_diff(
    candidate_doc: dict[str, Any],
    *,
    before_doc: dict[str, Any],
) -> dict[str, Any]:
    """Prune ONLY proven compiler-generated unreferenced inputs on `candidate_doc` in-place,
    and return a structured dependency impact report comparing `before_doc` -> `candidate_doc`.

    Trusted provenance is ALWAYS read from `before_doc` so revision requests cannot forge
    `origin="compiler_generated"`.
    """
    before_analysis = analyze_automation_dependencies(before_doc)
    after_raw = analyze_automation_dependencies(candidate_doc)

    body = candidate_doc["revision"]["definition"]
    catalog = candidate_doc["catalog"]
    inputs = body.setdefault("inputs", {})
    input_meta = catalog.setdefault("input_meta", {})

    removed_inputs: list[dict[str, Any]] = []
    preserved_unused_inputs: list[dict[str, Any]] = []
    moved_to_row_fields: list[dict[str, Any]] = []

    # Map step_id -> row_field ref in candidate_doc to detect inputs migrated to row_field.
    step_row_fields: dict[str, list[str]] = {}
    for rf_key, entries in after_raw.row_field_refs.items():
        for entry in entries:
            step_row_fields.setdefault(entry["step_id"], []).append(rf_key)

    all_candidate_keys = list(dict.fromkeys([*inputs.keys(), *input_meta.keys()]))
    for key in all_candidate_keys:
        if key in after_raw.input_refs:
            continue
        trusted_origin, explicit_contract = _trusted_input_origin(key, before_doc)
        meta_entry = input_meta.get(key) if isinstance(input_meta.get(key), dict) else {}
        label = str(meta_entry.get("label") or key)[:60]

        # Check whether the steps that previously used `key` now read a `row_field`.
        prev_refs = before_analysis.input_refs.get(key, [])
        migrated_cols: list[str] = []
        for prev_entry in prev_refs:
            migrated_cols.extend(step_row_fields.get(prev_entry["step_id"], []))
        if migrated_cols:
            moved_to_row_fields.append({
                "ref": key,
                "label": label,
                "row_fields": sorted(set(migrated_cols)),
            })

        if trusted_origin == "compiler_generated" and not explicit_contract:
            inputs.pop(key, None)
            input_meta.pop(key, None)
            removed_inputs.append({"ref": key, "label": label, "origin": trusted_origin})
        else:
            preserved_unused_inputs.append({
                "ref": key,
                "label": label,
                "origin": trusted_origin,
                "reason": "explicit_contract" if explicit_contract else "unverified_or_user_origin",
            })

    # Re-analyze after safe pruning so effective_inputs reflects final state.
    final_analysis = analyze_automation_dependencies(candidate_doc)
    warnings: list[str] = []
    for item in preserved_unused_inputs:
        warnings.append(
            f"参数「{item['label']}」({item['ref']}) 当前未被步骤引用，但因来源非编译器自动生成已保留，请确认是否继续保留。",
        )

    return {
        "still_required_inputs": [
            {
                "ref": item["ref"],
                "label": item["label"],
                "required": item["required"],
                "origin": item["origin"],
                "referenced": item["referenced"],
                "references": item["references"],
                "status": item["status"],
            }
            for item in final_analysis.effective_inputs
            if item["referenced"] or item["required"]
        ],
        "effective_inputs": final_analysis.effective_inputs,
        "moved_to_row_fields": moved_to_row_fields,
        "removed_inputs": removed_inputs,
        "preserved_unused_inputs": preserved_unused_inputs,
        "blocking_reasons": final_analysis.blocking_reasons,
        "warnings": warnings,
    }
