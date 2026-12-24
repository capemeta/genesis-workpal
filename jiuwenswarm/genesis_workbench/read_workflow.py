"""Lower verified local resources to v2 and link the exact executable subset back to the reader."""

from jiuwenswarm.genesis_automation.compiler import compile_read_checks
from .flow_contract import FlowError, compile_body, fingerprint, verify_revision
from .read_plan import Operation, Parameter, Reader, ReadPlan
from .task_planning import digest


VERIFIER = "readonly_v2"
READER_ABI = "workpal.read.2"


def _result(key: str) -> dict:
    return {"source": "step_output", "ref": key}


def _resources(plan: ReadPlan) -> tuple[dict, dict]:
    """Resource names are local aliases, never field paths, URLs or script expressions."""
    inputs, sources, outputs = {}, {}, {}
    steps = []
    checks = {"scope", "coverage", "keys", "consistency"}
    for index, reader in enumerate(plan.sources, 1):
        key = f"source_{index}"
        slots, bindings = {}, {}
        for number, param in enumerate(plan.parameters, 1):
            role = param.target.split(".")[0]
            if role != f"s{index}" and not (index == 1 and role.startswith("g")):
                continue
            alias = f"arg_{number}"
            slots[alias] = {"target": param.target, "type": param.type}
            if param.mode == "ask":
                inputs[alias] = param.input_spec()
                bindings[alias] = {"source": "input", "ref": alias}
            elif param.period:
                bindings[alias] = {"source": "relative_date", "period": param.period}
            else:
                bindings[alias] = {"source": "constant", "value": param.value}
        fields = {"record_key": reader.key_path}
        for op in plan.goals:
            if op.metric:
                columns = [value for field, value in op.metric.model_dump().items() if field.endswith("_column")]
            else:
                side = "left" if index == 1 else "right"
                columns = [getattr(c, k) for c in op.comparisons for k in (side, side + "_unit")]
            for column in columns:
                if column and column not in fields.values():
                    fields[f"field_{len(fields)}"] = column
        sources[key] = {"reader": reader.model_dump(exclude_none=True), "slots": slots, "fields": fields}
        steps.append({"id": key, "op": "data.collect", "source_ref": key, "scope": "all_matching",
                      "pagination": {"mode": "adapter"}, "keys": ["record_key"], "fields": list(fields),
                      **({"timeout_ms": plan.timeout_ms} if plan.timeout_ms else {}),
                      **({"bindings": bindings} if bindings else {})})
    if len(plan.sources) == 2 and (plan.sources[0].dependency == plan.sources[1].dependency
                                  or plan.sources[0].grain != plan.sources[1].grain):
        raise FlowError("incompatible_sources")
    field_names = {value: name for name, value in sources["source_1"]["fields"].items()}
    renders = []
    results = []
    for i, goal in enumerate(plan.goals, 1):
        key = f"result_{i}"
        outputs[key] = goal.model_dump(exclude_none=True)
        if goal.metric:
            checks.add("totals")
            dimensions = [field_names[v] for v in (goal.metric.group_column, goal.metric.date_column) if v]
            steps.append({"id": key, "op": "data.aggregate", "metric_ref": key, "dimensions": dimensions,
                          "bindings": {"facts": _result("source_1")}})
            results.append(key)
        elif goal.comparisons:
            checks.add("reconciliation")
            steps.append({"id": key, "op": "data.compare", "comparison_ref": key,
                          "bindings": {"left": _result("source_1"), "right": _result("source_2")}})
            results.append(key)
        elif goal.kind == "detail":
            results.append("source_1")
        elif goal.kind == "chart":
            if not any(g.kind in {"docx", "xlsx", "pptx"} for g in plan.goals):
                raise FlowError("chart_requires_artifact")
        else:
            checks.add("artifact")
            renders.append({"id": key, "op": "artifact.render", "format": goal.kind, "template_ref": key})
    for render in renders:
        render["bindings"] = {key: _result(key) for key in results}
    body = {"schema_version": 2, "app_ref": "local_app", "purpose": "verified", "inputs": inputs,
            "scope": {"filters": "explicit_only", "time_zone": plan.time_zone}, "steps": steps + renders,
            "require": {"outputs": results + [r["id"] for r in renders], "checks": sorted(checks)}}
    catalog = {"readers": sources, "results": outputs, "context": plan.context, "exclusions": plan.exclusions,
               "detail_schema": plan.detail_schema}
    return body, catalog


