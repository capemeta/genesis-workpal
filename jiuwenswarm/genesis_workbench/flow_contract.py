"""Closed WorkPal v2 authoring language. A valid graph is not a grant to run it."""

from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator


SCHEMA = json.loads((Path(__file__).parents[1] / "resources/definition-v2.schema.json").read_bytes())
_BODY = Draft202012Validator(SCHEMA)
_REVISION = Draft202012Validator({**SCHEMA, "$ref": "#/$defs/revision"})


def _locator_schema() -> dict:
    """Inline the v2 locator for tool providers that cannot resolve local schema references."""
    branches = SCHEMA["$defs"]["target"]["properties"]["locator"]["oneOf"]
    result = json.loads(json.dumps(branches))
    for branch in result:
        for field, spec in branch["properties"].items():
            if "$ref" in spec:
                base = SCHEMA["$defs"][spec["$ref"].split("/")[-1]]
                branch["properties"][field] = {**base, "maxLength": min(120, base["maxLength"])}
    return {"oneOf": result}


NEXT_TARGET_SCHEMA = {
    "type": "object",
    "description": "可选。指定下一页控件的语义定位 locator 和可选范围 within。仅定位，不授权点击或提交。",
    "required": ["locator"],
    "properties": {"locator": _locator_schema(), "within": _locator_schema()},
    "additionalProperties": False,
}
_NEXT_TARGET = Draft202012Validator(NEXT_TARGET_SCHEMA)


def valid_next_target(value: object) -> bool:
    return isinstance(value, dict) and _NEXT_TARGET.is_valid(value) and all(
        text.strip() == text and all(ord(char) >= 32 for char in text)
        for locator in value.values() for text in locator.values()
    )


class FlowError(ValueError):
    def __init__(self, reason: str, location: str = "", stage: str = "compile"):
        super().__init__(reason)
        self.stage = stage
        self.reason = reason
        self.location = location


