"""Dual-layer hybrid automation skill compiler (SKILL.md + 10-primitive steps.json + transform.py + locators.json)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any
from urllib.parse import urlparse
import uuid

import yaml

from jiuwenswarm.common.paths import get_agent_skills_dir
from jiuwenswarm.genesis_automation.validator import (
    ALLOWED_STEP_PRIMITIVES,
    normalize_step_primitive,
    validate_automation_skill_bundle,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_SECRET_RE = re.compile(r"(password|passwd|pwd|secret|token|cookie|pin|cvv|passcode|密码|口令)", re.IGNORECASE)
_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_PLACEHOLDER_DESC_RE = re.compile(r"^由协同对话沉淀[，,\s]*共\s*\d+\s*个步骤[。.]?$")
_MAX_STEPS = 80
_MAX_NAME_ZH_LEN = 64
_MAX_DESC_ZH_LEN = 1000
_MAX_AGENT_DESC_LEN = 1000
_MAX_NAME_EN_LEN = 80
_MAX_DESC_EN_LEN = 600
_MAX_SKILL_MD_BODY_LEN = 6000
_VALID_TRIGGER_POLICIES = frozenset({"auto", "manual_only"})
_VALID_SCOPE_POLICIES = frozenset({"workbench_auto_main_explicit", "global_auto"})


def compile_read_checks(kinds: list[str], source_count: int) -> list[str]:
    """Compile an ordered read recipe without invoking the legacy script emitter."""
    allowed = {"metric", "detail", "compare", "docx", "xlsx", "pptx", "chart"}
    if (not kinds or set(kinds) - allowed or source_count != (2 if "compare" in kinds else 1)
            or sum(kind in kinds for kind in ("metric", "detail", "compare")) != 1
            or any(kinds.count(k) > 1 for k in set(kinds) - {"metric"})
            or "chart" in kinds and "metric" not in kinds
            or "pptx" in kinds and "compare" not in kinds
            or "docx" in kinds and "detail" in kinds):
        raise ValueError("Incompatible task outputs")
    required = ["source_identity", "scope", "snapshot", "unique_keys", "complete", "no_external_delivery"]
    return required + [f"g{i}.{kind}" for i, kind in enumerate(kinds, 1)]


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_slug(name: str, app_name: str = "", slug_base: str = "") -> str:
    base_hint = _SLUG_RE.sub("-", str(slug_base or "").strip().lower()).strip("-")
    base_hint = re.sub(r"-{2,}", "-", base_hint)
    if base_hint.startswith("wb-"):
        base_hint = base_hint[3:].strip("-")
    app_ascii = _SLUG_RE.sub("-", str(app_name or "").strip().lower()).strip("-")
    app_ascii = re.sub(r"-{2,}", "-", app_ascii)[:18].strip("-")

    raw = f"{app_name}-{name}-{base_hint}" if app_name else f"{name}-{base_hint}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]

    if base_hint:
        prefix = f"{app_ascii}-{base_hint}" if app_ascii and not base_hint.startswith(app_ascii) else base_hint
        slug = f"wb-{prefix[:42].strip('-')}"
    else:
        ascii_part = _SLUG_RE.sub("-", raw.lower()).strip("-")
        ascii_part = re.sub(r"-{2,}", "-", ascii_part)
        if not ascii_part:
            slug = f"wb-auto-{digest}"
        else:
            slug = f"wb-{ascii_part[:32].strip('-')}-{digest[:6]}"
    slug = re.sub(r"-{2,}", "-", slug).strip("-")[:60]
    if not slug or ".." in slug or "/" in slug or "\\" in slug:
        raise WorkbenchError(400, "INVALID_SKILL_NAME", "技能标识不合法")
    return slug


def _allocate_non_colliding_slug(
    root: Path,
    *,
    requested_slug: str = "",
    overwrite_slug: str = "",
    name: str = "",
    app_name: str = "",
    slug_base: str = "",
) -> tuple[str, bool]:
    """Allocate a safe slug. Never silently overwrites an existing skill unless overwrite_slug is given."""
    clean_overwrite = str(overwrite_slug or "").strip()
    if clean_overwrite:
        if ".." in clean_overwrite or "/" in clean_overwrite or "\\" in clean_overwrite:
            raise WorkbenchError(400, "INVALID_SKILL_NAME", "技能标识非法")
        target = (root / clean_overwrite).resolve()
        if not target.is_relative_to(root):
            raise WorkbenchError(400, "INVALID_SKILL_NAME", "技能目录路径非法")
        if target.exists():
            manifest_path = target / "meta" / "manifest.json"
            if manifest_path.is_file():
                try:
                    existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    existing_manifest = {}
                if existing_manifest.get("source") != "workbench-automation":
                    raise WorkbenchError(409, "SKILL_OVERWRITE_FORBIDDEN", "目标技能不是工作台自动化技能，禁止覆盖")
            else:
                raise WorkbenchError(409, "SKILL_OVERWRITE_FORBIDDEN", "目标目录不是工作台自动化技能，禁止覆盖")
        return clean_overwrite, True

    candidate = str(requested_slug or "").strip() or _make_slug(name, app_name, slug_base)
    if ".." in candidate or "/" in candidate or "\\" in candidate:
        raise WorkbenchError(400, "INVALID_SKILL_NAME", "技能标识非法")

    if not (root / candidate).exists():
        return candidate, False

    # Prevent silent overwrite: append short unique suffix.
    base_prefix = candidate[:52].rstrip("-")
    for _ in range(12):
        suffix = uuid.uuid4().hex[:6]
        unique_slug = f"{base_prefix}-{suffix}"
        if not (root / unique_slug).exists():
            return unique_slug, False
    raise WorkbenchError(409, "SKILL_SLUG_CONFLICT", "无法分配唯一技能标识，请重试")


def _render_skill_display_md(
    *,
    display_name_zh: str,
    description_zh: str,
    display_name_en: str,
    description_en: str,
) -> str:
    display_fm = {
        "display_name_zh": display_name_zh,
        "description_zh": description_zh,
        "display_name_en": display_name_en,
        "description_en": description_en,
    }
    fm_yaml = yaml.safe_dump(display_fm, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{fm_yaml}\n---\n"


def _atomic_commit_skill_dir(tmp_dir: Path, target_dir: Path, *, allow_overwrite: bool) -> None:
    """Commit validated skill directory safely across Windows, macOS, and Linux."""
    if not target_dir.exists():
        os.replace(tmp_dir, target_dir)
        return
    if not allow_overwrite:
        raise WorkbenchError(409, "SKILL_ALREADY_EXISTS", f"技能目录已存在: {target_dir.name}")
    backup_dir = target_dir.parent / f".bak-{target_dir.name}-{uuid.uuid4().hex[:8]}"
    os.replace(target_dir, backup_dir)
    try:
        os.replace(tmp_dir, target_dir)
    except Exception:
        # Roll back previous version if replacing fails.
        if not target_dir.exists() and backup_dir.exists():
            os.replace(backup_dir, target_dir)
        raise
    else:
        shutil.rmtree(backup_dir, ignore_errors=True)


def _extract_origin(raw_url: str) -> str:
    parsed = urlparse(str(raw_url or "").strip())
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def _build_default_transform_py(export_config: dict[str, Any]) -> str:
    group_by = repr(str(export_config.get("group_by") or ""))
    sum_fields = repr([str(f) for f in (export_config.get("sum_fields") or []) if str(f).strip()])
    filename = repr(str(export_config.get("filename") or "自动化统计台账.xlsx"))
    title = repr(str(export_config.get("title") or "WorkPal 自动化报表"))
    return (
        '"""Pure data transform script (no browser privileges, reads raw_records.json only)."""\n'
        "from __future__ import annotations\n\n"
        "import json\n"
        "from pathlib import Path\n"
        "import sys\n\n"
        "from jiuwenswarm.genesis_automation.excel_exporter import export_records_to_excel\n\n\n"
        "def main() -> int:\n"
        "    if len(sys.argv) < 3:\n"
        '        raise SystemExit("Usage: transform.py <input_json> <runs_base_dir> [run_id]")\n'
        "    input_path = Path(sys.argv[1])\n"
        "    runs_base = Path(sys.argv[2])\n"
        '    run_id = sys.argv[3] if len(sys.argv) > 3 else "transform_run"\n'
        '    records = json.loads(input_path.read_text(encoding="utf-8"))\n'
        "    if not isinstance(records, list):\n"
        "        records = []\n"
        "    result = export_records_to_excel(\n"
        "        records,\n"
        f"        filename={filename},\n"
        f"        title={title},\n"
        f"        group_by={group_by} or None,\n"
        f"        sum_fields={sum_fields},\n"
        '        source_channel="api",\n'
        "        run_id=run_id,\n"
        "        runs_base_dir=runs_base,\n"
        "    )\n"
        '    print(json.dumps(result, ensure_ascii=False))\n'
        "    return 0\n\n\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(main())\n"
    )


def _normalize_steps_and_locators(
    raw_steps: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    normalized_steps: list[dict[str, Any]] = []
    locators: dict[str, Any] = {}
    used_step_ids: set[str] = set()
    last_api_signature: tuple[str, str] | None = None

    if len(raw_steps) > _MAX_STEPS:
        raise WorkbenchError(422, "SKILL_STEP_LIMIT", "流程步骤超出上限，请拆分后再保存")
    for idx, raw in enumerate(raw_steps, start=1):
        if not isinstance(raw, dict):
            continue
        # Golden Path distillation: skip failed steps when compiling from chat traces.
        if str(raw.get("status") or "").strip().lower() == "error":
            continue
        op = normalize_step_primitive(raw.get("op") or raw.get("type") or raw.get("kind") or "click")
        if op not in ALLOWED_STEP_PRIMITIVES:
            raise WorkbenchError(400, "UNSUPPORTED_STEP_OP", f"不支持的技能原语: {op}")

        # Golden Path distillation: collapse consecutive identical read-only API fetches.
        if op in {"capture_api", "read_api_data", "fetch_paginated"}:
            api_pattern = str(raw.get("api_url_pattern") or raw.get("urlPath") or raw.get("url_path") or "").strip()
            sig = (op, api_pattern)
            if api_pattern and sig == last_api_signature:
                continue
            last_api_signature = sig
        else:
            last_api_signature = None

        label = str(raw.get("label") or raw.get("intent") or f"步骤 {idx}").strip()[:100]
        if _SECRET_RE.search(label):
            # Never persist credential steps into reusable skills.
            continue

        candidate_id = str(raw.get("step_id") or f"step_{idx:02d}").strip()[:40]
        step_id = candidate_id
        if not step_id or step_id in used_step_ids:
            seq = len(normalized_steps) + 1
            while f"step_{seq:02d}" in used_step_ids:
                seq += 1
            step_id = f"step_{seq:02d}"
        used_step_ids.add(step_id)
        step_obj: dict[str, Any] = {
            "step_id": step_id,
            "op": op,
            "intent": label,
            "high_risk": bool(raw.get("high_risk")),
        }
        for opt_key in (
            "tab_id",
            "url",
            "value",
            "param_name",
            "page_param",
            "max_pages",
            "api_url_pattern",
            "idempotency_key",
            "ms",
        ):
            if raw.get(opt_key) is not None and raw.get(opt_key) != "":
                step_obj[opt_key] = raw[opt_key]

        if op in {"click", "fill", "select"}:
            loc: dict[str, Any] = {
                "role": str(raw.get("role") or ("button" if op == "click" else "textbox"))[:30],
                "name": label,
                "text": str(raw.get("text") or "")[:100],
                "aria_label": str(raw.get("aria_label") or raw.get("ariaLabel") or "")[:100],
                "test_id": str(raw.get("test_id") or raw.get("testId") or "")[:80],
                "css_hint": str(raw.get("css_hint") or raw.get("cssHint") or raw.get("selector") or "")[:200],
                "href": str(raw.get("href") or "")[:200],
                "container_text": str(raw.get("container_text") or raw.get("containerText") or "")[:80],
                "element_id": str(raw.get("element_id") or raw.get("elementId") or "")[:64],
            }
            locators[step_id] = loc
        elif op in {"capture_api", "read_api_data", "fetch_paginated"}:
            locators[step_id] = {
                "method": str(raw.get("method") or "GET").upper(),
                "url_pattern": str(raw.get("api_url_pattern") or raw.get("urlPath") or raw.get("url_path") or "")[:240],
                "items_path": str(raw.get("items_path") or raw.get("itemsPath") or "")[:80],
                "page_param": str(raw.get("page_param") or "page")[:40],
            }
        normalized_steps.append(step_obj)

    return normalized_steps, locators


def _render_skill_md(
    *,
    slug: str,
    name: str,
    description: str,
    agent_description: str = "",
    skill_md_body: str = "",
    app_id: str,
    app_name: str,
    page_url: str,
    allowed_origins: list[str],
    steps: list[dict[str, Any]],
    created_at: str,
    params_schema: list[dict[str, Any]] | None = None,
    trigger_policy: str = "auto",
    scope_policy: str = "workbench_auto_main_explicit",
) -> str:
    effective_trigger_desc = (agent_description or description).strip()
    if len(effective_trigger_desc) < 10:
        effective_trigger_desc = (
            f"在「{app_name or app_id or '工作台业务系统'}」中执行「{name}」标准化自动化流程。"
            f"当用户要求在该系统完成同类操作时使用本技能。"
        )
    frontmatter = {
        "name": slug,
        "display_name": name,
        "description": effective_trigger_desc,
        "source": "workbench-automation",
        "trigger_policy": trigger_policy,
        "scope_policy": scope_policy,
        "app_name": app_name,
        "target_url": page_url,
        "step_count": len(steps),
        "created_at": created_at,
    }
    fm_yaml = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False).strip()
    step_lines = [
        f"{idx}. [`{s['op']}`] {s['intent']}" + ("（需人工确认）" if s.get("high_risk") else "")
        for idx, s in enumerate(steps, start=1)
    ]
    param_lines: list[str] = []
    if params_schema:
        param_lines.append("")
        param_lines.append("## 输入参数")
        param_lines.append("| 参数名 | 说明 | 必填 | 默认值 |")
        param_lines.append("| --- | --- | --- | --- |")
        for p in params_schema:
            p_name = str(p.get("name") or "")
            p_label = str(p.get("label") or p_name)
            p_req = "是" if p.get("required") else "否"
            p_def = str(p.get("default") or "-")
            param_lines.append(f"| `{p_name}` | {p_label} | {p_req} | `{p_def}` |")

    custom_body = str(skill_md_body or "").strip()[:_MAX_SKILL_MD_BODY_LEN]
    overview_lines: list[str]
    if custom_body:
        overview_lines = [
            custom_body,
            "",
            "## 运行边界元数据",
            f"- 目标系统：{app_name or app_id or '工作台业务系统'}",
            f"- 允许业务域名：{', '.join(allowed_origins) if allowed_origins else '当前绑定页面同源'}",
            f"- 业务简介：{description}",
            f"- 触发策略：`{trigger_policy}`（作用范围：`{scope_policy}`）",
            *param_lines,
        ]
    else:
        overview_lines = [
            "## 适用场景与触发边界",
            f"- 目标系统：{app_name or app_id or '工作台业务系统'}",
            f"- 允许业务域名：{', '.join(allowed_origins) if allowed_origins else '当前绑定页面同源'}",
            f"- 业务说明：{description}",
            f"- 触发策略：`{trigger_policy}`（作用范围：`{scope_policy}`）",
            *param_lines,
        ]

    return "\n".join(
        [
            "---",
            fm_yaml,
            "---",
            "",
            f"# {name}",
            "",
            *overview_lines,
            "",
            "## 执行方式（双层混合）",
            f"- 优先调用工具 `run_workbench_automation_skill(skill_slug=\"{slug}\", params={{...}})` 执行确定性回放（0-Token 毫秒级执行 + 定位失败自动有界自愈）。",
            "- 若用户同时提出了额外筛选、对比分析或生成 Word/PPT/PDF 办公报告等扩展需求，先通过本技能完成页面取数/导航，再调用办公或分析工具完成后续交付。",
            "",
            "## 执行步骤（确定性回放 + 失败自愈）",
            *step_lines,
            "",
            "## 安全与合规护栏",
            "- 浏览器交互由受信任宿主按受控原子原语代执行，`scripts/transform.py` 绝不持有浏览器 Token 或 Cookie。",
            "- 严禁读取或填写任何密码/口令字段；高危提交动作强制挂起交由人工确认。",
            "- 单次运行最多允许触发 3 次 AI 定位自愈，且绝不静默覆盖技能文件。",
            "",
        ],
    )


def compile_automation_skill(
    payload: dict[str, Any],
    *,
    skills_dir: Path | None = None,
) -> dict[str, Any]:
    """Compile Chat-to-Skill trace or recorded steps into a hybrid WorkPal automation skill bundle."""
    name = str(payload.get("display_name_zh") or payload.get("name") or "").strip()[:_MAX_NAME_ZH_LEN]
    if not name:
        raise WorkbenchError(400, "INVALID_SKILL_NAME", "请填写自动化技能名称")
    raw_description = str(payload.get("description_zh") or payload.get("description") or "").strip()[:_MAX_DESC_ZH_LEN]
    app_id = str(payload.get("app_id") or "").strip()[:80]
    app_name = str(payload.get("app_name") or "").strip()[:64]
    page_url = str(payload.get("page_url") or "").strip()[:1024]

    if raw_description and _PLACEHOLDER_DESC_RE.match(raw_description):
        raise WorkbenchError(
            422,
            "SKILL_VALIDATION_FAILED",
            "技能描述不能使用无语义占位文案（如「由协同对话沉淀，共 N 个步骤」），请补充具体适用场景",
        )

    raw_steps = payload.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise WorkbenchError(400, "EMPTY_STEPS", "至少需要 1 个有效执行步骤才能编译自动化技能")

    steps, locators = _normalize_steps_and_locators(raw_steps)
    if not steps:
        raise WorkbenchError(400, "EMPTY_STEPS", "过滤敏感字段后无可用步骤")

    export_config = payload.get("export_config") if isinstance(payload.get("export_config"), dict) else None
    if export_config and not any(s["op"] == "run_transform" for s in steps):
        steps.append(
            {
                "step_id": f"step_{len(steps) + 1:02d}",
                "op": "run_transform",
                "intent": f"按规则汇总统计并生成 {export_config.get('filename') or '台账.xlsx'}",
                "high_risk": False,
            },
        )

    raw_origins = payload.get("allowed_origins") if isinstance(payload.get("allowed_origins"), list) else []
    allowed_origins: list[str] = []
    for candidate in [*raw_origins, _extract_origin(page_url)]:
        ori = _extract_origin(str(candidate or ""))
        if ori and ori not in allowed_origins:
            allowed_origins.append(ori)

    raw_params = payload.get("params_schema") if isinstance(payload.get("params_schema"), list) else []
    params_schema: list[dict[str, Any]] = []
    for p in raw_params[:20]:
        if isinstance(p, dict) and str(p.get("name") or "").strip():
            params_schema.append(
                {
                    "name": str(p["name"]).strip()[:48],
                    "label": str(p.get("label") or p["name"]).strip()[:64],
                    "type": str(p.get("type") or "string").strip()[:20],
                    "required": bool(p.get("required", False)),
                    "default": p.get("default", ""),
                    "example": p.get("example", ""),
                },
            )

    root = (skills_dir if skills_dir is not None else get_agent_skills_dir()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    slug, is_overwrite = _allocate_non_colliding_slug(
        root,
        requested_slug=str(payload.get("slug") or ""),
        overwrite_slug=str(payload.get("overwrite_slug") or ""),
        name=name,
        app_name=app_name,
        slug_base=str(payload.get("slug_base") or ""),
    )
    skill_dir = (root / slug).resolve()
    if not skill_dir.is_relative_to(root):
        raise WorkbenchError(400, "INVALID_SKILL_NAME", "技能目录路径非法")

    sys_label = app_name or app_id or "工作台业务系统"
    description_zh = raw_description or f"在「{sys_label}」中执行「{name}」的双层混合自动化技能。"
    display_name_en = str(payload.get("display_name_en") or "").strip()[:_MAX_NAME_EN_LEN] or (
        f"{app_name} - {name}"[:_MAX_NAME_EN_LEN] if re.search(r"[a-zA-Z]", f"{app_name}{name}") else f"Workbench Skill ({slug})"
    )
    description_en = str(payload.get("description_en") or "").strip()[:_MAX_DESC_EN_LEN] or (
        f"Automated workflow '{name}' for {sys_label} ({len(steps)} steps)."
    )
    agent_description = str(payload.get("agent_description") or "").strip()[:_MAX_AGENT_DESC_LEN]
    if not agent_description:
        step_preview = "、".join(s["intent"][:20] for s in steps[:3])
        agent_description = (
            f"在「{sys_label}」中执行「{name}」：{description_zh}"
            f"（主要步骤：{step_preview}）。仅当用户在工作台或显式调用本技能执行该系统同类流程时触发。"
        )[:360]
    skill_md_body = str(payload.get("skill_md_body") or "").strip()[:_MAX_SKILL_MD_BODY_LEN]

    raw_trigger_policy = str(payload.get("trigger_policy") or "").strip().lower()
    if raw_trigger_policy in _VALID_TRIGGER_POLICIES:
        trigger_policy = raw_trigger_policy
    elif payload.get("enabled_for_chat") is False:
        trigger_policy = "manual_only"
    else:
        trigger_policy = "auto"

    enabled_for_chat = (
        bool(payload.get("enabled_for_chat"))
        if "enabled_for_chat" in payload and payload.get("enabled_for_chat") is not None
        else (trigger_policy == "auto")
    )
    raw_scope_policy = str(payload.get("scope_policy") or "").strip().lower()
    scope_policy = raw_scope_policy if raw_scope_policy in _VALID_SCOPE_POLICIES else "workbench_auto_main_explicit"

    # Build inside an isolated temp directory, validate, then atomically commit.
    tmp_dir = (root / f".tmp-{slug}-{uuid.uuid4().hex[:8]}").resolve()
    try:
        workflow_dir = tmp_dir / "workflow"
        scripts_dir = tmp_dir / "scripts"
        meta_dir = tmp_dir / "meta"
        workflow_dir.mkdir(parents=True, exist_ok=True)
        meta_dir.mkdir(parents=True, exist_ok=True)

        # Preserve previous rollback snapshots when overwriting an existing skill.
        if is_overwrite and skill_dir.is_dir():
            prev_steps = skill_dir / "workflow" / "steps.json"
            prev_loc = skill_dir / "meta" / "locators.json"
            if prev_steps.is_file():
                (workflow_dir / "steps.prev.json").write_bytes(prev_steps.read_bytes())
            if prev_loc.is_file():
                (meta_dir / "locators.prev.json").write_bytes(prev_loc.read_bytes())

        steps_doc = {"schema_version": 1, "steps": steps}
        steps_bytes = json.dumps(steps_doc, ensure_ascii=False, indent=2).encode("utf-8")
        (workflow_dir / "steps.json").write_bytes(steps_bytes)

        locators_bytes = json.dumps(locators, ensure_ascii=False, indent=2).encode("utf-8")
        (meta_dir / "locators.json").write_bytes(locators_bytes)

        has_transform = bool(export_config)
        transform_sha = ""
        if has_transform:
            scripts_dir.mkdir(parents=True, exist_ok=True)
            # Never accept arbitrary user-supplied transform_code over HTTP; generate deterministically from export_config.
            transform_src = _build_default_transform_py(export_config or {})
            t_bytes = transform_src.encode("utf-8")
            (scripts_dir / "transform.py").write_bytes(t_bytes)
            transform_sha = hashlib.sha256(t_bytes).hexdigest()

        now = _utc_now()
        manifest = {
            "schema_version": 2,
            "slug": slug,
            "name": name,
            "display_name_zh": name,
            "display_name_en": display_name_en,
            "description": description_zh,
            "description_zh": description_zh,
            "description_en": description_en,
            "agent_description": agent_description,
            "skill_md_body": skill_md_body,
            "source": "workbench-automation",
            "trigger_policy": trigger_policy,
            "scope_policy": scope_policy,
            "app_id": app_id,
            "app_name": app_name,
            "target_url": page_url,
            "allowed_origins": allowed_origins,
            "auth_redirect_origins": [
                _extract_origin(str(o)) for o in (payload.get("auth_redirect_origins") or []) if _extract_origin(str(o))
            ],
            "default_policy": "guided_auto",
            "params_schema": params_schema,
            "has_transform_script": has_transform,
            "enabled_for_chat": enabled_for_chat,
            "step_count": len(steps),
            "integrity": {
                "steps_sha256": hashlib.sha256(steps_bytes).hexdigest(),
                "locators_sha256": hashlib.sha256(locators_bytes).hexdigest(),
                "transform_sha256": transform_sha,
            },
            "created_at": now,
            "updated_at": now,
        }
        source_type = payload.get("source_type")
        # Structured host-created workflows retain the observation-only P5.0 path.
        # Imported bundles and UI traces need a separate review before reuse.
        if source_type is None and not has_transform and len(steps) == len(raw_steps):
            manifest["admission_version"] = 1
        if source_type in ("recording", "chat_trace"):
            manifest["source_type"] = source_type
        (meta_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        # Render human + AI readable SKILL.md and UI display metadata skill_display.md
        skill_md = _render_skill_md(
            slug=slug,
            name=name,
            description=description_zh,
            agent_description=agent_description,
            skill_md_body=skill_md_body,
            app_id=app_id,
            app_name=app_name,
            page_url=page_url,
            allowed_origins=allowed_origins,
            steps=steps,
            created_at=now,
            params_schema=params_schema,
            trigger_policy=trigger_policy,
            scope_policy=scope_policy,
        )
        (tmp_dir / "SKILL.md").write_text(skill_md, encoding="utf-8")

        display_md = _render_skill_display_md(
            display_name_zh=name,
            description_zh=description_zh,
            display_name_en=display_name_en,
            description_en=description_en,
        )
        (tmp_dir / "skill_display.md").write_text(display_md, encoding="utf-8")

        validation_errors = validate_automation_skill_bundle(tmp_dir, expected_slug=slug)
        if validation_errors:
            raise WorkbenchError(
                422,
                "SKILL_VALIDATION_FAILED",
                "技能包规范校验未通过：" + "；".join(validation_errors[:3]),
                detail={"errors": validation_errors},
            )

        _atomic_commit_skill_dir(tmp_dir, skill_dir, allow_overwrite=is_overwrite)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    return {
        "slug": slug,
        "manifest": manifest,
        "steps": steps,
        "locators": locators,
        "path": str(skill_dir),
    }


def load_compiled_skill(
    slug: str, *, skills_dir: Path | None = None, include_instructions: bool = True,
) -> dict[str, Any]:
    clean = str(slug or "").strip()
    if not clean or ".." in clean or "/" in clean or "\\" in clean:
        raise WorkbenchError(400, "INVALID_SKILL_SLUG", "技能标识不合法")
    root = (skills_dir if skills_dir is not None else get_agent_skills_dir()).resolve()
    skill_dir = (root / clean).resolve()
    if not skill_dir.is_relative_to(root) or not skill_dir.is_dir():
        raise WorkbenchError(404, "SKILL_NOT_FOUND", f"未找到自动化技能: {clean}")
    manifest_path = skill_dir / "meta" / "manifest.json"
    steps_path = skill_dir / "workflow" / "steps.json"
    locators_path = skill_dir / "meta" / "locators.json"
    if not manifest_path.is_file() or not steps_path.is_file():
        raise WorkbenchError(404, "SKILL_NOT_COMPILED", "该技能尚无可执行混合工作流定义")
    manifest = json.loads(manifest_path.read_bytes())
    steps_bytes = steps_path.read_bytes()
    locator_bytes = locators_path.read_bytes() if locators_path.is_file() else None
    steps_doc = json.loads(steps_bytes)
    locators = json.loads(locator_bytes) if locator_bytes is not None else {}
    integrity = manifest.get("integrity") if isinstance(manifest, dict) else None
    inputs_match = (
        isinstance(integrity, dict) and locator_bytes is not None
        and steps_doc.get("schema_version") == 1
        and integrity.get("steps_sha256") == hashlib.sha256(steps_bytes).hexdigest()
        and integrity.get("locators_sha256") == hashlib.sha256(locator_bytes).hexdigest()
        and all(path.resolve() == path for path in (manifest_path, locators_path, steps_path))
        and skill_dir == root / clean
    )
    skill_md_path = skill_dir / "SKILL.md"
    skill_md = skill_md_path.read_text(encoding="utf-8") if include_instructions and skill_md_path.is_file() else ""
    transform_path = skill_dir / "scripts" / "transform.py"
    return {
        "slug": clean,
        "skill_dir": str(skill_dir),
        "manifest": manifest,
        "inputs_match": inputs_match,
        "steps": steps_doc.get("steps", []),
        "locators": locators,
        "skill_md": skill_md,
        "transform_path": str(transform_path) if transform_path.is_file() else None,
    }


def list_compiled_skills(*, skills_dir: Path | None = None) -> list[dict[str, Any]]:
    root = (skills_dir if skills_dir is not None else get_agent_skills_dir()).resolve()
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        manifest_path = child / "meta" / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (isinstance(manifest, dict) and manifest.get("source") == "workbench-automation"
                    and manifest.get("slug") == child.name):
                out.append(manifest)
        except (OSError, ValueError):
            continue
    out.sort(key=lambda m: str(m.get("updated_at") or ""), reverse=True)
    return out


def apply_skill_locator_patch(
    slug: str,
    patch: dict[str, dict[str, Any]],
    *,
    skills_dir: Path | None = None,
) -> dict[str, Any]:
    """Apply user-approved locator patch while backing up previous locators for 1-click rollback."""
    loaded = load_compiled_skill(slug, skills_dir=skills_dir)
    skill_dir = Path(loaded["skill_dir"])
    locators_path = skill_dir / "meta" / "locators.json"
    backup_path = skill_dir / "meta" / "locators.prev.json"
    manifest_path = skill_dir / "meta" / "manifest.json"

    current = dict(loaded["locators"])
    backup_path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    for step_id, update in (patch or {}).items():
        if isinstance(update, dict):
            prev = current.get(step_id) if isinstance(current.get(step_id), dict) else {}
            current[step_id] = {**prev, **update}
    new_bytes = json.dumps(current, ensure_ascii=False, indent=2).encode("utf-8")
    locators_path.write_bytes(new_bytes)

    manifest = dict(loaded["manifest"])
    manifest.setdefault("integrity", {})["locators_sha256"] = hashlib.sha256(new_bytes).hexdigest()
    manifest["updated_at"] = _utc_now()
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"slug": slug, "locators": current, "backup_available": True}


def update_compiled_skill(
    slug: str,
    payload: dict[str, Any],
    *,
    skills_dir: Path | None = None,
) -> dict[str, Any]:
    """Update a compiled skill's metadata, steps, and/or locators with automatic backup for 1-click rollback."""
    loaded = load_compiled_skill(slug, skills_dir=skills_dir)
    skill_dir = Path(loaded["skill_dir"])
    manifest = dict(loaded["manifest"])
    steps: list[dict[str, Any]] = list(loaded["steps"])
    locators: dict[str, Any] = dict(loaded["locators"])

    if "name" in payload and payload.get("name") is not None:
        new_name = str(payload.get("name") or "").strip()[:_MAX_NAME_ZH_LEN]
        if not new_name:
            raise WorkbenchError(400, "INVALID_SKILL_NAME", "技能名称不能为空")
        manifest["name"] = new_name
        manifest["display_name_zh"] = new_name

    if "description" in payload and payload.get("description") is not None:
        new_desc = str(payload.get("description") or "").strip()[:_MAX_DESC_ZH_LEN]
        manifest["description"] = new_desc
        manifest["description_zh"] = new_desc

    if "agent_description" in payload and payload.get("agent_description") is not None:
        manifest["agent_description"] = str(payload.get("agent_description") or "").strip()[:_MAX_AGENT_DESC_LEN]

    if "skill_md_body" in payload and payload.get("skill_md_body") is not None:
        manifest["skill_md_body"] = str(payload.get("skill_md_body") or "").strip()[:_MAX_SKILL_MD_BODY_LEN]

    if "trigger_policy" in payload and str(payload.get("trigger_policy") or "").strip().lower() in _VALID_TRIGGER_POLICIES:
        tp = str(payload.get("trigger_policy")).strip().lower()
        manifest["trigger_policy"] = tp
        manifest["enabled_for_chat"] = tp == "auto"

    if "scope_policy" in payload and str(payload.get("scope_policy") or "").strip().lower() in _VALID_SCOPE_POLICIES:
        manifest["scope_policy"] = str(payload.get("scope_policy")).strip().lower()
    else:
        manifest.setdefault("scope_policy", "workbench_auto_main_explicit")

    if "enabled_for_chat" in payload and payload.get("enabled_for_chat") is not None:
        enabled_flag = bool(payload.get("enabled_for_chat"))
        manifest["enabled_for_chat"] = enabled_flag
        manifest["trigger_policy"] = "auto" if enabled_flag else "manual_only"

    backup_written = False
    raw_steps = payload.get("steps")
    if isinstance(raw_steps, list):
        if not raw_steps:
            raise WorkbenchError(400, "EMPTY_STEPS", "技能至少需要 1 个有效步骤")
        new_steps, new_locators = _normalize_steps_and_locators(raw_steps)
        if not new_steps:
            raise WorkbenchError(400, "EMPTY_STEPS", "过滤敏感字段后无可用步骤")
        # Backup previous steps + locators for 1-click rollback.
        (skill_dir / "workflow" / "steps.prev.json").write_text(
            json.dumps({"schema_version": 1, "steps": steps}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (skill_dir / "meta" / "locators.prev.json").write_text(
            json.dumps(locators, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        backup_written = True
        steps = new_steps
        locators = new_locators

    raw_patch = payload.get("locators_patch")
    if isinstance(raw_patch, dict) and raw_patch:
        if not backup_written:
            (skill_dir / "meta" / "locators.prev.json").write_text(
                json.dumps(locators, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            backup_written = True
        for step_id, update in raw_patch.items():
            if isinstance(update, dict):
                prev = locators.get(step_id) if isinstance(locators.get(step_id), dict) else {}
                locators[step_id] = {**prev, **update}

    steps_bytes = json.dumps({"schema_version": 1, "steps": steps}, ensure_ascii=False, indent=2).encode("utf-8")
    (skill_dir / "workflow" / "steps.json").write_bytes(steps_bytes)

    locators_bytes = json.dumps(locators, ensure_ascii=False, indent=2).encode("utf-8")
    (skill_dir / "meta" / "locators.json").write_bytes(locators_bytes)

    manifest["step_count"] = len(steps)
    manifest.setdefault("integrity", {})["steps_sha256"] = hashlib.sha256(steps_bytes).hexdigest()
    manifest["integrity"]["locators_sha256"] = hashlib.sha256(locators_bytes).hexdigest()
    manifest["updated_at"] = _utc_now()
    (skill_dir / "meta" / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    skill_md = _render_skill_md(
        slug=slug,
        name=str(manifest.get("name") or slug),
        description=str(manifest.get("description") or ""),
        agent_description=str(manifest.get("agent_description") or ""),
        skill_md_body=str(manifest.get("skill_md_body") or ""),
        app_id=str(manifest.get("app_id") or ""),
        app_name=str(manifest.get("app_name") or ""),
        page_url=str(manifest.get("target_url") or ""),
        allowed_origins=list(manifest.get("allowed_origins") or []),
        steps=steps,
        created_at=str(manifest.get("created_at") or manifest["updated_at"]),
        params_schema=list(manifest.get("params_schema") or []),
        trigger_policy=str(manifest.get("trigger_policy") or ("auto" if manifest.get("enabled_for_chat", True) else "manual_only")),
        scope_policy=str(manifest.get("scope_policy") or "workbench_auto_main_explicit"),
    )
    (skill_dir / "SKILL.md").write_text(skill_md, encoding="utf-8")
    display_md = _render_skill_display_md(
        display_name_zh=str(manifest.get("display_name_zh") or manifest.get("name") or slug),
        description_zh=str(manifest.get("description_zh") or manifest.get("description") or f"工作台自动化技能 {slug}"),
        display_name_en=str(manifest.get("display_name_en") or f"Workbench Skill ({slug})"),
        description_en=str(manifest.get("description_en") or f"Automated workflow for {manifest.get('app_name') or 'workbench'}."),
    )
    (skill_dir / "skill_display.md").write_text(display_md, encoding="utf-8")

    return {
        "slug": slug,
        "manifest": manifest,
        "steps": steps,
        "locators": locators,
        "backup_available": backup_written,
    }


def delete_compiled_skill(slug: str, *, skills_dir: Path | None = None) -> dict[str, Any]:
    """Safely delete a compiled workbench-automation skill directory."""
    loaded = load_compiled_skill(slug, skills_dir=skills_dir)
    manifest = loaded["manifest"]
    if manifest.get("source") != "workbench-automation":
        raise WorkbenchError(403, "SKILL_DELETE_FORBIDDEN", "仅允许删除工作台沉淀的自动化技能")
    root = (skills_dir if skills_dir is not None else get_agent_skills_dir()).resolve()
    skill_dir = Path(loaded["skill_dir"]).resolve()
    if not skill_dir.is_relative_to(root) or skill_dir == root:
        raise WorkbenchError(400, "INVALID_SKILL_SLUG", "技能路径非法")
    shutil.rmtree(skill_dir)
    return {"slug": slug, "deleted": True}


def rollback_skill_locators(slug: str, *, skills_dir: Path | None = None) -> dict[str, Any]:
    """Restore previous locators (and previous steps if backed up) snapshot."""
    loaded = load_compiled_skill(slug, skills_dir=skills_dir)
    skill_dir = Path(loaded["skill_dir"])
    backup_path = skill_dir / "meta" / "locators.prev.json"
    steps_backup_path = skill_dir / "workflow" / "steps.prev.json"
    if not backup_path.is_file() and not steps_backup_path.is_file():
        raise WorkbenchError(404, "NO_BACKUP_AVAILABLE", "该技能暂无可回滚的历史快照")

    manifest = dict(loaded["manifest"])
    restored_locators = dict(loaded["locators"])
    restored_steps = list(loaded["steps"])

    if backup_path.is_file():
        prev_bytes = backup_path.read_bytes()
        (skill_dir / "meta" / "locators.json").write_bytes(prev_bytes)
        manifest.setdefault("integrity", {})["locators_sha256"] = hashlib.sha256(prev_bytes).hexdigest()
        restored_locators = json.loads(prev_bytes.decode("utf-8"))

    if steps_backup_path.is_file():
        prev_steps_bytes = steps_backup_path.read_bytes()
        (skill_dir / "workflow" / "steps.json").write_bytes(prev_steps_bytes)
        manifest.setdefault("integrity", {})["steps_sha256"] = hashlib.sha256(prev_steps_bytes).hexdigest()
        parsed_steps_doc = json.loads(prev_steps_bytes.decode("utf-8"))
        restored_steps = parsed_steps_doc.get("steps", []) if isinstance(parsed_steps_doc, dict) else restored_steps
        manifest["step_count"] = len(restored_steps)

    manifest["updated_at"] = _utc_now()
    (skill_dir / "meta" / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    skill_md = _render_skill_md(
        slug=slug,
        name=str(manifest.get("name") or slug),
        description=str(manifest.get("description") or ""),
        agent_description=str(manifest.get("agent_description") or ""),
        skill_md_body=str(manifest.get("skill_md_body") or ""),
        app_id=str(manifest.get("app_id") or ""),
        app_name=str(manifest.get("app_name") or ""),
        page_url=str(manifest.get("target_url") or ""),
        allowed_origins=list(manifest.get("allowed_origins") or []),
        steps=restored_steps,
        created_at=str(manifest.get("created_at") or manifest["updated_at"]),
        params_schema=list(manifest.get("params_schema") or []),
        trigger_policy=str(manifest.get("trigger_policy") or ("auto" if manifest.get("enabled_for_chat", True) else "manual_only")),
        scope_policy=str(manifest.get("scope_policy") or "workbench_auto_main_explicit"),
    )
    (skill_dir / "SKILL.md").write_text(skill_md, encoding="utf-8")
    display_md = _render_skill_display_md(
        display_name_zh=str(manifest.get("display_name_zh") or manifest.get("name") or slug),
        description_zh=str(manifest.get("description_zh") or manifest.get("description") or f"工作台自动化技能 {slug}"),
        display_name_en=str(manifest.get("display_name_en") or f"Workbench Skill ({slug})"),
        description_en=str(manifest.get("description_en") or f"Automated workflow for {manifest.get('app_name') or 'workbench'}."),
    )
    (skill_dir / "skill_display.md").write_text(display_md, encoding="utf-8")
    return {"slug": slug, "restored": True, "locators": restored_locators, "steps": restored_steps, "manifest": manifest}
