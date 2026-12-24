"""Strict JSON Schema validation, canonical hashing, and semantic checks for P6 assistants."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_RESOURCES_DIR = Path(__file__).resolve().parents[2] / "resources" / "workbench_assistants"

ASSEMBLY_SCHEMA_FILE = "assistant-assembly.schema.json"
VOCABULARY_FILE = "capability-vocabulary.json"
BINDING_SETTINGS_SCHEMA_FILE = "personal-binding-settings.schema.json"
TEST_CASES_SCHEMA_FILE = "assistant-test-cases.schema.json"


def resource_path(filename: str) -> Path:
    """Return absolute path to a bundled workbench assistant contract resource."""
    return _RESOURCES_DIR / filename


@lru_cache(maxsize=8)
def load_json_resource(filename: str) -> dict[str, Any]:
    """Load and cache a bundled JSON schema or vocabulary resource."""
    path = resource_path(filename)
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=16)
def _validator(filename: str, def_name: str | None = None) -> Draft202012Validator:
    raw = load_json_resource(filename)
    if def_name is None:
        schema = raw
    else:
        schema = {
            "$schema": raw["$schema"],
            "$ref": f"#/$defs/{def_name}",
            "$defs": raw["$defs"],
        }
    return Draft202012Validator(schema, format_checker=FormatChecker())


def canonical_json_bytes(value: Any) -> bytes:
    """Serialize a JSON-compatible object deterministically using UTF-8 sorted keys."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256_canonical(value: Any) -> str:
    """Compute lowercase SHA-256 hex digest over deterministic JSON serialization."""
    return sha256(canonical_json_bytes(value)).hexdigest()


def _raise_schema_error(code: str, validator: Draft202012Validator, payload: Any) -> None:
    errors = sorted(validator.iter_errors(payload), key=lambda err: (list(err.absolute_path), err.message))
    if not errors:
        return
    first = errors[0]
    field_path = ".".join(str(part) for part in first.absolute_path) or "$"
    raise WorkbenchError(
        422,
        code,
        f"结构校验失败（{field_path}）：{first.message}",
        detail={
            "detail_key": "workbenchAssistants.errors.schemaInvalid",
            "field_path": field_path,
            "reason": first.message,
        },
    )


def _check_date_range(value: dict[str, Any], field_path: str) -> None:
    try:
        start = date.fromisoformat(str(value["start"]))
        end_exclusive = date.fromisoformat(str(value["end_exclusive"]))
    except (KeyError, ValueError) as exc:
        raise WorkbenchError(
            422,
            "ASSISTANT_SCHEMA_INVALID",
            f"日期范围格式无效（{field_path}）",
            detail={"detail_key": "workbenchAssistants.errors.invalidDateRange", "field_path": field_path},
        ) from exc
    if start >= end_exclusive:
        raise WorkbenchError(
            422,
            "ASSISTANT_SCHEMA_INVALID",
            f"日期范围起点必须早于终点（{field_path}）",
            detail={"detail_key": "workbenchAssistants.errors.invalidDateRange", "field_path": field_path},
        )


