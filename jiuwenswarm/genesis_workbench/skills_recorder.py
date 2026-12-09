"""Discovery of guidance files saved by older Workbench recorders."""

from pathlib import Path
from typing import Any

import yaml

from jiuwenswarm.common.paths import get_agent_skills_dir


def list_recorded_workbench_skills(skills_dir: Path | None = None) -> list[dict[str, Any]]:
    """List reusable skills recorded via Workbench Teach-by-Showing."""
    root = (skills_dir if skills_dir is not None else get_agent_skills_dir()).resolve()
    if not root.is_dir():
        return []
    results: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or child.name.startswith("."):
            continue
        skill_md = child / "SKILL.md"
        if not skill_md.is_file():
            continue
        try:
            raw = skill_md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not raw.startswith("---"):
            continue
        parts = raw.split("---", 2)
        if len(parts) < 3:
            continue
        try:
            meta = yaml.safe_load(parts[1])
        except yaml.YAMLError:
            continue
        if not isinstance(meta, dict) or meta.get("source") != "workbench-recorder":
            continue
        results.append(
            {
                "slug": str(meta.get("name") or child.name),
                "name": str(meta.get("display_name") or meta.get("name") or child.name),
                "description": str(meta.get("description") or ""),
                "app_name": str(meta.get("app_name") or ""),
                "target_url": str(meta.get("target_url") or ""),
                "step_count": int(meta.get("step_count") or 0),
                "created_at": str(meta.get("created_at") or ""),
                "path": str(skill_md),
            },
        )
    results.sort(key=lambda item: item.get("created_at", ""), reverse=True)
    return results
