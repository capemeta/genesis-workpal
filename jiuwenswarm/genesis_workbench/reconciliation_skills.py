"""Workbench-only, versioned read-only reconciliation skills."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
import re
from typing import Any

from jiuwenswarm.common.config_persistence import atomic_write
from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_workbench.datasets import load_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import utc_now_iso
from jiuwenswarm.genesis_workbench.reconciliation import REPORT_MIME_TYPES, find_report


def _skill_root(owner_key: str) -> Path:
    if not re.fullmatch(r"local-personal|[a-f0-9]{64}", owner_key):
        raise WorkbenchError(403, "WORKBENCH_IDENTITY_UNAVAILABLE", "无法确认工作台技能归属")
    root = get_workspace_root_dir().resolve() / "workbench_skills" / "reconciliation" / owner_key
    if root.resolve() != root:
        raise WorkbenchError(403, "INVALID_SKILL_STORAGE", "工作台核对技能目录无效")
    return root


def save_reconciliation_skill(session_dir: Path, owner_key: str, dataset_id: str, name: str) -> dict[str, Any]:
    """Derive replay parameters from actual captured inputs and completed outputs."""
    result, _ = load_dataset(session_dir, dataset_id)
    if result["source_kind"] != "reconciliation" or len(result["input_dataset_ids"]) != 2:
        raise WorkbenchError(400, "RECONCILIATION_REQUIRED", "请选择已交付的双系统核对结果")
    inputs = []
    for input_id, field in zip(result["input_dataset_ids"], result["join_fields"]):
        metadata, _ = load_dataset(session_dir, input_id)
        if metadata["source_kind"] != "visible_table" or not metadata["source_app_id"] or field not in metadata["columns"]:
            raise WorkbenchError(400, "TABLE_CAPTURE_REQUIRED", "保存核对技能需要两份有实际页签来源和列名的表格")
        inputs.append({"app_id": metadata["source_app_id"], "field": field, "columns": metadata["columns"]})
    if inputs[0]["app_id"] == inputs[1]["app_id"]:
        raise WorkbenchError(400, "AMBIGUOUS_SKILL_INPUTS", "核对技能需要两个可单独授权的应用来源")
    formats = []
    for file_format in REPORT_MIME_TYPES:
        try:
            find_report(session_dir, dataset_id, file_format)
        except WorkbenchError as exc:
            if exc.code != "REPORT_UNAVAILABLE":
                raise
        else:
            formats.append(file_format)
    if not formats:
        raise WorkbenchError(400, "COMPLETED_REPORT_REQUIRED", "至少交付一份核对报告后才能保存技能")
    skill = {
        "version": 1,
        "name": name.strip()[:100] or result["name"],
        "inputs": inputs,
        "cardinality": result["cardinality"],
        "formats": formats,
    }
    skill["skill_id"] = _skill_content_id(skill)
    path = _skill_root(owner_key) / f"{skill['skill_id']}.json"
    if path.exists():
        return load_reconciliation_skill(owner_key, skill["skill_id"])
    skill["created_at"] = utc_now_iso()
    atomic_write(path, json.dumps(skill, ensure_ascii=False, indent=2).encode("utf-8"))
    return skill


def _skill_content_id(skill: dict[str, Any]) -> str:
    fields = {key: skill[key] for key in ("version", "name", "inputs", "cardinality", "formats")}
    digest = sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return f"wbr_{digest[:32]}"


def load_reconciliation_skill(owner_key: str, skill_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"wbr_[a-f0-9]{32}", skill_id):
        raise WorkbenchError(400, "INVALID_SKILL_ID", "工作台核对技能 ID 无效")
    path = _skill_root(owner_key) / f"{skill_id}.json"

    def valid_input(item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        app_id, field, columns = item.get("app_id"), item.get("field"), item.get("columns")
        return (
            isinstance(app_id, str) and 0 < len(app_id) <= 120
            and isinstance(field, str) and isinstance(columns, list) and 0 < len(columns) <= 40
            and field in columns and all(isinstance(key, str) and 0 < len(key) <= 120 for key in columns)
        )

    try:
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 16384:
            raise ValueError("Invalid Workbench skill path or size")
        skill = json.loads(path.read_text(encoding="utf-8"))
        inputs, formats = skill["inputs"], skill["formats"]
        if (
            skill["version"] != 1 or skill["skill_id"] != skill_id
            or not isinstance(skill["name"], str) or not isinstance(skill["created_at"], str)
            or skill["cardinality"] not in ("one_to_one", "many_to_one") or not isinstance(inputs, list) or len(inputs) != 2
            or not isinstance(formats, list) or not 1 <= len(formats) <= 3
            or any(not isinstance(item, str) or item not in REPORT_MIME_TYPES for item in formats)
            or not all(valid_input(item) for item in inputs)
            or inputs[0]["app_id"] == inputs[1]["app_id"]
            or _skill_content_id(skill) != skill_id
        ):
            raise ValueError("Invalid Workbench skill")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        raise WorkbenchError(404, "WORKBENCH_SKILL_UNAVAILABLE", "当前账号的核对技能不可用") from exc
    return {key: skill[key] for key in ("version", "skill_id", "name", "inputs", "cardinality", "formats", "created_at")}


def list_reconciliation_skills(owner_key: str) -> list[dict[str, Any]]:
    root = _skill_root(owner_key)
    items = []
    for path in root.glob("wbr_*.json"):
        try:
            items.append(load_reconciliation_skill(owner_key, path.stem))
        except WorkbenchError:
            continue
    return sorted(items, key=lambda item: (item["created_at"], item["skill_id"]), reverse=True)[:20]
