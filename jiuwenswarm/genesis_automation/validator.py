"""Standardized bundle validator aligning workbench automation skills with skill-creator contracts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

import yaml

ALLOWED_STEP_PRIMITIVES: frozenset[str] = frozenset(
    {
        "switch_tab",
        "navigate",
        "click",
        "fill",
        "select",
        "wait_for",
        "capture_api",
        "read_api_data",
        "fetch_paginated",
        "extract_table",
        "capture_screenshot",
        "human_checkpoint",
        "run_transform",
        "foreach_row",
    },
)

STEP_OP_ALIAS_MAP: dict[str, str] = {
    "input": "fill",
    "wait": "wait_for",
    "export_excel": "run_transform",
    "list_apis": "capture_api",
    "browser_click": "click",
    "browser_navigate": "navigate",
    "browser_type": "fill",
    "browser_fill_form": "fill",
    "browser_select_option": "select",
    "browser_take_screenshot": "capture_screenshot",
    "workbench_export_api_data": "capture_api",
    "workbench_fetch_paginated_api": "fetch_paginated",
    "workbench_export_excel": "run_transform",
}


def normalize_step_primitive(raw_op: Any) -> str:
    """Normalize known browser/workbench tool aliases into controlled step primitives."""
    cleaned = str(raw_op or "click").strip().lower()
    return STEP_OP_ALIAS_MAP.get(cleaned, cleaned)

_SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$|^[a-z0-9]$")
_SECRET_RE = re.compile(r"(password|passwd|pwd|secret|token|cookie|pin|cvv|passcode|密码|口令)", re.IGNORECASE)
_PLACEHOLDER_DESC_RE = re.compile(r"^由协同对话沉淀[，,\s]*共\s*\d+\s*个步骤[。.]?$")
_SKILL_DISPLAY_REQUIRED_KEYS = (
    "display_name_zh",
    "description_zh",
    "display_name_en",
    "description_en",
)


def _parse_frontmatter(path: Path) -> tuple[dict[str, Any] | None, str, str | None]:
    if not path.is_file():
        return None, "", f"缺少必填文件: {path.name}"
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, "", f"无法读取 {path.name}: {exc}"
    stripped = raw.lstrip("\ufeff\r\n")
    if not stripped.startswith("---"):
        return None, raw, f"{path.name} 必须以 YAML frontmatter (---) 开头"
    parts = stripped.split("---", 2)
    if len(parts) < 3:
        return None, raw, f"{path.name} YAML frontmatter 缺少结束分隔符 ---"
    try:
        meta = yaml.safe_load(parts[1])
    except yaml.YAMLError as exc:
        return None, raw, f"{path.name} YAML frontmatter 解析失败: {exc}"
    if not isinstance(meta, dict):
        return None, raw, f"{path.name} YAML frontmatter 必须是键值对象"
    return meta, parts[2].strip(), None


def validate_automation_skill_bundle(skill_dir: Path, *, expected_slug: str | None = None) -> list[str]:
    """Validate a compiled workbench automation skill directory against skill-creator standards.

    Returns an empty list when valid, or a list of human-readable validation errors.
    """
    errors: list[str] = []
    if not skill_dir.is_dir():
        return [f"技能目录不存在: {skill_dir}"]

    slug = (expected_slug or skill_dir.name).strip()
    if not slug or len(slug) > 64 or not _SLUG_PATTERN.match(slug):
        errors.append(f"技能目录名/slug 不符合 kebab-case 规范 (<=64): {slug!r}")

    # 1. Validate SKILL.md
    skill_meta, skill_body, skill_err = _parse_frontmatter(skill_dir / "SKILL.md")
    if skill_err:
        errors.append(skill_err)
    elif skill_meta is not None:
        fm_name = str(skill_meta.get("name") or "").strip()
        if fm_name != slug:
            errors.append(f"SKILL.md frontmatter name ({fm_name!r}) 必须与目录名 ({slug!r}) 一致")
        fm_desc = str(skill_meta.get("description") or "").strip()
        if len(fm_desc) < 10:
            errors.append("SKILL.md frontmatter description 过短（至少 10 个字符），无法支撑大模型路由触发")
        elif _PLACEHOLDER_DESC_RE.match(fm_desc):
            errors.append("SKILL.md frontmatter description 不能使用无语义占位文案（如「由协同对话沉淀，共 N 个步骤」）")
        if not skill_body:
            errors.append("SKILL.md 正文不能为空")

    # 2. Validate skill_display.md (aligned with skill-creator mandatory delivery contract)
    display_meta, _, display_err = _parse_frontmatter(skill_dir / "skill_display.md")
    if display_err:
        errors.append(display_err)
    elif display_meta is not None:
        for key in _SKILL_DISPLAY_REQUIRED_KEYS:
            val = str(display_meta.get(key) or "").strip()
            if not val:
                errors.append(f"skill_display.md 缺少非空必填字段: {key}")

    # 3. Validate workflow/steps.json, meta/locators.json, meta/manifest.json
    steps_path = skill_dir / "workflow" / "steps.json"
    locators_path = skill_dir / "meta" / "locators.json"
    manifest_path = skill_dir / "meta" / "manifest.json"

    steps_bytes: bytes | None = None
    locators_bytes: bytes | None = None
    manifest: dict[str, Any] | None = None

    if not steps_path.is_file():
        errors.append("缺少 workflow/steps.json")
    else:
        try:
            steps_bytes = steps_path.read_bytes()
            steps_doc = json.loads(steps_bytes.decode("utf-8"))
            raw_steps = steps_doc.get("steps") if isinstance(steps_doc, dict) else None
            if not isinstance(raw_steps, list) or not raw_steps:
                errors.append("workflow/steps.json 必须包含至少 1 个有效步骤")
            else:
                for idx, step in enumerate(raw_steps, start=1):
                    if not isinstance(step, dict):
                        errors.append(f"步骤 #{idx} 不是合法对象")
                        continue
                    op = str(step.get("op") or "").strip().lower()
                    if op not in ALLOWED_STEP_PRIMITIVES:
                        errors.append(f"步骤 #{idx} 使用了不支持的原语: {op!r}")
                    intent = str(step.get("intent") or "")
                    if _SECRET_RE.search(intent):
                        errors.append(f"步骤 #{idx} 疑似包含敏感凭据字段，禁止落盘")
        except (OSError, ValueError) as exc:
            errors.append(f"workflow/steps.json 解析失败: {exc}")

    if not locators_path.is_file():
        errors.append("缺少 meta/locators.json")
    else:
        try:
            locators_bytes = locators_path.read_bytes()
            locators_doc = json.loads(locators_bytes.decode("utf-8"))
            if not isinstance(locators_doc, dict):
                errors.append("meta/locators.json 必须是 JSON 对象")
        except (OSError, ValueError) as exc:
            errors.append(f"meta/locators.json 解析失败: {exc}")

    if not manifest_path.is_file():
        errors.append("缺少 meta/manifest.json")
    else:
        try:
            parsed_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(parsed_manifest, dict):
                errors.append("meta/manifest.json 必须是 JSON 对象")
            else:
                manifest = parsed_manifest
        except (OSError, ValueError) as exc:
            errors.append(f"meta/manifest.json 解析失败: {exc}")

    if manifest is not None:
        if str(manifest.get("slug") or "").strip() != slug:
            errors.append("meta/manifest.json slug 与目录名不一致")
        integrity = manifest.get("integrity")
        if isinstance(integrity, dict):
            if steps_bytes is not None:
                expected_steps_sha = str(integrity.get("steps_sha256") or "")
                actual_steps_sha = hashlib.sha256(steps_bytes).hexdigest()
                if expected_steps_sha and expected_steps_sha != actual_steps_sha:
                    errors.append("meta/manifest.json steps_sha256 校验不一致")
            if locators_bytes is not None:
                expected_loc_sha = str(integrity.get("locators_sha256") or "")
                actual_loc_sha = hashlib.sha256(locators_bytes).hexdigest()
                if expected_loc_sha and expected_loc_sha != actual_loc_sha:
                    errors.append("meta/manifest.json locators_sha256 校验不一致")

    return errors
