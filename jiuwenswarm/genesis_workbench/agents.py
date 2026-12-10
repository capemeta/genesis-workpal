"""Unified read-only agent catalog aggregating WorkPal Experts, Expert Groups, and Digital Employees."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from jiuwenswarm.common.paths import get_agent_skills_dir
from jiuwenswarm.genesis_library.colleague_scanner import list_colleagues

logger = logging.getLogger(__name__)

DEFAULT_AGENT_ID = "default-general"
DEFAULT_BROWSER_AUTOMATION_SKILL_ID = "workbench-browser-automation"
_MAX_PROMPT_CHARS = 3000
_MAX_SKILL_BODY_CHARS = 1800
_MAX_TOTAL_SKILL_CHARS = 6500
_DEFAULT_PROFILE_PATH = Path(__file__).resolve().parent / "profiles" / "default_workbench_agent.yaml"
DEFAULT_WORKBENCH_TOOL_ALLOWLIST: tuple[str, ...] = (
    "inspect_page",
    "click",
    "navigate",
    "fill",
    "scroll",
    "switch_tab",
    "go_back",
    "wait",
    "list_apis",
    "read_api_data",
    "fetch_paginated",
    "export_excel",
    "capture_screenshot",
    "read_attachment",
)
_ALLOWED_WORKBENCH_TOOLS = frozenset(DEFAULT_WORKBENCH_TOOL_ALLOWLIST)


@dataclass
class WorkbenchAgentOption:
    """Normalized agent descriptor displayed in Workbench AI Assistant selector."""

    agent_id: str
    name: str
    kind: str  # default | expert | group | colleague
    description: str = ""
    category: str = ""
    skills: list[str] = field(default_factory=list)
    knowledge_bases: list[str] = field(default_factory=list)
    mcps: list[str] = field(default_factory=list)
    tool_allowlist: list[str] = field(default_factory=lambda: list(DEFAULT_WORKBENCH_TOOL_ALLOWLIST))
    allowed_origins: list[str] = field(default_factory=list)
    bound_app_ids: list[str] = field(default_factory=list)
    default_exec_mode: str | None = None
    template_library_path: str = ""
    avatar_hue: int | None = None
    enabled: bool = True
    system_prompt: str = ""
    loaded_skill_instructions: str = ""
    loaded_skill_names: list[str] = field(default_factory=list)
    suggested_prompts: list[str] = field(default_factory=list)
    source: str = "builtin"
    editable: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "kind": self.kind,
            "description": self.description,
            "category": self.category,
            "skills": list(self.skills),
            "knowledge_bases": list(self.knowledge_bases),
            "mcps": list(self.mcps),
            "tool_allowlist": list(self.tool_allowlist),
            "allowed_origins": list(self.allowed_origins),
            "bound_app_ids": list(self.bound_app_ids),
            "default_exec_mode": self.default_exec_mode,
            "template_library_path": self.template_library_path,
            "loaded_skill_names": list(self.loaded_skill_names),
            "suggested_prompts": list(self.suggested_prompts),
            "source": self.source,
            "editable": self.editable,
            "avatar_hue": self.avatar_hue,
            "enabled": self.enabled,
            "has_persona": bool(self.system_prompt.strip()),
        }


def _safe_read_text(path: Path, max_chars: int = _MAX_PROMPT_CHARS) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()[:max_chars]
    except OSError:
        return ""


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _resolve_localized_text(raw: Any, prefer: str = "zh") -> str:
    """Resolve a plain string or localized {zh, en} dict into clean display text."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, dict):
        for key in (prefer, "zh", "en"):
            candidate = raw.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        for value in raw.values():
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    return str(raw).strip()


def _extract_string_list(raw: Any, limit: int = 12) -> list[str]:
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        val = ""
        if isinstance(item, dict):
            dir_val = item.get("dir")
            connector_val = item.get("connector")
            if isinstance(dir_val, str) and dir_val.strip():
                val = Path(dir_val.strip()).name
            elif isinstance(connector_val, str) and connector_val.strip():
                val = connector_val.strip()
            else:
                val = _resolve_localized_text(
                    item.get("name") or item.get("slug") or item.get("id") or item,
                )
        else:
            val = _resolve_localized_text(item)
        if val and val not in seen:
            seen.add(val)
            result.append(val)
            if len(result) >= limit:
                break
    return result