def _lock(body: dict, catalog: dict) -> list[dict]:
    resources = {("app", body["app_ref"]): catalog, ("verifier", VERIFIER): READER_ABI}
    for step in body["steps"]:
        resources["op", step["op"]] = READER_ABI
        for kind in ("metric", "comparison", "template", "source"):
            ref = step.get(kind + "_ref")
            if ref:
                resources[kind, ref] = catalog["readers" if kind == "source" else "results"][ref]
    return [{"kind": kind, "key": key, "digest": digest([kind, key, value])}
            for (kind, key), value in sorted(resources.items())]


def freeze(plan: ReadPlan, namespace: str, task: str, number: int) -> dict:
    body, catalog = _resources(plan)
    lock = _lock(body, catalog)
    ref = {"namespace": namespace, "task_id": task, "revision": number, "definition_digest": fingerprint(body, lock)}
    return {"revision": {"flow_ref": ref, "definition": body, "lock": lock}, "catalog": catalog,
            "name": plan.name, "teaching": plan.teaching.model_dump(exclude_none=True) if plan.teaching else None}


def link(document: dict, namespace: str) -> ReadPlan:
    revision, catalog = document["revision"], document["catalog"]
    body, ref = revision["definition"], revision["flow_ref"]
    # Resolve templates from the host's result descriptors, never from supplied bindings.
    results = [Operation.model_validate(catalog["results"][f"result_{i+1}"]) for i in range(len(catalog["results"]))]
    ports = {f"result_{i}": () for i, g in enumerate(results, 1) if g.metric}
    operands = {f"result_{i}": "" for i, g in enumerate(results, 1) if g.metric or g.comparisons}
    if any(g.kind == "detail" for g in results):
        operands["source_1"] = ""
    templates = {f"result_{i}": operands for i, g in enumerate(results, 1) if g.kind in {"docx", "xlsx", "pptx"}}
    graph = compile_body(body, ports=ports, templates=templates, targets=set())
    readers, params = [], {}
    for step in body["steps"]:
        if step["op"] != "data.collect":
            continue
        source = catalog["readers"][step["source_ref"]]
        readers.append(Reader.model_validate(source["reader"]))
        for alias, slot in source["slots"].items():
            binding = step["bindings"][alias]
            kind = binding["source"]
            if kind not in {"input", "constant", "relative_date"}:
                raise FlowError("unsupported_binding", alias)
            spec = body["inputs"][binding["ref"]] if kind == "input" else {}
            params[alias] = Parameter(
                target=slot["target"], type=slot["type"], mode={"input": "ask", "constant": "fixed"}.get(kind, kind),
                value=binding.get("value"), period=binding.get("period"), choices=spec.get("enum"),
            )
    plan = ReadPlan(name=document["name"], time_zone=body["scope"]["time_zone"], teaching=document["teaching"],
                    timeout_ms=body["steps"][0].get("timeout_ms"), sources=readers, goals=results,
                    parameters=[params[f"arg_{i+1}"] for i in range(len(params))],
                    checks=compile_read_checks([g.kind for g in results], len(readers)), context=catalog["context"],
                    exclusions=catalog["exclusions"], detail_schema=catalog["detail_schema"])
    expected = freeze(plan, namespace, ref["task_id"], ref["revision"])
    verify_revision(revision, expected["revision"]["flow_ref"], expected["revision"]["lock"])
    # Never execute a partial translation, including unimplemented ops or stronger checks.
    if digest(document) != digest(expected) or graph.checks != set(body["require"]["checks"]):
        raise FlowError("unsupported_workflow")
    return plan


def goal_coverage(plan: ReadPlan) -> list[dict]:
    """Map each goal to its actual producer, including chart and detail obligations."""
    renders = [f"result_{i}" for i, op in enumerate(plan.goals, 1) if op.kind in {"docx", "xlsx", "pptx"}]
    coverage = []
    for i, op in enumerate(plan.goals, 1):
        producers = [f"result_{i}"]
        if op.kind == "chart":
            producers = renders
        elif op.kind == "detail":
            producers = ["source_1"]
        coverage.append({"goal_id": f"g{i}", "kind": op.kind, "step_ids": producers,
                         "evidence": f"g{i}.{op.kind}"})
    return coverage
