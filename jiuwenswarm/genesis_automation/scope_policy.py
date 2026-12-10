"""Scope policy filtering and fail-closed cross-surface tool bridge for workbench automation skills (M4/P2).

Ensures INV-01 (Main Task-Space Agent zero-impact):
- Workbench automation skills (source='workbench-automation') default to
  scope_policy='workbench_auto_main_explicit'.
- In Main Task-Space automatic skill discovery (DisabledSkillsProvider), these skills are
  excluded by default so ordinary Q&A / coding sessions never waste tokens or mis-trigger
  desktop UI automation.
- Users who explicitly opt a skill into scope_policy='global_auto' allow automatic discovery.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from jiuwenswarm.common.paths import get_agent_skills_dir
from jiuwenswarm.genesis_automation.compiler import load_compiled_skill
from jiuwenswarm.genesis_automation.mcp_executor import (
    McpStdioStepExecutor,
    create_llm_heal_resolver,
    is_electron_mcp_available,
)
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_automation.runner import AutomationSkillRunner
from jiuwenswarm.genesis_workbench.assistant import _default_llm_caller
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

logger = logging.getLogger(__name__)


_WORKBENCH_BUILTIN_SKILL_IDS = frozenset({"workbench-browser-automation"})


def _workbench_builtin_skill_names(skill_dir: Path) -> set[str]:
    names: set[str] = set()
    is_builtin = skill_dir.name in _WORKBENCH_BUILTIN_SKILL_IDS
    frontmatter_name = ""
    skill_md = skill_dir / "SKILL.md"
    if skill_md.is_file():
        try:
            with skill_md.open("r", encoding="utf-8", errors="ignore") as stream:
                head = stream.read(2048)
            lines = head.splitlines()
            if lines and lines[0].strip() == "---":
                for line in lines[1:]:
                    stripped = line.strip()
                    if stripped == "---":
                        break
                    if ":" not in stripped:
                        continue
                    key, _, val = stripped.partition(":")
                    k = key.strip().lower()
                    v = val.strip().strip("\"'")
                    if k == "source" and v.lower() == "workbench-builtin":
                        is_builtin = True
                    elif k == "name" and v:
                        frontmatter_name = v
        except OSError:
            pass
    if is_builtin:
        names.add(skill_dir.name)
        if frontmatter_name:
            names.add(frontmatter_name)
    return names


def list_main_agent_auto_excluded_wb_skills(skills_dir: Path | None = None) -> set[str]:
    """Return workbench skill directory names excluded from main task-space auto-discovery."""
    root = (skills_dir if skills_dir is not None else get_agent_skills_dir()).resolve()
    if not root.is_dir():
        return set()
    excluded: set[str] = set()
    try:
        children = list(root.iterdir())
    except OSError:
        return set()
    for child in children:
        if not child.is_dir() or child.name.startswith("."):
            continue
        builtin_names = _workbench_builtin_skill_names(child)
        if builtin_names:
            excluded.update(builtin_names)
            continue
        manifest_path = child / "meta" / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(manifest, dict):
            continue
        if manifest.get("source") != "workbench-automation":
            continue
        scope_policy = str(manifest.get("scope_policy") or "workbench_auto_main_explicit").strip().lower()
        if scope_policy != "global_auto":
            excluded.add(child.name)
            slug = str(manifest.get("slug") or "").strip()
            if slug:
                excluded.add(slug)
    return excluded


def is_workbench_automation_skill(skill_slug: str, *, skills_dir: Path | None = None) -> bool:
    """Return True when skill_slug points to a compiled workbench-automation bundle."""
    clean = str(skill_slug or "").strip()
    if not clean or ".." in clean or "/" in clean or "\\" in clean:
        return False
    root = (skills_dir if skills_dir is not None else get_agent_skills_dir()).resolve()
    manifest_path = (root / clean / "meta" / "manifest.json").resolve()
    if not manifest_path.is_relative_to(root) or not manifest_path.is_file():
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        return isinstance(manifest, dict) and manifest.get("source") == "workbench-automation"
    except (OSError, ValueError):
        return False


def execute_workbench_skill_from_external_surface(
    skill_slug: str,
    *,
    params: dict[str, Any] | None = None,
    trigger: str = "main_explicit",
    skills_dir: Path | None = None,
    run_store: RunStateStore | None = None,
    step_executor: Any = None,
) -> dict[str, Any]:
    """Fail-closed execution bridge for explicit Main Task-Space or Cron invocations."""
    try:
        loaded = load_compiled_skill(skill_slug, skills_dir=skills_dir)
    except WorkbenchError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message}

    owned_mcp: McpStdioStepExecutor | None = None
    executor = step_executor
    if executor is None:
        if not is_electron_mcp_available():
            return {
                "ok": False,
                "code": "DESKTOP_OFFLINE",
                "error": "DESKTOP_OFFLINE: 工作台自动化技能需要在桌面客户端在线状态下运行。",
            }
        manifest = loaded["manifest"]
        owned_mcp = McpStdioStepExecutor(
            app_id=str(manifest.get("app_id") or ""),
            allowed_origins=list(manifest.get("allowed_origins") or []),
            auto_open=True,
        )
        executor = owned_mcp

    try:
        runner = AutomationSkillRunner(
            run_store=run_store or RunStateStore(),
            skills_dir=skills_dir,
            step_executor=executor,
            heal_resolver=create_llm_heal_resolver(_default_llm_caller),
        )
        state = runner.run_skill(
            skill_slug,
            params=params or {},
            trigger=trigger,
            desktop_online=True,
        )
        return {
            "ok": state.get("status") == "completed",
            "status": state.get("status"),
            "run_id": state.get("run_id"),
            "pending_checkpoint": state.get("pending_checkpoint"),
            "artifacts": state.get("artifacts") or [],
            "error": state.get("error"),
        }
    except WorkbenchError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "detail": exc.detail}
    finally:
        if owned_mcp is not None:
            owned_mcp.close()