def _extract_suggested_prompts(raw: Any, limit: int = 6) -> list[str]:
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = _resolve_localized_text(item)[:120]
        if text and text not in seen:
            seen.add(text)
            result.append(text)
            if len(result) >= limit:
                break
    return result


def _load_package_prompt(pkg_dir: Path) -> str:
    persona_dir = pkg_dir / "persona"
    if persona_dir.is_dir():
        for entry in sorted(persona_dir.iterdir(), key=lambda p: p.name):
            if entry.is_file() and entry.suffix.lower() == ".md":
                text = _safe_read_text(entry)
                if text:
                    return text
    for candidate in ("PROMPT.md", "AGENT.md", "SOUL.md", "instructions.md", "README.md"):
        text = _safe_read_text(pkg_dir / candidate)
        if text:
            return text
    return ""


def ensure_default_workbench_browser_skill(skills_dir: Path | None = None) -> str:
    """Ensure the default workbench browser automation SKILL.md exists (never overwrites user edits)."""
    root = (skills_dir if skills_dir is not None else get_agent_skills_dir()).resolve()
    skill_dir = root / DEFAULT_BROWSER_AUTOMATION_SKILL_ID
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        try:
            skill_dir.mkdir(parents=True, exist_ok=True)
            skill_md.write_text(
                "---\n"
                f"name: {DEFAULT_BROWSER_AUTOMATION_SKILL_ID}\n"
                "display_name: 工作台浏览器协同自动化\n"
                "description: 工作台内置浏览器协同与页面自动化能力：支持无侵入阅读页面、多步点击导航、接口分页抓数、合规审查与表单智能预填，遇高危提交自动暂停交由人工确认。\n"
                "source: workbench-builtin\n"
                "---\n\n"
                "# 工作台浏览器协同自动化\n\n"
                "本技能为工作台通用助手与专属专家提供默认浏览器协同规范（可在专家配置中自由移除或补充其他技能）：\n\n"
                "1. **多维感知与自适应路由（通吃老旧 JSP 与现代 SPA）**：\n"
                "   - 先用 `workbench_inspect_page` 侦察同源 `iframe`、可见表格、分页形态与已捕获同源列表接口，结合 `browser_snapshot` 定位交互控件。\n"
                "   - 菜单与筛选操作优先 `browser_click`；若目标在同源 `iframe` 内，使用 `workbench_inspect_page(frame_id=...)` 与 `workbench_frame_click`；遇视觉/Canvas/难定位页面时用 `workbench_visual_inspect` 辅助观察。\n"
                "2. **四通道统一入库 `ds_*` 数据集**：\n"
                "   - **接口优先**：命中同源只读列表 API（含 `reqId`、`totalCount`）时，优先调用 `workbench_capture_api_dataset(fetch_all_pages=true)` 一次性全量采集并核对总数。\n"
                "   - **DOM 表格批采**：传统 JSP/服务端渲染或无标准 JSON 接口时，调用 `workbench_capture_visible_table(collect_all_pages=true)`（可指定 `frame_id`）自动翻页采集，或逐页保存后 `workbench_combine_datasets(verify_pagination=true)` 合并核验。\n"
                "   - **导出文件 / 视觉兜底**：系统导出表格走 `workbench_import_downloaded_file`；无标准 DOM/接口的视觉画面走 `workbench_visual_inspect(mode='extract_records')` 并如实标注口径。\n"
                "3. **分级确定性分析、智能图表与报告交付**：\n"
                "   - **L0 探索**：查看字段结构（含嵌套点号路径 `a.b.c` 与 SQL 列名 `a__b__c`）或 ≤20 行小表，用 `workbench_inspect_dataset`。\n"
                "   - **L1 快捷统计**：单表分组/时间统计（原生支持点号嵌套路径与 `value_labels` 编码翻译），优先 `workbench_analyze_dataset`。\n"
                "   - **L2 复杂计算**：多表 `JOIN` 字典表、条件过滤、去重或交叉统计，直接用 `workbench_query_datasets`（临时纯内存只读 SQLite，算完即释）一条 SQL 产出目标 `ds_*`。\n"
                "   - **统一图表与报告**：基于 L1/L2 汇总数据集调用 `workbench_render_chart(chart_type='auto')` 展示侧栏图表；需带统计图表的 Word 报告时一次性调用 `workbench_generate_word_report` 内嵌高清图表与明细表。**严禁调用 `workbench_export_excel` 做中间数据展平**，仅在用户明确要求 Excel 时导出。\n"
                "4. **禁止空转与高危人工护栏**：已保存的数据集直接复用，不重复抓数；绝不读写密码/口令字段；涉及提交、审批通过、付款或删除等不可逆操作必须交由用户复核确认。\n",
                encoding="utf-8",
            )
        except OSError as exc:
            logger.debug("[genesis_workbench] Could not ensure default browser automation skill: %s", exc)
    return DEFAULT_BROWSER_AUTOMATION_SKILL_ID