def validate_assembly_body(
    body: dict[str, Any],
    *,
    local_target_bindings: list[dict[str, Any]] | None = None,
    page_bound_flow_keys: set[str] | None = None,
    require_target_resolution: bool = False,
) -> None:
    """Validate an assistant assembly body structurally and semantically."""
    _raise_schema_error("ASSISTANT_SCHEMA_INVALID", _validator(ASSEMBLY_SCHEMA_FILE), body)

    # 1. Unique capability keys, task keys, and slot names.
    cap_by_key: dict[str, dict[str, Any]] = {}
    for cap in body.get("capabilities", []):
        key = cap["key"]
        if key in cap_by_key:
            raise WorkbenchError(
                422,
                "ASSISTANT_SEMANTIC_INVALID",
                f"能力键重复：{key}",
                detail={"detail_key": "workbenchAssistants.errors.duplicateCapabilityKey", "key": key},
            )
        cap_by_key[key] = cap

    slot_by_key: dict[str, dict[str, Any]] = {}
    for slot in body.get("slots", []):
        key = slot["slot"]
        if key in slot_by_key:
            raise WorkbenchError(
                422,
                "ASSISTANT_SEMANTIC_INVALID",
                f"资料插槽键重复：{key}",
                detail={"detail_key": "workbenchAssistants.errors.duplicateSlotKey", "slot": key},
            )
        slot_by_key[key] = slot

    task_keys: set[str] = set()
    for task in body.get("tasks", []):
        task_key = task["task_key"]
        if task_key in task_keys:
            raise WorkbenchError(
                422,
                "ASSISTANT_SEMANTIC_INVALID",
                f"任务入口键重复：{task_key}",
                detail={"detail_key": "workbenchAssistants.errors.duplicateTaskKey", "task_key": task_key},
            )
        task_keys.add(task_key)

        entry = task["entry"]
        # 2. Task entry references must resolve to matching capability kinds.
        if "flow" in entry:
            cap_key = entry["flow"]
            cap = cap_by_key.get(cap_key)
            if cap is None or cap.get("kind") != "embedded_flow":
                raise WorkbenchError(
                    422,
                    "ASSISTANT_SEMANTIC_INVALID",
                    f"任务「{task_key}」引用的流程能力不存在或类型不匹配：{cap_key}",
                    detail={"detail_key": "workbenchAssistants.errors.invalidFlowRef", "task_key": task_key, "key": cap_key},
                )
            for input_name, val in (entry.get("fixed_inputs") or {}).items():
                if isinstance(val, dict):
                    _check_date_range(val, f"tasks.{task_key}.entry.fixed_inputs.{input_name}")
        elif "skill" in entry:
            cap_key = entry["skill"]
            cap = cap_by_key.get(cap_key)
            if cap is None or cap.get("kind") not in {"embedded_skill", "org_skill"}:
                raise WorkbenchError(
                    422,
                    "ASSISTANT_SEMANTIC_INVALID",
                    f"任务「{task_key}」引用的技能能力不存在或类型不匹配：{cap_key}",
                    detail={"detail_key": "workbenchAssistants.errors.invalidSkillRef", "task_key": task_key, "key": cap_key},
                )

        # Validate any date_range defaults in input_schema.
        input_schema = task.get("input_schema") or {}
        for field_name, spec in (input_schema.get("properties") or {}).items():
            if spec.get("type") == "date_range" and isinstance(spec.get("default"), dict):
                _check_date_range(spec["default"], f"tasks.{task_key}.input_schema.{field_name}.default")

    # 3. MCP tool capability must reference a declared MCP slot.
    for key, cap in cap_by_key.items():
        if cap.get("kind") == "mcp_tool":
            slot_key = cap["slot"]
            slot_decl = slot_by_key.get(slot_key)
            if slot_decl is None or slot_decl.get("kind") != "mcp":
                raise WorkbenchError(
                    422,
                    "ASSISTANT_SEMANTIC_INVALID",
                    f"MCP 能力「{key}」引用的连接器插槽未声明或类型不符：{slot_key}",
                    detail={"detail_key": "workbenchAssistants.errors.invalidMcpSlot", "key": key, "slot": slot_key},
                )

    # 4. General assistants must not include page-bound embedded flows.
    if body.get("scope") == "general" and page_bound_flow_keys:
        for key, cap in cap_by_key.items():
            if cap.get("kind") == "embedded_flow" and key in page_bound_flow_keys:
                raise WorkbenchError(
                    422,
                    "ASSISTANT_SEMANTIC_INVALID",
                    f"通用助理不能包含绑定特定页面的流程：{key}",
                    detail={"detail_key": "workbenchAssistants.errors.generalCannotUsePageFlow", "key": key},
                )

    # 5. Page-bound target app_keys must be unique and, when required, uniquely resolved locally.
    if body.get("scope") == "page_bound":
        target_app_keys: set[str] = set()
        for target in body.get("targets", []):
            app_key = target["app_key"]
            if app_key in target_app_keys:
                raise WorkbenchError(
                    422,
                    "ASSISTANT_SEMANTIC_INVALID",
                    f"目标应用键重复：{app_key}",
                    detail={"detail_key": "workbenchAssistants.errors.duplicateTargetApp", "app_key": app_key},
                )
            target_app_keys.add(app_key)
        if require_target_resolution:
            bindings = local_target_bindings or []
            binding_counts: dict[str, int] = {}
            for item in bindings:
                ak = str(item.get("app_key") or "")
                binding_counts[ak] = binding_counts.get(ak, 0) + 1
            for app_key in target_app_keys:
                if binding_counts.get(app_key, 0) != 1:
                    raise WorkbenchError(
                        422,
                        "ASSISTANT_TARGET_UNRESOLVED",
                        f"目标应用「{app_key}」未在本机唯一绑定到应用实例",
                        detail={"detail_key": "workbenchAssistants.errors.unresolvedTargetApp", "app_key": app_key},
                    )


