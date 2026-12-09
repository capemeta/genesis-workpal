"""Export a sanitized Workbench skill blueprint for deep co-authoring in Task Space `skill-creator`."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any
import uuid

from jiuwenswarm.genesis_automation.compiler import _normalize_steps_and_locators
from jiuwenswarm.genesis_automation.validator import ALLOWED_STEP_PRIMITIVES, normalize_step_primitive
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_SECRET_RE = re.compile(r"(password|passwd|pwd|secret|token|cookie|pin|cvv|passcode|密码|口令)", re.IGNORECASE)


def _redact_text(text: str, max_len: int = 2000) -> str:
    cleaned = str(text or "").strip()[:max_len]
    if _SECRET_RE.search(cleaned):
        return re.sub(
            r"((?:password|passwd|pwd|secret|token|cookie|pin|cvv|passcode|密码|口令)\s*[:=：]\s*)([^\s,;，；]+)",
            r"\1[REDACTED]",
            cleaned,
            flags=re.IGNORECASE,
        )
    return cleaned


def prepare_skill_creator_handoff(
    payload: dict[str, Any],
    *,
    base_dir: Path,
) -> dict[str, Any]:
    """Write a self-contained blueprint + preserved execution layer for Task Space `skill-creator`."""
    raw_steps = payload.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise WorkbenchError(400, "EMPTY_STEPS", "至少需要 1 个有效执行步骤才能移交 Skill Creator")

    sanitized_raw_steps: list[dict[str, Any]] = []
    for item in raw_steps:
        if not isinstance(item, dict):
            continue
        norm_op = normalize_step_primitive(item.get("op") or item.get("type") or item.get("kind") or "click")
        if norm_op not in ALLOWED_STEP_PRIMITIVES:
            continue
        sanitized_raw_steps.append({**item, "op": norm_op})

    if not sanitized_raw_steps:
        raise WorkbenchError(400, "EMPTY_STEPS", "过滤不支持的原语后无可用执行步骤")

    steps, locators = _normalize_steps_and_locators(sanitized_raw_steps)
    if not steps:
        raise WorkbenchError(400, "EMPTY_STEPS", "过滤敏感字段后无可用步骤")

    app_id = str(payload.get("app_id") or "").strip()[:80]
    app_name = str(payload.get("app_name") or "").strip()[:64] or "工作台业务系统"
    page_url = str(payload.get("page_url") or "").strip()[:1024]
    page_title = str(payload.get("page_title") or "").strip()[:160]
    source_type = str(payload.get("source_type") or "chat_trace").strip().lower()
    if source_type not in {"chat_trace", "recording"}:
        source_type = "chat_trace"

    name_zh = _redact_text(str(payload.get("display_name_zh") or payload.get("name") or ""), 64)
    desc_zh = _redact_text(str(payload.get("description_zh") or payload.get("description") or ""), 1000)
    name_en = _redact_text(str(payload.get("display_name_en") or ""), 80)
    desc_en = _redact_text(str(payload.get("description_en") or ""), 600)
    agent_desc = _redact_text(str(payload.get("agent_description") or ""), 1000)
    skill_md_body = _redact_text(str(payload.get("skill_md_body") or ""), 6000)
    user_intent = _redact_text(str(payload.get("user_intent") or ""), 1200)
    assistant_summary = _redact_text(str(payload.get("assistant_summary") or ""), 2000)
    artifact_summary = _redact_text(str(payload.get("artifact_summary") or ""), 1200)
    custom_instruction = _redact_text(str(payload.get("custom_instruction") or ""), 1000)
    trigger_policy = (
        "manual_only"
        if str(payload.get("trigger_policy") or "").strip().lower() == "manual_only"
        else "auto"
    )
    params_schema = payload.get("params_schema") if isinstance(payload.get("params_schema"), list) else []
    export_config = payload.get("export_config") if isinstance(payload.get("export_config"), dict) else None

    handoff_id = f"wb_sc_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
    handoff_root = (Path(base_dir).resolve() / "skill_creator_handoffs").resolve()
    handoff_dir = (handoff_root / handoff_id).resolve()
    if not handoff_dir.is_relative_to(handoff_root):
        raise WorkbenchError(400, "INVALID_HANDOFF_PATH", "移交目录路径非法")
    handoff_dir.mkdir(parents=True, exist_ok=True)

    execution_layer = {
        "schema_version": 1,
        "handoff_id": handoff_id,
        "source_type": source_type,
        "app_id": app_id,
        "app_name": app_name,
        "page_title": page_title,
        "page_url": page_url,
        "trigger_policy": trigger_policy,
        "scope_policy": "workbench_auto_main_explicit",
        "params_schema": params_schema,
        "export_config": export_config,
        "steps": steps,
        "locators": locators,
    }
    exec_path = handoff_dir / "execution_layer.json"
    exec_path.write_text(json.dumps(execution_layer, ensure_ascii=False, indent=2), encoding="utf-8")

    step_md_lines = [
        f"{idx}. [`{s['op']}`] {s['intent']}" + ("（高危人工确认点）" if s.get("high_risk") else "")
        for idx, s in enumerate(steps, start=1)
    ]
    param_md_lines = (
        [
            f"- `{p.get('name')}`（{p.get('label') or p.get('name')}）：默认值 `{p.get('default') or '-'}`"
            for p in params_schema
            if isinstance(p, dict) and p.get("name")
        ]
        if params_schema
        else ["- 暂无预设动态参数，可按业务复用需要补充。"]
    )
    blueprint_lines = [
        f"# 工作台技能深度打磨蓝图：{name_zh or f'{app_name}业务自动化技能'}",
        "",
        "## 来源与上下文",
        f"- 目标业务系统：{app_name} (`{app_id or 'workbench'}`)",
        f"- 来源类型：{'操作录制' if source_type == 'recording' else 'AI 协同轨迹'}",
        f"- 页面标题：{page_title or '-'}",
        f"- 页面地址：{page_url or '-'}",
        f"- 触发策略：`{trigger_policy}`",
        "",
        "## 用户原始业务意图",
        user_intent or "（未提供，请结合下方执行步骤分析）",
        "",
    ]
    if assistant_summary:
        blueprint_lines.extend(["## 本轮协同摘要", assistant_summary, ""])
    if artifact_summary:
        blueprint_lines.extend(["## 产出物与数据口径摘要", artifact_summary, ""])
    if custom_instruction:
        blueprint_lines.extend(["## 用户补充打磨要求", custom_instruction, ""])

    blueprint_lines.extend(
        [
            "## 当前草稿字段（可在 Skill Creator 中全面重构升级）",
            f"- 中文名称：{name_zh or '（待拟定）'}",
            f"- 适用场景：{desc_zh or '（待补充）'}",
            f"- 英文名称：{name_en or '（待拟定）'}",
            f"- 英文说明：{desc_en or '（待补充）'}",
            f"- 大模型触发描述：{agent_desc or '（待撰写）'}",
            "",
        ],
    )
    if skill_md_body:
        blueprint_lines.extend(["## 当前 SKILL.md 正文草稿", skill_md_body, ""])

    blueprint_lines.extend(
        [
            "## 识别到的动态参数",
            *param_md_lines,
            "",
            "## 已保真的确定性执行步骤（完整定位器见同目录 `execution_layer.json`）",
            *step_md_lines,
            "",
            "## 给 Skill Creator 的协作约束",
            "1. 本技能为**单体工作台自动化技能**（非多角色团队编排，也无需走网页爬取/视频抽帧流程），请由 `skill-creator` 统一入口路由至 `skill-creator-normal` 处理，直接基于本地导出的蓝图与执行层文件创建，不要爬取页面 URL。",
            "2. 请严格遵循 `skill-creator` 规范打磨高质量 `SKILL.md` 与 `skill_display.md`（明确触发正反例、动态参数、业务口径与异常处理）。",
            "3. 请完整保留 `execution_layer.json` 中的受控步骤原语与 5 维定位器资产（`workflow/steps.json`、`meta/locators.json`），不要丢失定位精度。",
            "4. 完成后请按标准校验、打包并通过 `send_file_to_user` 交付给用户确认保存。",
        ],
    )

    blueprint_path = handoff_dir / "blueprint.md"
    blueprint_path.write_text("\n".join(blueprint_lines), encoding="utf-8")

    display_title = name_zh or f"「{app_name}」自动化流程"
    prompt_parts = [
        f"请帮我基于工作台刚沉淀的「{display_title}」（单体工作台自动化技能，共 {len(steps)} 个执行步骤，目标系统：{app_name}），",
        "通过 `skill-creator` 路由到单体创建器（`skill-creator-normal`，无需爬取网页链接，直接读取以下本地蓝图文件），",
        "深度打磨为一个高质量、可长期复用的标准技能包。",
        f"\n\n本地蓝图与保真执行层文件：\n- 蓝图说明：`{blueprint_path}`\n- 执行步骤与定位器：`{exec_path}`",
    ]
    if custom_instruction:
        prompt_parts.append(f"\n\n重点打磨要求：{custom_instruction}")
    prompt_parts.append(
        "\n\n请在保留底层步骤与定位器精度的前提下，完善技能名称、触发边界（含正反例）、动态参数、异常处理和 SKILL.md / skill_display.md，完成后校验并打包通过文件卡片交付给我确认保存。",
    )

    return {
        "handoff_id": handoff_id,
        "handoff_dir": str(handoff_dir),
        "blueprint_path": str(blueprint_path),
        "execution_layer_path": str(exec_path),
        "step_count": len(steps),
        "prompt_text": "".join(prompt_parts),
    }
