"""Workspace-local storage for WorkPal compiled workflows."""

from pathlib import Path
from typing import Any

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_automation.compiler import list_compiled_skills
from jiuwenswarm.genesis_workbench.errors import WorkbenchError


def workbench_compiled_skills_dir() -> Path:
    root = get_workspace_root_dir().resolve() / "workbench_skills" / "compiled"
    if root.resolve() != root:
        raise WorkbenchError(403, "INVALID_SKILL_STORAGE", "工作台技能目录无效")
    return root


def compiled_skill_root(override: Path | None = None) -> Path:
    return override.resolve() if override is not None else workbench_compiled_skills_dir()


def require_current_workflow(loaded: dict[str, Any]) -> None:
    manifest = loaded["manifest"]
    if not loaded.get("inputs_match") or not isinstance(manifest, dict) or not isinstance(loaded["steps"], list):
        raise WorkbenchError(422, "WORKBENCH_DEFINITION_INVALID", "Workflow inputs changed")
    if (manifest.get("schema_version") != 2 or manifest.get("admission_version") != 1
            or type(manifest.get("enabled_for_chat")) is not bool
            or manifest.get("trigger_policy") not in ("auto", "manual_only")
            or manifest.get("source") != "workbench-automation" or manifest.get("slug") != loaded["slug"]
            or manifest.get("source_type") or manifest.get("has_transform_script") is not False
            or loaded.get("transform_path") or manifest.get("step_count") != len(loaded["steps"])):
        raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Workflow requires review")


def list_workbench_compiled_skills(override: Path | None = None) -> list[dict[str, Any]]:
    return list_compiled_skills(skills_dir=compiled_skill_root(override))
