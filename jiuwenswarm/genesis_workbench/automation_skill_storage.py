"""Workbench compiled skill locations and compatibility lookup for old bundles."""

from pathlib import Path
from typing import Any

from jiuwenswarm.common.paths import get_agent_skills_dir, get_workspace_root_dir
from jiuwenswarm.genesis_automation.compiler import list_compiled_skills
from jiuwenswarm.genesis_workbench.errors import WorkbenchError


def workbench_compiled_skills_dir() -> Path:
    root = get_workspace_root_dir().resolve() / "workbench_skills" / "compiled"
    if root.resolve() != root:
        raise WorkbenchError(403, "INVALID_SKILL_STORAGE", "工作台技能目录无效")
    return root


def compiled_skill_root(slug: str, legacy_root: Path | None = None) -> Path:
    """Resolve new bundles locally and older bundles through their existing directory."""
    if legacy_root is not None:
        return legacy_root
    local_root = workbench_compiled_skills_dir().resolve()
    if slug and not any(part in slug for part in ("..", "/", "\\")):
        candidate = local_root / slug
        if candidate.resolve() == candidate and candidate.is_dir():
            return local_root
    return get_agent_skills_dir()


def list_workbench_compiled_skills(legacy_root: Path | None = None) -> list[dict[str, Any]]:
    legacy = list_compiled_skills(skills_dir=legacy_root)
    if legacy_root is not None:
        return legacy
    local = list_compiled_skills(skills_dir=workbench_compiled_skills_dir())
    skills = {skill["slug"]: skill for skill in [*legacy, *local] if skill.get("slug")}
    return sorted(skills.values(), key=lambda skill: str(skill.get("updated_at", "")), reverse=True)