def _scan_installed_packages(
    package_type: str,
    kind: str,
    roots_override: tuple[Path, Path, Path] | None = None,
) -> list[WorkbenchAgentOption]:
    """Read installed expert or expert_group packages without mutating anything."""
    try:
        if roots_override is not None:
            marketplace_path, local_root, built_in_root = roots_override
        else:
            from jiuwenswarm.server.runtime.extension_package_manager import expert_package_roots

            marketplace_path, local_root, built_in_root = expert_package_roots(package_type)
    except Exception as exc:
        logger.debug("[genesis_workbench] Cannot resolve roots for %s: %s", package_type, exc)
        return []

    marketplace = _read_json_dict(marketplace_path)
    plugins = marketplace.get("plugins")
    if not isinstance(plugins, list):
        plugins = []

    options: list[WorkbenchAgentOption] = []
    seen: set[str] = set()
    for entry in plugins:
        if not isinstance(entry, dict) or not entry.get("installed"):
            continue
        pkg_id = str(entry.get("id") or "").strip()
        if not pkg_id or pkg_id in seen or "/" in pkg_id or "\\" in pkg_id or ".." in pkg_id:
            continue
        pkg_dir = local_root / pkg_id
        from_local = pkg_dir.is_dir()
        if not from_local:
            pkg_dir = built_in_root / pkg_id
        if not pkg_dir.is_dir():
            continue
        seen.add(pkg_id)

        manifest = _read_json_dict(pkg_dir / "manifest.json")
        name = (
            _resolve_localized_text(manifest.get("display_name"))
            or _resolve_localized_text(manifest.get("title"))
            or _resolve_localized_text(manifest.get("name"))
            or _resolve_localized_text(entry.get("name"))
            or pkg_id
        )
        description = (
            _resolve_localized_text(manifest.get("display_description"))
            or _resolve_localized_text(manifest.get("description"))
            or _resolve_localized_text(entry.get("description"))
        )
        category = (
            _resolve_localized_text(manifest.get("category"))
            or _resolve_localized_text(entry.get("category"))
        )
        skills = _extract_string_list(manifest.get("skills") or manifest.get("recommended_skills"))
        mcps = _extract_string_list(manifest.get("mcps") or manifest.get("mcp_servers"))
        kbs = _extract_string_list(manifest.get("knowledge_bases") or manifest.get("kb_ids"))
        suggested_prompts = _extract_suggested_prompts(
            manifest.get("quick_inputs") or manifest.get("suggested_prompts"),
        )
        tool_allowlist = _sanitize_tool_allowlist(manifest.get("tool_allowlist"))
        wb_auto = manifest.get("workbench_automation")
        wb_auto = wb_auto if isinstance(wb_auto, dict) else {}
        allowed_origins = _sanitize_allowed_origins(wb_auto.get("allowed_origins"))
        bound_app_ids = _extract_string_list(wb_auto.get("bound_app_ids"))
        raw_exec_mode = str(wb_auto.get("default_exec_mode") or "").strip().lower()
        default_exec_mode = raw_exec_mode if raw_exec_mode in {"read_only", "guided_auto"} else None
        template_library_path = str(wb_auto.get("template_library_path") or "").strip()[:240]
        prompt = _load_package_prompt(pkg_dir)
        raw_source = str(entry.get("source") or "").strip().lower()
        resolved_source = raw_source or ("local" if from_local else "builtin")
        is_editable = (
            kind == "expert"
            and from_local
            and resolved_source == "local"
            and manifest.get("package_type") == "agent_template"
        )

        options.append(
            WorkbenchAgentOption(
                agent_id=f"{kind}:{pkg_id}",
                name=name or pkg_id,
                kind=kind,
                description=description[:240],
                category=category[:40],
                skills=skills,
                knowledge_bases=kbs,
                mcps=mcps,
                tool_allowlist=tool_allowlist,
                allowed_origins=allowed_origins,
                bound_app_ids=bound_app_ids,
                default_exec_mode=default_exec_mode,
                template_library_path=template_library_path,
                suggested_prompts=suggested_prompts,
                source=resolved_source,
                editable=is_editable,
                enabled=True,
                system_prompt=prompt,
            ),
        )

    options.sort(key=lambda item: item.name.lower())
    return options