def validate_frozen_revision(revision: dict[str, Any]) -> None:
    """Validate a frozen revision record against #/$defs/frozenRevision."""
    _raise_schema_error("ASSISTANT_REVISION_INVALID", _validator(ASSEMBLY_SCHEMA_FILE, "frozenRevision"), revision)


def validate_workspace_record(record: dict[str, Any]) -> None:
    """Validate a local workspace assistant record against #/$defs/workspaceRecord."""
    _raise_schema_error("ASSISTANT_RECORD_INVALID", _validator(ASSEMBLY_SCHEMA_FILE, "workspaceRecord"), record)


def validate_personal_binding_settings(settings: dict[str, Any]) -> None:
    """Validate a scoped personal binding settings document."""
    _raise_schema_error("BINDING_SETTINGS_INVALID", _validator(BINDING_SETTINGS_SCHEMA_FILE), settings)


def validate_test_suite(suite: dict[str, Any]) -> None:
    """Validate tests/cases.json structure and unique case_ids."""
    _raise_schema_error("TEST_SUITE_INVALID", _validator(TEST_CASES_SCHEMA_FILE), suite)
    seen: set[str] = set()
    for case in suite.get("cases", []):
        cid = case["case_id"]
        if cid in seen:
            raise WorkbenchError(
                422,
                "TEST_SUITE_INVALID",
                f"测试样例标识重复：{cid}",
                detail={"detail_key": "workbenchAssistants.errors.duplicateCaseId", "case_id": cid},
            )
        seen.add(cid)


def validate_test_run_receipt(receipt: dict[str, Any]) -> None:
    """Validate a local test run receipt against #/$defs/testRunReceipt."""
    _raise_schema_error("TEST_RECEIPT_INVALID", _validator(TEST_CASES_SCHEMA_FILE, "testRunReceipt"), receipt)


def compute_content_digest(body: dict[str, Any], dependency_lock: list[dict[str, Any]]) -> str:
    """Compute immutable content digest over body and sorted dependency lock."""
    ordered_lock = sorted(dependency_lock, key=lambda item: (item["kind"], item["key"]))
    return sha256_canonical({"body": body, "dependency_lock": ordered_lock})


def compute_execution_semantic_digest(body: dict[str, Any], dependency_lock: list[dict[str, Any]]) -> str:
    """Compute execution-only digest excluding pure display metadata (name/description)."""
    ordered_lock = sorted(dependency_lock, key=lambda item: (item["kind"], item["key"]))
    semantic_body = {
        "schema_version": body["schema_version"],
        "scope": body["scope"],
        "targets": body.get("targets", []),
        "expert": body["expert"],
        "capabilities": body["capabilities"],
        "tasks": body["tasks"],
        "slots": body["slots"],
        "hosts": body.get("hosts", ["workpal_local"]),
        "os": body.get("os", []),
    }
    return sha256_canonical({"semantic_body": semantic_body, "dependency_lock": ordered_lock})