def _unique(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise FlowError("duplicate_key", stage="schema")
    return result


def _check_json(value: object, depth: int = 0) -> None:
    if depth > 32:
        raise FlowError("too_deep", stage="schema")
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str:
                raise FlowError("invalid_key", stage="schema")
            _check_json(key, depth + 1)
            _check_json(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _check_json(child, depth + 1)
    elif type(value) is str:
        value.encode("utf-8")
    elif value is not None and type(value) is not bool and not (type(value) is int and abs(value) < 2**53):
        raise FlowError("unsafe_number", stage="schema")


def parse_json(raw: bytes) -> dict:
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _check_json(value)
    except RecursionError as exc:
        raise FlowError("too_deep", stage="schema") from exc
    if not isinstance(value, dict):
        raise FlowError("object_required", stage="schema")
    return value


def validate(value: dict, *, frozen: bool = False) -> None:
    _check_json(value)
    error = next((_REVISION if frozen else _BODY).iter_errors(value), None)
    if error:
        raise FlowError("invalid_structure", error.json_path, "schema")


def fingerprint(body: dict, lock: list) -> str:
    # Schema limits object keys to ASCII and numbers to safe integers (JCS subset).
    value = {"definition": body, "lock": lock}
    _check_json(value)
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_revision(revision: dict, expected_ref: dict, dependencies: list) -> None:
    validate(revision, frozen=True)
    ref = revision["flow_ref"]
    lock = revision["lock"]
    if fingerprint(revision["definition"], lock) != ref["definition_digest"]:
        raise FlowError("definition_digest_mismatch", "flow_ref", "admission")
    keys = [(entry["kind"], entry["key"]) for entry in lock]
    if keys != sorted(set(keys)) or lock != dependencies:
        raise FlowError("dependency_changed", "lock", "admission")
    if ref != expected_ref:
        raise FlowError("not_active_revision", "flow_ref", "admission")


def check_value(spec: dict, value: object, location: str) -> None:
    kind = spec["type"]
    if kind == "date_range":
        if type(value) is not dict or set(value) != {"start", "end_exclusive"}:
            raise FlowError("invalid_range", location)
        for endpoint in value.values():
            check_value({"type": "date"}, endpoint, location)
        valid = value["start"] < value["end_exclusive"]
    elif kind == "date":
        try:
            valid = type(value) is str and date.fromisoformat(value).isoformat() == value
        except ValueError:
            valid = False
    elif kind == "decimal":
        fraction = rf"\.[0-9]{{{spec['scale']}}}" if spec["scale"] else ""
        valid = (type(value) is str and re.fullmatch(r"-?(0|[1-9][0-9]*)" + fraction, value)
                 and not re.fullmatch(r"-0(\.0+)?", value))
    elif kind == "integer":
        valid = type(value) is int and abs(value) < 2**53
    elif kind == "boolean":
        valid = type(value) is bool
    else:
        valid = kind == "string" and type(value) is str and bool(value.strip())
    if not valid or "enum" in spec and not any(type(v) is type(value) and v == value for v in spec["enum"]):
        raise FlowError("invalid_value", location)


@dataclass(frozen=True)
class Graph:
    steps: tuple[str, ...]
    checks: frozenset[str]
    outputs: tuple[str, ...]


def compile_body(
    body: dict, *, ports: dict[str, tuple[str, ...]], templates: dict[str, dict[str, str]],
    targets: set[str],
) -> Graph:
    """Resolve a directed graph in declaration order. Host linking must still succeed."""
    validate(body)
    try:
        ZoneInfo(body["scope"]["time_zone"])
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise FlowError("invalid_zone", "scope.time_zone") from exc
    for name, spec in body["inputs"].items():
        for value in spec.get("enum", []):
            check_value(spec, value, name)
    local = body.get("targets", {})
    used_targets = set()
    if targets.intersection(local):
        raise FlowError("ambiguous_target")

    def resolve(name: str) -> None:
        chain = set()
        while name in local:
            if name in chain:
                raise FlowError("target_cycle", name)
            chain.add(name)
            used_targets.add(name)
            item = local[name]
            name = item.get("within_ref")
            if name is None:
                return
            if name in local and any(item.get(k) != local[name].get(k) for k in ("page_ref", "frame_ref")):
                raise FlowError("target_boundary", name)
        if name not in targets:
            raise FlowError("unknown_target", name)

    steps = {}
    used = set()
    inputs = set()
    outputs = set()
    checks = {"scope", "keys", *body["require"]["checks"]}
    if body["purpose"] == "verified":
        checks.update(("coverage", "consistency"))
    for step in body["steps"]:
        key, op = step["id"], step["op"]
        if key in steps:
            raise FlowError("duplicate_id", key)
        for field in (step, step.get("pagination", {})):
            if "target_ref" in field:
                resolve(field["target_ref"])
        refs = {}
        for slot, binding in step.get("bindings", {}).items():
            ref = binding.get("ref")
            if binding["source"] == "input":
                spec = body["inputs"].get(ref)
                if not spec:
                    raise FlowError("unknown_input", key)
                if (spec["required"] == ("on_missing" in binding)
                        or not spec["required"] and op != "data.collect"
                        or binding.get("on_missing") == "preserve" and body["scope"]["filters"] == "explicit_only"):
                    raise FlowError("optional_input_ambiguity", key)
                inputs.add(ref)
            elif binding["source"] == "step_output":
                root = ref.split(".")[0]
                if root not in steps:
                    raise FlowError("forward_reference", key)
                if ref not in outputs:
                    raise FlowError("unknown_output", key)
                refs[slot] = steps[root]
                used.add(root)
        if op == "browser.click":
            checks.add("query")
            for action in step["expect"]["filters"]:
                if steps.get(action, {}).get("op") not in {"browser.fill", "browser.select"}:
                    raise FlowError("invalid_filter", key)
                used.add(action)
        elif op == "data.collect":
            if not set(step["keys"]) <= set(step["fields"]):
                raise FlowError("unknown_key", key)
            if "query_step" in step:
                query = steps.get(step["query_step"], {})
                if query.get("op") != "browser.click" or query["expect"]["result_ref"] != step["source_ref"]:
                    raise FlowError("wrong_query_origin", key)
                used.add(query["id"])
        elif op in {"data.aggregate", "data.compare"}:
            if any(source["op"] != "data.collect" for source in refs.values()):
                raise FlowError("expected_dataset", key)
            if op == "data.aggregate":
                checks.add("totals")
                if "dictionary" in refs:
                    checks.add("dictionary")
                if not set(step["dimensions"]) <= set(refs["facts"]["fields"]) or step["metric_ref"] not in ports:
                    raise FlowError("unknown_metric", key)
                outputs.update(f"{key}.{port}" for port in ports[step["metric_ref"]])
            else:
                checks.add("reconciliation")
                left, right = refs["left"], refs["right"]
                if left == right:
                    raise FlowError("duplicate_input", key)
                if left["source_ref"] == right["source_ref"]:
                    raise FlowError("same_source", key)
                if len(left["keys"]) != len(right["keys"]):
                    raise FlowError("key_grain_mismatch", key)
        elif op == "artifact.render":
            checks.add("artifact")
            actual = {k: b["ref"].partition(".")[2] for k, b in step["bindings"].items()}
            if templates.get(step["template_ref"]) != actual:
                raise FlowError("incorrect_metric_port", key)
            if key not in body["require"]["outputs"]:
                raise FlowError("undeclared_artifact", key)
        if not op.startswith("browser."):
            outputs.add(key)
        steps[key] = step
    required = body["require"]["outputs"]
    used.update(ref.split(".")[0] for ref in required)
    if not set(required) <= outputs or used != steps.keys() or inputs != body["inputs"].keys() or used_targets != local.keys():
        raise FlowError("incomplete_graph")
    return Graph(tuple(steps), frozenset(checks), tuple(required))