def _scan_colleagues(jm_dir: Path | None = None) -> list[WorkbenchAgentOption]:
    """Read active Digital Employees (JiuwenMate) via existing read-only scanner."""
    try:
        payload = list_colleagues(jm_dir=jm_dir)
    except Exception as exc:
        logger.debug("[genesis_workbench] Failed to list digital employees: %s", exc)
        return []

    raw_list = payload.get("colleagues") if isinstance(payload, dict) else None
    if not isinstance(raw_list, list):
        return []

    options: list[WorkbenchAgentOption] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip()
        if not cid:
            continue
        name = str(item.get("name") or cid).strip()
        ws_raw = str(item.get("workspace_dir") or "").strip()
        prompt = ""
        if ws_raw:
            ws_dir = Path(ws_raw)
            parts: list[str] = []
            for fname in ("SOUL.md", "IDENTITY.md", "AGENT.md"):
                txt = _safe_read_text(ws_dir / fname, max_chars=1200)
                if txt:
                    parts.append(txt)
            prompt = "\n\n".join(parts)[:_MAX_PROMPT_CHARS]

        options.append(
            WorkbenchAgentOption(
                agent_id=f"colleague:{cid}",
                name=name,
                kind="colleague",
                description=str(item.get("description") or "").strip()[:240],
                category=str(item.get("category") or "digital_employee").strip()[:40],
                avatar_hue=item.get("avatar_hue") if isinstance(item.get("avatar_hue"), int) else None,
                enabled=bool(item.get("enabled", True)),
                system_prompt=prompt,
            ),
        )
    return options


def _sanitize_allowed_origins(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    origins: list[str] = []
    for item in raw[:20]:
        parsed = urlparse(str(item or "").strip())
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            ori = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
            if ori not in origins:
                origins.append(ori)
    return origins


def _sanitize_tool_allowlist(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not raw:
        return list(DEFAULT_WORKBENCH_TOOL_ALLOWLIST)
    cleaned: list[str] = []
    for item in raw:
        name = str(item or "").strip().lower()
        if name in _ALLOWED_WORKBENCH_TOOLS and name not in cleaned:
            cleaned.append(name)
    return cleaned or list(DEFAULT_WORKBENCH_TOOL_ALLOWLIST)


def default_workbench_agent(profile_path: Path | None = None) -> WorkbenchAgentOption:
    target_path = profile_path if profile_path is not None else _DEFAULT_PROFILE_PATH
    if target_path.is_file():
        try:
            raw = yaml.safe_load(target_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return WorkbenchAgentOption(
                    agent_id=str(raw.get("agent_id") or DEFAULT_AGENT_ID).strip() or DEFAULT_AGENT_ID,
                    name=str(raw.get("name") or "通用 AI 助手 · WorkPal").strip(),
                    kind="default",
                    description=str(raw.get("description") or "").strip()[:240],
                    category=str(raw.get("category") or "general").strip()[:40],
                    skills=_extract_string_list(raw.get("skills"), limit=30),
                    tool_allowlist=_sanitize_tool_allowlist(raw.get("tool_allowlist")),
                    default_exec_mode=(
                        str(raw.get("default_exec_mode") or "").strip().lower()
                        if str(raw.get("default_exec_mode") or "").strip().lower() in {"read_only", "guided_auto"}
                        else None
                    ),
                    enabled=True,
                    system_prompt=str(raw.get("system_prompt") or "").strip()[:_MAX_PROMPT_CHARS],
                )
        except Exception as exc:
            logger.debug("[genesis_workbench] Failed to load default agent profile YAML: %s", exc)

    return WorkbenchAgentOption(
        agent_id=DEFAULT_AGENT_ID,
        name="通用 AI 助手 · WorkPal",
        kind="default",
        description="支持无侵入读取页面、多步点击导航、跨标签页协同取数、合规风险审核与表单自动预填。",
        category="general",
        skills=["网页导航与信息统计", "表单解析与智能预填", "风险条款审查"],
        tool_allowlist=list(DEFAULT_WORKBENCH_TOOL_ALLOWLIST),
        enabled=True,
        system_prompt=(
            "你是启元 AI WorkPal 个人工作台的内置通用 AI 助手。"
            "你擅长在不侵入第三方业务系统源码的前提下，阅读当前页面正文、可交互元素与表单字段，"
            "在协同操作模式下自主完成点击导航、统计查询与表单预填，遇到高危提交必须交由人工复核。"
        ),
    )


def get_default_workbench_skill_ids(profile_path: Path | None = None) -> list[str]:
    """Return declarative default skill directory IDs from default_workbench_agent.yaml."""
    agent = default_workbench_agent(profile_path=profile_path)
    result: list[str] = []
    for raw in [DEFAULT_BROWSER_AUTOMATION_SKILL_ID, *agent.skills]:
        item = str(raw or "").strip()
        if item and item not in result:
            result.append(item)
    return result


def hydrate_agent_skills(
    agent: WorkbenchAgentOption,
    *,
    app_name: str = "",
    page_url: str = "",
    explicit_skill_slug: str = "",
    skills_dir: Path | None = None,
) -> WorkbenchAgentOption:
    """Load matching SKILL.md bodies declared by the agent or matched to the active workbench app."""
    root = (skills_dir if skills_dir is not None else get_agent_skills_dir()).resolve()
    if not root.is_dir():
        return agent

    declared_lower = {s.strip().lower() for s in agent.skills if s.strip()}
    explicit_lower = str(explicit_skill_slug or "").strip().lower()
    app_lower = str(app_name or "").strip().lower()
    host_lower = (urlparse(str(page_url or "")).hostname or "").strip().lower()

    matched_blocks: list[str] = []
    matched_names: list[str] = []
    total_chars = 0

    def _skill_priority(path: Path) -> tuple[int, str]:
        name_l = path.name.lower()
        if explicit_lower and name_l == explicit_lower:
            return (-1, name_l)
        if name_l == DEFAULT_BROWSER_AUTOMATION_SKILL_ID:
            return (0, name_l)
        if name_l.startswith("wb-"):
            return (1, name_l)
        if name_l == "workswarm-builtin":
            return (2, name_l)
        return (3, name_l)

    for child in sorted(root.iterdir(), key=_skill_priority):
        if not child.is_dir() or child.name.startswith("."):
            continue
        skill_md = child / "SKILL.md"
        if not skill_md.is_file():
            continue
        try:
            raw = skill_md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        meta: dict[str, Any] = {}
        body = raw
        if raw.startswith("---"):
            parts = raw.split("---", 2)
            if len(parts) >= 3:
                try:
                    parsed_meta = yaml.safe_load(parts[1])
                    if isinstance(parsed_meta, dict):
                        meta = parsed_meta
                except yaml.YAMLError:
                    meta = {}
                body = parts[2].strip()

        slug = str(meta.get("name") or child.name).strip()
        display_name = str(meta.get("display_name") or slug).strip()
        meta_app = str(meta.get("app_name") or "").strip().lower()
        meta_url = str(meta.get("target_url") or "").strip()
        meta_host = (urlparse(meta_url).hostname or "").strip().lower() if meta_url else ""

        is_explicit = bool(
            explicit_lower
            and (
                child.name.lower() == explicit_lower
                or slug.lower() == explicit_lower
                or display_name.lower() == explicit_lower
            )
        )
        is_declared = (
            child.name.lower() in declared_lower
            or slug.lower() in declared_lower
            or display_name.lower() in declared_lower
        )
        enabled_for_chat = True
        compiled_manifest = _read_json_dict(child / "meta" / "manifest.json")
        if compiled_manifest and (
            compiled_manifest.get("enabled_for_chat") is False
            or str(compiled_manifest.get("trigger_policy") or "").strip().lower() == "manual_only"
        ):
            enabled_for_chat = False
        is_app_matched = (
            enabled_for_chat
            and meta.get("source") in {"workbench-recorder", "workbench-automation"}
            and (
                (app_lower and meta_app and (app_lower in meta_app or meta_app in app_lower))
                or (host_lower and meta_host and host_lower == meta_host)
            )
        )
        if not is_explicit and not is_declared and not is_app_matched:
            continue

        excerpt = body[:_MAX_SKILL_BODY_CHARS].strip()
        if not excerpt:
            continue
        if total_chars + len(excerpt) > _MAX_TOTAL_SKILL_CHARS:
            remaining = _MAX_TOTAL_SKILL_CHARS - total_chars
            if remaining < 200:
                break
            excerpt = excerpt[:remaining]
        matched_names.append(display_name)
        matched_blocks.append(f'<loaded_skill name="{display_name}" slug="{slug}">\n{excerpt}\n</loaded_skill>')
        total_chars += len(excerpt)
        if len(matched_blocks) >= 5:
            break

    if matched_blocks:
        agent.loaded_skill_instructions = "\n\n".join(matched_blocks)
        agent.loaded_skill_names = matched_names
    return agent


def list_workbench_agents(
    *,
    expert_roots: tuple[Path, Path, Path] | None = None,
    group_roots: tuple[Path, Path, Path] | None = None,
    jm_dir: Path | None = None,
) -> list[WorkbenchAgentOption]:
    """Return unified list of reusable WorkPal agents (default + experts + groups + digital employees)."""
    items: list[WorkbenchAgentOption] = [default_workbench_agent()]
    items.extend(_scan_installed_packages("agent_template", "expert", roots_override=expert_roots))
    items.extend(_scan_installed_packages("agent_group", "group", roots_override=group_roots))
    items.extend(_scan_colleagues(jm_dir=jm_dir))
    return items


def resolve_workbench_agent(
    agent_id: str | None,
    *,
    expert_roots: tuple[Path, Path, Path] | None = None,
    group_roots: tuple[Path, Path, Path] | None = None,
    jm_dir: Path | None = None,
) -> WorkbenchAgentOption:
    """Resolve an agent_id (full prefixed or bare slug) to its WorkbenchAgentOption."""
    target = str(agent_id or "").strip()
    if not target or target == DEFAULT_AGENT_ID:
        return default_workbench_agent()
    agents = list_workbench_agents(expert_roots=expert_roots, group_roots=group_roots, jm_dir=jm_dir)
    for agent in agents:
        if agent.agent_id == target:
            return agent
    # Allow matching bare suffix (e.g. legacy default_agent_id without kind prefix).
    for agent in agents:
        if ":" in agent.agent_id and agent.agent_id.split(":", 1)[1] == target:
            return agent
    return default_workbench_agent()
