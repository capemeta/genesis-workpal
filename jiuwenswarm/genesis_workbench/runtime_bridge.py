"""Personal Workbench execution bridge through its dedicated DeepAgent sessions."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import aclosing
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import re
import time
from typing import TYPE_CHECKING, Any, AsyncIterator
from urllib.parse import urlsplit
import uuid

from anyio import CancelScope
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from openjiuwen.core.foundation.tool import MCPTool, McpServerConfig
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.rails import SkillUseRail

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.mcp_config import (
    build_mcp_credential_resolver,
    build_mcp_server_config,
    extract_enabled_mcp_server_entries,
    preflight_mcp_server_reachable,
)
from jiuwenswarm.common.paths import get_agent_skills_dir, get_workspace_root_dir
from jiuwenswarm.enterprise.edition import is_enterprise
from jiuwenswarm.genesis_automation.compiler import list_compiled_skills
from jiuwenswarm.genesis_automation.mcp_executor import resolve_workbench_browser_launch
from jiuwenswarm.genesis_workbench.agents import (
    WorkbenchAgentOption,
    resolve_workbench_agent,
)
from jiuwenswarm.genesis_workbench.automation_skill_storage import compiled_skill_root, list_workbench_compiled_skills
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.history_store import (
    claim_session_activity,
    ensure_session_binding,
    load_recent_history_turns,
    resolve_active_owner_key as _active_owner_key,
    resolve_mentioned_open_tabs,
    validate_session_id,
)
from jiuwenswarm.genesis_workbench.platform_client import get_workbench_platform_client
from jiuwenswarm.genesis_workbench.reconciliation import REPORT_MIME_TYPES, find_report
from jiuwenswarm.genesis_workbench.reconciliation_skills import save_reconciliation_skill
from jiuwenswarm.genesis_workbench.store import get_workbench_store
from jiuwenswarm.genesis_workbench.tab_opening import TAB_ID_PATTERN, PendingTabOpen, TabOpenReceipt, explicit_web_urls
from jiuwenswarm.genesis_workbench.workbench_context_rail import WorkbenchContextRail
from jiuwenswarm.genesis_workbench.workbench_toolset import (
    WorkbenchTurnEventCollector,
    build_workbench_host_tools,
)

if TYPE_CHECKING:
    from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient

logger = logging.getLogger(__name__)

WORKBENCH_CHANNEL_ID = "workbench"
WORKBENCH_API_PREFIX = "/api/v1/genesis/workbench"
_MAX_SESSIONS = 16
_SESSION_IDLE_TTL_S = 30 * 60
_APPROVAL_TIMEOUT_S = 180.0
_TAB_OPEN_TIMEOUT_S = 45.0
_SSE_HEARTBEAT_S = 15.0
_MAX_TURN_ITERATIONS = 50
_BROWSER_CONNECT_TIMEOUT_S = 30
_BROWSER_LIST_TOOLS_TIMEOUT_S = 15
_INTERNAL_BROWSER_TOOLS = frozenset({
    "workbench_follow_visible_link",
    "workbench_list_visible_links",
    "workbench_read_visible_table",
    "workbench_export_api_data",
    "workbench_page_profile",
    "workbench_frame_snapshot",
    "workbench_frame_click",
    "workbench_capture_api",
    "workbench_collect_paginated_table",
    "workbench_capture_screenshot_data",
})
_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_.-]+")
_TAB_ID_RE = re.compile(TAB_ID_PATTERN)


def _sanitize_session_id(raw: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", str(raw or "").strip()).strip("_.")[:80]
    return cleaned or f"wb_{uuid.uuid4().hex[:12]}"


def _sse_frame(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _append_turn_event(session_dir: Path, turn_id: str, event: str, mode: str) -> None:
    record = {"turn_id": turn_id, "event": event, "mode": mode, "timestamp": time.time()}
    with (session_dir / "turns.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _web_origin(url: Any) -> str:
    if not isinstance(url, str):
        return ""
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            return ""
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname.encode("idna").decode("ascii")
        default_port = 443 if parts.scheme == "https" else 80
        port = f":{parts.port}" if parts.port is not None and parts.port != default_port else ""
        return f"{parts.scheme}://{host}{port}"
    except ValueError:
        return ""


def _resolve_read_targets(
    app_id: str, referenced_tabs: list[Any], agent: WorkbenchAgentOption,
) -> dict[str, list[str]]:
    """Resolve explicitly selected application IDs and use catalog origins only."""
    selected = {app_id}
    for item in referenced_tabs[:4]:
        target = item.get("app_id") if isinstance(item, dict) else None
        if isinstance(target, str) and 0 < len(target) <= 80:
            selected.add(target)
    try:
        urls = {app.app_id: app.url for app in get_workbench_store().list_personal_apps() if app.app_id in selected}
    except (OSError, ValueError):
        urls = {}
    if selected.difference(urls):
        try:
            catalog = get_workbench_platform_client().get_org_apps()
            if catalog.get("authenticated"):
                for item in catalog.get("apps") or []:
                    if isinstance(item, dict) and item.get("app_id") in selected:
                        urls.setdefault(item["app_id"], item.get("url", ""))
        except Exception as exc:
            logger.debug("[workbench] Organization catalog unavailable (%s)", type(exc).__name__)

    allowed = {_web_origin(url) for url in agent.allowed_origins or []}
    targets = {}
    for target, url in urls.items():
        target_origin = _web_origin(url)
        if target_origin and (not allowed or target_origin in allowed):
            targets[target] = [target_origin]
    return targets


def _load_explicit_skill_body(skill_slug: str, skills_dir: Path) -> str:
    clean = str(skill_slug or "").strip()
    if not clean or ".." in clean or "/" in clean or "\\" in clean:
        return ""
    candidate = (skills_dir / clean / "SKILL.md").resolve()
    if not candidate.is_relative_to(skills_dir.resolve()) or not candidate.is_file():
        return ""
    try:
        raw = candidate.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) >= 3:
            return parts[2].strip()
    return raw.strip()


def _list_app_skills_catalog(app_id: str, app_name: str, page_url: str, skills_dir: Path | None) -> list[dict[str, Any]]:
    from urllib.parse import urlparse

    all_compiled = list_workbench_compiled_skills(skills_dir)
    app_l = str(app_name or "").strip().lower()
    host_l = (urlparse(str(page_url or "")).hostname or "").strip().lower()
    matched: list[dict[str, Any]] = []
    for m in all_compiled:
        trigger_policy = str(m.get("trigger_policy") or ("auto" if m.get("enabled_for_chat", True) else "manual_only"))
        if trigger_policy == "manual_only":
            continue
        m_app_id = str(m.get("app_id") or "").strip()
        m_app_name = str(m.get("app_name") or "").strip().lower()
        m_host = (urlparse(str(m.get("target_url") or "")).hostname or "").strip().lower()
        if (
            (app_id and m_app_id and app_id == m_app_id)
            or (app_l and m_app_name and (app_l in m_app_name or m_app_name in app_l))
            or (host_l and m_host and host_l == m_host)
        ):
            matched.append(m)
    return matched


@dataclass
class _PendingApproval:
    approval_id: str
    wb_session_id: str
    label: str
    turn_id: str = ""
    event: asyncio.Event = field(default_factory=asyncio.Event)
    decision: str = "abort"
    created_at: float = field(default_factory=time.monotonic)


@dataclass
class _WorkbenchSessionEntry:
    wb_session_id: str
    app_id: str
    agent_id: str
    exec_mode: str
    session_dir: Path
    owner_key: str = ""
    allowed_origins: tuple[str, ...] = ()
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    context_rail: WorkbenchContextRail = field(default_factory=WorkbenchContextRail)
    deep_agent: Any = None
    collector: WorkbenchTurnEventCollector | None = None
    active_task: asyncio.Task[None] | None = None
    active_turn_id: str | None = None
    pending_tab_open: PendingTabOpen | None = None
    last_used: float = field(default_factory=time.monotonic)
    skills_version: int = 0
    loaded_capabilities: dict[str, int] = field(default_factory=dict)
    browser_mcp: McpServerConfig | None = None
    browser_client: BrowserMoveStdioClient | None = None
    context_tab_id: str | None = None


class WorkbenchRuntimeBridge:
    """Isolated runtime manager hosting workbench DeepAgent sessions inside agent_server."""

    def __init__(self, *, skills_dir: Path | None = None) -> None:
        self._skills_dir = skills_dir
        self._sessions: OrderedDict[str, _WorkbenchSessionEntry] = OrderedDict()
        self._retiring_sessions: set[str] = set()
        self._approvals: dict[str, _PendingApproval] = {}
        self._skills_epoch: int = 1

    def invalidate_skills_cache(self) -> int:
        """Bump epoch so active workbench sessions refresh their skill view on next turn."""
        self._skills_epoch += 1
        return self._skills_epoch

    def _resolve_skills_dir(self) -> Path:
        return (self._skills_dir if self._skills_dir is not None else get_agent_skills_dir()).resolve()

    def _session_workspace_dir(self, wb_session_id: str) -> Path:
        root = (get_workspace_root_dir() / "workbench_sessions").resolve()
        session_dir = root / wb_session_id
        if session_dir.parent != root or session_dir.resolve() != session_dir:
            raise ValueError("Invalid workbench session workspace path")
        (session_dir / "artifacts").mkdir(parents=True, exist_ok=True)
        (session_dir / "tmp").mkdir(parents=True, exist_ok=True)
        return session_dir

    def _bind_session_workspace(self, session_id: str, app_id: str, owner_key: str) -> Path:
        directory = self._session_workspace_dir(session_id)
        ensure_session_binding(directory, app_id=app_id, owner_key=owner_key)
        return directory

    def _owned_existing_workspace(self, session_id: str, owner_key: str) -> Path:
        if not session_id or _sanitize_session_id(session_id) != session_id:
            raise WorkbenchError(404, "WORKBENCH_SESSION_UNAVAILABLE", "找不到当前账号的工作台会话")
        root = (get_workspace_root_dir() / "workbench_sessions").resolve()
        directory = root / session_id
        binding = directory / "binding.json"
        try:
            if binding.resolve(strict=True) != binding:
                raise ValueError("Invalid Workbench session path")
            owner = json.loads(binding.read_text(encoding="utf-8"))["owner"]
            if owner != owner_key:
                raise ValueError("Incorrect Workbench session owner")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            raise WorkbenchError(404, "WORKBENCH_SESSION_UNAVAILABLE", "找不到当前账号的工作台会话") from exc
        return directory

    def prepare_report_handoff(self, session_id: str, requested: list[Any]) -> dict[str, Any]:
        """Prepare a batch of already published reports for an explicit local draft transfer."""
        if not 1 <= len(requested) <= 5:
            raise WorkbenchError(400, "INVALID_HANDOFF_SELECTION", "请选择 1 至 5 份报告")
        directory = self._owned_existing_workspace(session_id, _active_owner_key())

        picks = []
        seen = set()
        for item in requested:
            dataset_id = item.get("dataset_id") if isinstance(item, dict) else None
            file_format = item.get("format") if isinstance(item, dict) else None
            if not isinstance(dataset_id, str) or not isinstance(file_format, str):
                raise WorkbenchError(400, "INVALID_HANDOFF_SELECTION", "交付文件标识无效")
            key = (dataset_id, file_format)
            if key in seen:
                continue
            seen.add(key)
            report = find_report(directory, dataset_id, file_format)
            try:
                size = report.stat().st_size
            except OSError as exc:
                raise WorkbenchError(404, "REPORT_UNAVAILABLE", "所选报告无法读取") from exc
            picks.append({
                "path": str(report), "filename": report.name, "size": size,
                "mime_type": REPORT_MIME_TYPES[file_format], "kind": "document",
            })
        return {"picks": picks, "dataset_ids": sorted({dataset_id for dataset_id, _ in seen})}

    def save_report_skill(self, session_id: str, dataset_id: str, name: str) -> dict[str, Any]:
        owner = _active_owner_key()
        directory = self._owned_existing_workspace(session_id, owner)
        return save_reconciliation_skill(directory, owner, dataset_id, name)

    async def _evict_stale_sessions(self) -> None:
        now = time.monotonic()
        stale_keys = [
            key
            for key, entry in self._sessions.items()
            if not entry.lock.locked() and (now - entry.last_used) > _SESSION_IDLE_TTL_S
        ]
        for key in stale_keys:
            entry = self._sessions.get(key)
            if entry is not None and not entry.lock.locked() and now - entry.last_used > _SESSION_IDLE_TTL_S:
                await self._destroy_session(key)

    async def _destroy_session(self, wb_session_id: str) -> None:
        entry = self._retire_session(wb_session_id)
        if entry is None:
            return
        if entry.active_task is not None and not entry.active_task.done():
            entry.active_task.cancel()
            await asyncio.gather(entry.active_task, return_exceptions=True)
        await self._close_retired_session(entry)

    def _retire_session(self, wb_session_id: str) -> _WorkbenchSessionEntry | None:
        entry = self._sessions.pop(wb_session_id, None)
        if entry is not None:
            self._retiring_sessions.add(wb_session_id)
        return entry

    async def _close_retired_session(self, entry: _WorkbenchSessionEntry) -> None:
        try:
            with CancelScope(shield=True):
                await self._close_agent(entry)
        finally:
            self._retiring_sessions.discard(entry.wb_session_id)

    async def _close_agent(self, entry: _WorkbenchSessionEntry) -> None:
        if entry.browser_client is not None:
            await entry.browser_client.disconnect(timeout=5)
            entry.browser_client = None
        if entry.deep_agent is not None:
            close_fn = getattr(entry.deep_agent, "aclose", None) or getattr(entry.deep_agent, "close", None)
            if callable(close_fn):
                try:
                    res = close_fn()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:
                    logger.debug("[workbench_runtime] Ignoring cleanup error for session %s", entry.wb_session_id)
        entry.deep_agent = None
        entry.context_rail = WorkbenchContextRail()
        entry.collector = None

    def _build_browser_mcp_config(
        self,
        *,
        app_id: str,
        wb_session_id: str,
        exec_mode: str,
        allowed_origins: list[str],
        tab_id: str | None = None,
    ) -> McpServerConfig | None:
        launch = resolve_workbench_browser_launch(
            app_id=app_id,
            tab_id=tab_id,
            exec_mode=exec_mode,
            auto_open=False,
            allowed_origins=allowed_origins,
            require_discovery_opt_in=False,
        )
        if launch is None:
            return None
        command, env = launch
        return McpServerConfig(
            server_id=f"workbench_browser_{wb_session_id}",
            server_name="workbench_browser",
            server_path=command[0],
            client_type="stdio",
            params={
                "command": command[0],
                "args": command[1:],
                "env": env,
            },
        )

    async def _build_expert_mcp_configs(
        self,
        agent: WorkbenchAgentOption,
        *,
        wb_session_id: str,
    ) -> list[McpServerConfig]:
        requested = {str(m).strip().lower() for m in (agent.mcps or []) if str(m).strip()}
        if not requested:
            return []
        configs: list[McpServerConfig] = []
        try:
            raw_cfg = get_config() or {}
            entries = extract_enabled_mcp_server_entries(raw_cfg)
        except Exception:
            return []
        for entry in entries:
            name = str(entry.get("name") or entry.get("server_name") or "").strip()
            if not name or name.lower() not in requested:
                continue
            try:
                cred_resolver = build_mcp_credential_resolver(name)
                mcp_cfg = build_mcp_server_config(
                    entry,
                    server_id_scope=f"workbench:{wb_session_id}",
                    credential_resolver=cred_resolver,
                )
                if mcp_cfg is None:
                    continue
                reachable, reason = await preflight_mcp_server_reachable(mcp_cfg)
                if reachable:
                    configs.append(mcp_cfg)
                else:
                    logger.warning("[workbench_runtime] Skipping unreachable expert MCP %s: %s", name, reason)
            except Exception as exc:
                logger.warning("[workbench_runtime] Skipping expert MCP %s due to error: %s", name, exc)
        return configs

    def _build_model(self) -> Any:
        from jiuwenswarm.server.runtime.agent_adapter.model_factory import build_model_from_entry

        cfg = get_config() or {}
        models_section = cfg.get("models") if isinstance(cfg.get("models"), dict) else {}
        candidates: list[dict[str, Any]] = []
        defaults = models_section.get("defaults")
        if isinstance(defaults, dict):
            candidates.append(defaults)
        elif isinstance(defaults, list):
            candidates.extend(item for item in defaults if isinstance(item, dict))
        backups = models_section.get("backups")
        if isinstance(backups, list):
            candidates.extend(item for item in backups if isinstance(item, dict))

        for item in candidates:
            mcc = item.get("model_client_config")
            mco = item.get("model_config_obj")
            if not isinstance(mcc, dict):
                continue
            if not str(mcc.get("model_name") or "").strip():
                continue
            return build_model_from_entry(dict(mcc), dict(mco) if isinstance(mco, dict) else {})
        raise RuntimeError("未找到可用的默认模型配置（models.defaults）")

    async def _build_deep_agent(
        self,
        *,
        entry: _WorkbenchSessionEntry,
        agent: WorkbenchAgentOption,
        allowed_origins: list[str],
        collector: WorkbenchTurnEventCollector,
    ) -> Any:
        skills_dir = self._resolve_skills_dir()
        model = self._build_model()

        mcps: list[McpServerConfig] = []
        browser_tools: dict[str, MCPTool] = {}
        collector.browser_snapshot_available = resolve_workbench_browser_launch(
            app_id=entry.app_id,
            tab_id=entry.context_tab_id,
            exec_mode="read_only",
            auto_open=False,
            allowed_origins=allowed_origins,
            require_discovery_opt_in=False,
        ) is not None
        if entry.exec_mode != "read_only":
            browser_mcp = entry.browser_mcp
            if browser_mcp is not None:
                from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient

                # Keep ownership local to Workbench. The SDK transport owns its
                # stdio task across calls, so it can be closed from a different task.
                client = BrowserMoveStdioClient(browser_mcp.model_copy(update={
                    "params": {**browser_mcp.params, "cwd": str(entry.session_dir)},
                }))
                entry.browser_client = client
                if not await client.connect(timeout=_BROWSER_CONNECT_TIMEOUT_S):
                    raise WorkbenchError(503, "WORKBENCH_BROWSER_START_FAILED", "工作台浏览器连接未能就绪。请确认目标页仍打开后重试。")
                for card in await client.list_tools(timeout=_BROWSER_LIST_TOOLS_TIMEOUT_S):
                    card.id = f"{browser_mcp.server_id}.{card.name}"
                    browser_tools[card.name] = MCPTool(mcp_client=client, tool_info=card)
                if not {"browser_snapshot", "browser_click"}.issubset(browser_tools):
                    raise WorkbenchError(503, "WORKBENCH_BROWSER_START_FAILED", "工作台浏览器缺少页面读取或操作工具。请重新打开工作台页签后重试。")
                collector.browser_snapshot_available = "workbench_read_visible_table" in browser_tools

                async def read_browser(tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
                    tool = browser_tools.get(tool_name)
                    if tool is None:
                        return False, ""
                    result = await tool.invoke(args)
                    return bool(getattr(result, "success", True)), tool.render_for_llm(result)

                async def release_browser() -> None:
                    await client.disconnect(timeout=5)

                collector.read_registered_browser = read_browser
                collector.release_registered_browser = release_browser
            mcps.extend(await self._build_expert_mcp_configs(agent, wb_session_id=entry.wb_session_id))
        host_tools = build_workbench_host_tools(collector)
        if entry.exec_mode == "read_only":
            host_tools = [tool for tool in host_tools if tool.card.name != "run_workbench_automation_skill"]

        enabled_skill_names = list(agent.skills or [])
        for m in list_compiled_skills(skills_dir=skills_dir):
            slug = str(m.get("slug") or "").strip()
            if slug and slug not in enabled_skill_names:
                enabled_skill_names.append(slug)

        skill_rail = SkillUseRail(
            skills_dir=str(skills_dir),
            skill_mode=SkillUseRail.SKILL_MODE_AUTO_LIST,
            enabled_skills=enabled_skill_names or None,
            include_tools=False,
        )

        card = AgentCard(
            id=f"workbench:{entry.wb_session_id}",
            name=agent.name,
            description=agent.description or "启元 AI WorkPal 工作台隔离协同智能体",
        )
        deep_agent = create_deep_agent(
            model,
            card=card,
            system_prompt=agent.system_prompt,
            tools=[*host_tools, *(tool for name, tool in browser_tools.items() if name not in _INTERNAL_BROWSER_TOOLS)],
            mcps=mcps or None,
            rails=[entry.context_rail, skill_rail],
            workspace=str(entry.session_dir),
            enable_sys_operation=False,
            language="cn",
            max_iterations=_MAX_TURN_ITERATIONS,
            on_max_iterations="final_answer",
            parallel_tool_calls=False,
            restrict_to_work_dir=True,
            enable_security_rail=True,
        )
        entry.loaded_capabilities = {
            "skills": len(enabled_skill_names),
            "mcps": len(mcps) + bool(browser_tools),
            "knowledge_bases": len(agent.knowledge_bases or []),
            "host_tools": len(host_tools),
        }
        return deep_agent

    async def wait_for_approval(
        self,
        *,
        wb_session_id: str,
        action_type: str,
        label: str,
        reason: str,
        emit: Any,
        timeout_s: float = _APPROVAL_TIMEOUT_S,
        turn_id: str = "",
    ) -> str:
        """Suspend waiting for human approval via SSE and always clean up on exit/timeout."""
        approval_id = f"wba_{uuid.uuid4().hex[:12]}"
        pending = _PendingApproval(
            approval_id=approval_id,
            wb_session_id=wb_session_id,
            label=label,
            turn_id=turn_id,
        )
        self._approvals[approval_id] = pending
        emit(
            "approval.required",
            {
                "approval_id": approval_id,
                "wb_session_id": wb_session_id,
                "turn_id": turn_id,
                "action_type": action_type,
                "label": label,
                "reason": reason,
                "risk_level": "high",
            },
        )
        try:
            await asyncio.wait_for(pending.event.wait(), timeout=timeout_s)
            return pending.decision
        except asyncio.TimeoutError:
            logger.warning("[workbench_runtime] Approval %s timed out after %.1fs; aborting", approval_id, timeout_s)
            return "abort"
        finally:
            self._approvals.pop(approval_id, None)

    async def resolve_approval(
        self, wb_session_id: str, approval_id: str, decision: str, *, turn_id: str = "",
    ) -> dict[str, Any]:
        pending = self._approvals.get(approval_id)
        if pending is None or pending.wb_session_id != wb_session_id or pending.event.is_set():
            return {"ok": False, "error": "APPROVAL_NOT_FOUND"}
        if pending.turn_id:
            entry = self._sessions.get(wb_session_id)
            if entry is None or entry.exec_mode != "guided_auto" or turn_id != pending.turn_id or entry.active_turn_id != turn_id:
                return {"ok": False, "error": "APPROVAL_NOT_FOUND"}
        clean_decision = str(decision or "abort").strip().lower()
        if clean_decision not in {"approve_once", "manual_done", "abort"}:
            clean_decision = "abort"
        pending.decision = clean_decision
        pending.event.set()
        return {"ok": True, "approval_id": approval_id, "decision": clean_decision}

    async def cancel_turn(self, wb_session_id: str, *, turn_id: str = "") -> dict[str, Any]:
        entry = self._sessions.get(wb_session_id)
        if entry is None or (turn_id and entry.active_turn_id != turn_id):
            return {"ok": True, "cancelled": False}
        if entry.active_task is not None and not entry.active_task.done():
            entry.active_task.cancel()
            return {"ok": True, "cancelled": True}
        return {"ok": True, "cancelled": False}

    async def owns_active_session(self, session_id: str) -> bool:
        entry = self._sessions.get(session_id)
        if entry is None:
            return False
        try:
            return entry.owner_key == await asyncio.to_thread(_active_owner_key)
        except Exception:
            return False

    async def complete_tab_open(self, receipt: TabOpenReceipt) -> bool:
        if not await self.owns_active_session(receipt.wb_session_id):
            return False
        entry = self._sessions.get(receipt.wb_session_id)
        if entry is None or entry.active_turn_id != receipt.turn_id or entry.pending_tab_open is None:
            return False
        return entry.pending_tab_open.resolve(receipt)

    async def stream_turn(self, payload: dict[str, Any]) -> AsyncIterator[str]:
        """Execute one isolated workbench AgentRuntime turn and yield SSE frames."""
        raw_session_id = str(payload.get("wb_session_id") or "").strip()
        try:
            wb_session_id = validate_session_id(raw_session_id or f"wb_{uuid.uuid4().hex}")
            with claim_session_activity(wb_session_id, base_dir=get_workspace_root_dir() / "workbench_sessions"):
                async with aclosing(self._stream_session_turn(payload, wb_session_id)) as frames:
                    async for frame in frames:
                        yield frame
        except WorkbenchError as exc:
            yield _sse_frame("turn.error", {"code": exc.code, "message": exc.message, "recoverable": exc.status == 409})
        except OSError:
            yield _sse_frame("turn.error", {"code": "WORKBENCH_STORAGE_UNAVAILABLE", "message": "无法访问工作台会话存储"})

    async def _stream_session_turn(self, payload: dict[str, Any], wb_session_id: str) -> AsyncIterator[str]:
        await self._evict_stale_sessions()

        app_id = str(payload.get("app_id") or "default").strip()[:80]
        context_tab_id = payload.get("context_tab_id")
        if context_tab_id is not None and (
            not isinstance(context_tab_id, str) or not _TAB_ID_RE.fullmatch(context_tab_id)
        ):
            yield _sse_frame("turn.error", {"code": "INVALID_TAB_ID", "message": "无法识别工作台标签，请重新选择页面。"})
            return
        app_name = str(payload.get("app_name") or app_id).strip()[:80]
        agent_id = str(payload.get("agent_id") or "default-general").strip()[:120]
        raw_mode = str(payload.get("mode") or "read_only").strip().lower()
        exec_mode = "guided_auto" if raw_mode == "guided_auto" else "read_only"
        user_prompt = str(payload.get("user_prompt") or "").strip()
        explicit_skill_slug = str(payload.get("explicit_skill_slug") or "").strip()[:80]
        page_snapshot = payload.get("page_snapshot") if isinstance(payload.get("page_snapshot"), dict) else {}
        captured_apis = payload.get("captured_apis") if isinstance(payload.get("captured_apis"), list) else []
        raw_referenced_tabs = payload.get("referenced_tabs") if isinstance(payload.get("referenced_tabs"), list) else []
        open_tabs = payload.get("open_tabs") if isinstance(payload.get("open_tabs"), list) else []
        referenced_tabs, mentioned_tabs = resolve_mentioned_open_tabs(
            user_prompt,
            open_tabs,
            raw_referenced_tabs,
            current_app_id=app_id,
        )
        attachments = payload.get("attachments") if isinstance(payload.get("attachments"), list) else []

        if not user_prompt and not explicit_skill_slug:
            yield _sse_frame("turn.error", {"code": "EMPTY_PROMPT", "message": "请输入指令或选择技能", "recoverable": True})
            return

        try:
            owner_key = await asyncio.to_thread(_active_owner_key)
        except Exception:
            yield _sse_frame("turn.error", {"code": "WORKBENCH_IDENTITY_UNAVAILABLE", "message": "无法确认当前工作台身份"})
            return
        turn_id = f"wbt_{uuid.uuid4().hex[:12]}"
        agent = resolve_workbench_agent(agent_id)
        # Enforce server-authoritative mode ceiling if expert restricts to read_only.
        if agent.default_exec_mode == "read_only" and agent.kind != "default":
            exec_mode = "read_only"
        scoped_tabs = [
            item for item in referenced_tabs if exec_mode == "read_only" or "tab_id" in item
        ]
        read_targets = await asyncio.to_thread(_resolve_read_targets, app_id, scoped_tabs, agent)
        requested_apps = payload.get("mentioned_apps")
        selected_apps = {
            item["app_id"]: item["title"][:80]
            for item in (requested_apps[:4] if isinstance(requested_apps, list) else [])
            if isinstance(item, dict) and isinstance(item.get("app_id"), str) and 0 < len(item["app_id"]) <= 80
            and isinstance(item.get("title"), str)
        }
        open_app_targets = await asyncio.to_thread(
            _resolve_read_targets, app_id, [{"app_id": target} for target in selected_apps], agent,
        ) if selected_apps and exec_mode == "guided_auto" else {}
        open_app_targets = {target: origins for target, origins in open_app_targets.items() if target in selected_apps}
        expert_origins = {_web_origin(url) for url in agent.allowed_origins or []}
        open_url_targets = {
            url: origin for url, origin in explicit_web_urls(user_prompt).items()
            if not expert_origins or origin in expert_origins
        } if exec_mode == "guided_auto" else {}
        allowed_origins = read_targets.get(app_id, [])
        if _web_origin(page_snapshot.get("url")) not in allowed_origins:
            page_snapshot = {}
            captured_apis = []
        referenced_tabs = [
            item for item in referenced_tabs
            if isinstance(item.get("app_id"), str) and item["app_id"] in read_targets
            and (not item.get("url") or _web_origin(item["url"]) in read_targets[item["app_id"]])
            and ("tab_id" not in item or (
                isinstance(item["tab_id"], str) and _TAB_ID_RE.fullmatch(item["tab_id"])
            ))
        ]
        for item in referenced_tabs:
            snapshot = item.get("snapshot")
            if not isinstance(snapshot, dict) or _web_origin(snapshot.get("url")) not in read_targets[item["app_id"]]:
                item.pop("snapshot", None)
        mentioned_tabs = [item for item in mentioned_tabs if item.get("app_id") in read_targets]

        existing = self._sessions.get(wb_session_id)
        if wb_session_id in self._retiring_sessions:
            yield _sse_frame("turn.error", {"code": "WORKBENCH_TURN_BUSY", "message": "工作台会话正在释放资源，请稍后重试。"})
            return
        if existing is not None and existing.owner_key != owner_key:
            yield _sse_frame("turn.error", {"code": "WORKBENCH_SESSION_UNAVAILABLE", "message": "无法继续此工作台会话"})
            return
        if existing is not None and existing.app_id != app_id:
            yield _sse_frame(
                "turn.error",
                {"code": "WORKBENCH_SESSION_TARGET_CHANGED", "message": "该会话已绑定其他工作台页面"},
            )
            return
        if existing is not None and existing.lock.locked():
            yield _sse_frame(
                "turn.error",
                {"code": "WORKBENCH_TURN_BUSY", "message": "当前页面正在执行上一个协同任务，请稍候或先停止", "recoverable": True},
            )
            return

        retired = None
        if existing is not None and not (existing.session_dir / "binding.json").is_file():
            retired = self._retire_session(wb_session_id)
            existing = None
        if existing is None:
            evict_key = None
            if len(self._sessions) >= _MAX_SESSIONS:
                evict_key = next((key for key, value in self._sessions.items() if not value.lock.locked()), None)
                if evict_key is None:
                    yield _sse_frame("turn.error", {
                        "code": "WORKBENCH_CAPACITY_REACHED", "message": "工作台执行已达到并发上限，请稍后重试。",
                        "recoverable": True,
                    })
                    return
            try:
                session_dir = self._bind_session_workspace(wb_session_id, app_id, owner_key)
            except WorkbenchError as exc:
                if retired is not None:
                    await self._close_retired_session(retired)
                if exc.status != 403:
                    raise
                yield _sse_frame("turn.error", {"code": "WORKBENCH_SESSION_UNAVAILABLE", "message": "无法继续此工作台会话"})
                return
            except (OSError, ValueError, RuntimeError):
                if retired is not None:
                    await self._close_retired_session(retired)
                yield _sse_frame(
                    "turn.error",
                    {"code": "WORKBENCH_STORAGE_UNAVAILABLE", "message": "无法打开当前工作台会话的存储目录"},
                )
                return
            entry = _WorkbenchSessionEntry(
                wb_session_id=wb_session_id,
                app_id=app_id,
                agent_id=agent.agent_id,
                exec_mode=exec_mode,
                session_dir=session_dir,
                owner_key=owner_key,
                allowed_origins=tuple(allowed_origins),
                skills_version=self._skills_epoch,
            )
            if evict_key is not None:
                retired = self._retire_session(evict_key)
            self._sessions[wb_session_id] = entry
        else:
            entry = existing
            self._sessions.move_to_end(wb_session_id)

        async with entry.lock:
            if retired is not None:
                await self._close_retired_session(retired)
            browser_mcp = self._build_browser_mcp_config(
                app_id=app_id,
                wb_session_id=wb_session_id,
                exec_mode=exec_mode,
                allowed_origins=allowed_origins,
                tab_id=context_tab_id,
            ) if exec_mode == "guided_auto" and allowed_origins else None
            browser_unavailable = exec_mode == "guided_auto" and bool(allowed_origins) and browser_mcp is None
            if (
                entry.exec_mode != exec_mode
                or entry.agent_id != agent.agent_id
                or entry.allowed_origins != tuple(allowed_origins)
                or entry.skills_version != self._skills_epoch
                or entry.browser_mcp != browser_mcp
                or entry.context_tab_id != context_tab_id
            ):
                await self._close_agent(entry)
                entry.exec_mode = exec_mode
                entry.agent_id = agent.agent_id
                entry.allowed_origins = tuple(allowed_origins)
                entry.skills_version = self._skills_epoch
                entry.browser_mcp = browser_mcp
                entry.context_tab_id = context_tab_id
            entry.last_used = time.monotonic()
            event_queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

            def _emit(event_type: str, data: dict[str, Any]) -> None:
                event_queue.put_nowait((event_type, data))

            async def _request_approval_async(action_type: str, label: str, reason: str) -> str:
                return await self.wait_for_approval(
                    wb_session_id=wb_session_id,
                    action_type=action_type,
                    label=label,
                    reason=reason,
                    emit=_emit,
                    turn_id=turn_id,
                )

            if entry.collector is None:
                entry.collector = WorkbenchTurnEventCollector(
                    session_dir=entry.session_dir,
                    app_id=app_id,
                    app_name=app_name,
                    exec_mode=exec_mode,
                    owner_key=owner_key,
                    allowed_origins=allowed_origins,
                    knowledge_bases=list(agent.knowledge_bases or []),
                    skills_dir=self._skills_dir,
                )
            # The registered host tools keep this collector for the lifetime of the agent.
            collector = entry.collector
            collector.app_name = app_name
            collector.context_tab_id = context_tab_id
            collector.read_targets = read_targets
            collector.read_target_tabs = {
                item["tab_id"]: item["app_id"] for item in referenced_tabs if "tab_id" in item
            }
            if context_tab_id and allowed_origins:
                collector.read_target_tabs[context_tab_id] = app_id
            collector.temporary_tab_origins.clear()
            collector.captured_pages.clear()
            collector.emit = _emit
            collector.request_approval = _request_approval_async

            async def _open_tab(target: dict[str, str], new_tab: bool) -> dict[str, Any]:
                kind = target.get("kind")
                app_target = target.get("app_id") if kind == "app" else None
                url_target = target.get("url") if kind == "url" else None
                origins = open_app_targets.get(app_target or "") if app_target is not None else (
                    [open_url_targets[url_target]] if url_target in open_url_targets else None
                )
                if exec_mode != "guided_auto" or not origins:
                    raise WorkbenchError(403, "TARGET_NOT_AUTHORIZED", "请通过 @ 选择目录应用，或在这次请求中明确给出目标网址。")
                if entry.pending_tab_open is not None:
                    raise WorkbenchError(409, "TAB_OPEN_IN_PROGRESS", "已有工作台标签正在打开。")
                target_key = (kind, app_target or url_target, bool(app_target and new_tab))
                previous = opened_targets.get(target_key)
                if previous:
                    return previous
                if target_key in opened_targets:
                    raise WorkbenchError(409, "TAB_OPEN_ALREADY_ATTEMPTED", "该目标已尝试打开。请检查标签状态后再开启下一轮。")
                if len(opened_targets) >= 4:
                    raise WorkbenchError(409, "TAB_OPEN_LIMIT", "本轮已达到新目标数量上限。")
                opened_targets[target_key] = None
                pending = PendingTabOpen.create(turn_id)
                entry.pending_tab_open = pending
                _emit("browser.open.requested", {
                    "wb_session_id": wb_session_id, "turn_id": turn_id, "opening_id": pending.opening_id,
                    "target": {"kind": "app", "app_id": app_target} if app_target is not None else {
                        "kind": "url", "url": url_target, "origin": origins[0],
                    },
                    "new_tab": new_tab,
                    "timeout_ms": int(_TAB_OPEN_TIMEOUT_S * 1000),
                })
                try:
                    receipt = await asyncio.wait_for(pending.future, timeout=_TAB_OPEN_TIMEOUT_S)
                except TimeoutError as exc:
                    raise WorkbenchError(504, "TAB_OPEN_TIMEOUT", "桌面端未及时返回。请检查工作台标签栏。") from exc
                finally:
                    entry.pending_tab_open = None
                if receipt.tab_id is None:
                    raise WorkbenchError(409, receipt.error or "TAB_OPEN_FAILED", "无法打开目标，请检查工作台和已打开的标签。")
                existing_app = collector.read_target_tabs.get(receipt.tab_id)
                if existing_app is not None and (existing_app != (app_target or "") or (
                    app_target is None and collector.temporary_tab_origins.get(receipt.tab_id) != origins
                )):
                    raise WorkbenchError(409, "TAB_IDENTITY_MISMATCH", "目标标签的身份与打开请求不一致。")
                collector.read_target_tabs[receipt.tab_id] = app_target or ""
                if app_target is not None:
                    collector.read_targets[app_target] = origins
                else:
                    collector.temporary_tab_origins[receipt.tab_id] = origins
                result = {"ok": True, "tab_id": receipt.tab_id, "app_id": app_target}
                opened_targets[target_key] = result
                return result

            opened_targets: dict[tuple[str | None, str | None, bool], dict[str, Any] | None] = {}
            collector.open_tab = _open_tab if exec_mode == "guided_auto" else None
            collector.step_counter = 0
            collector.delivered_artifacts.clear()
            collector.report_failures.clear()
            collector.replay_failures.clear()
            collector.pending_effects.clear()
            collector.fill_plan.clear()
            collector.risk_findings.clear()
            collector.requires_human_submit = False
            replayable_steps = 0
            replay_incomplete = False

            def observe_tool(call: Any) -> None:
                nonlocal replayable_steps, replay_incomplete
                name = call.tool_name.rsplit("__", 1)[-1]
                if name in {
                    "browser_snapshot",
                    "workbench_browser_snapshot",
                    "workbench_inspect_page",
                    "workbench_list_apis",
                    "workbench_list_read_targets",
                    "workbench_list_datasets",
                    "workbench_list_page_links",
                }:
                    return
                if name in {"workbench_open_tab", "workbench_follow_link"}:
                    replay_incomplete = True
                    return
                args = call.tool_args
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = None
                result = call.tool_result
                succeeded = (isinstance(result, dict) and "result" in result) or getattr(result, "success", False) is True
                url = args.get("url") if name == "browser_navigate" and isinstance(args, dict) else None
                if succeeded and _web_origin(url) in allowed_origins and "?" not in url and "#" not in url:
                    replayable_steps += 1
                    collector.emit_step(tool_op=name, label="打开已授权页面", locator={"url": url})
                    return
                replay_incomplete = True
                if name.startswith("browser_"):
                    collector.emit_step(tool_op=name, label=name, status="done" if succeeded else "error",
                                        summary="浏览器工具执行成功" if succeeded else "浏览器未确认执行成功")

            entry.context_rail.tool_observer = observe_tool

            # Refresh transient page context & catalog for this turn.
            explicit_body = _load_explicit_skill_body(
                explicit_skill_slug, compiled_skill_root(explicit_skill_slug, self._skills_dir),
            ) if explicit_skill_slug else ""
            app_catalog = _list_app_skills_catalog(app_id, app_name, str(page_snapshot.get("url") or ""), self._skills_dir)
            prior_history = (
                await asyncio.to_thread(load_recent_history_turns, entry.session_dir, limit=8)
                if entry.deep_agent is None
                else []
            )
            entry.context_rail.set_turn_context(
                app_id=app_id,
                app_name=app_name,
                exec_mode=exec_mode,
                browser_unavailable=browser_unavailable,
                page_snapshot=page_snapshot,
                captured_apis=captured_apis,
                referenced_tabs=referenced_tabs,
                mentioned_tabs=mentioned_tabs,
                open_apps=[{"app_id": target, "title": selected_apps[target]} for target in open_app_targets],
                attachments=attachments,
                prior_history=prior_history,
                explicit_skill_slug=explicit_skill_slug,
                explicit_skill_body=explicit_body,
                app_skills_catalog=app_catalog,
            )

            try:
                if entry.deep_agent is None:
                    entry.deep_agent = await self._build_deep_agent(
                        entry=entry,
                        agent=agent,
                        allowed_origins=allowed_origins,
                        collector=collector,
                    )
            except (Exception, asyncio.CancelledError) as exc:
                entry.context_rail.clear_turn_context()
                collector.emit = None
                collector.request_approval = None
                with CancelScope(shield=True):
                    await self._close_agent(entry)
                if isinstance(exc, asyncio.CancelledError):
                    raise
                logger.warning("[workbench_runtime] Failed to initialize workbench agent (%s)", type(exc).__name__)
                code, message = (
                    (exc.code, exc.message) if isinstance(exc, WorkbenchError)
                    else ("WORKBENCH_RUNTIME_UNAVAILABLE", "工作台高级运行时暂不可用")
                )
                yield _sse_frame(
                    "turn.error",
                    {
                        "code": code,
                        "message": message,
                        "recoverable": True,
                    },
                )
                return

            effective_query = (
                user_prompt
                or f"请执行显式选定的技能 `{explicit_skill_slug}` 并汇报结果。"
            )

            async def _run_agent() -> None:
                try:
                    inputs = {"query": effective_query, "conversation_id": f"workbench-{wb_session_id}"}
                    received_answer = False
                    hit_iteration_limit = False
                    async for chunk in entry.deep_agent.stream(inputs):
                        chunk_type = str(getattr(chunk, "type", "") or (chunk.get("type") if isinstance(chunk, dict) else ""))
                        payload_obj = getattr(chunk, "payload", None) if not isinstance(chunk, dict) else chunk.get("payload", chunk)
                        if isinstance(payload_obj, dict):
                            delta = payload_obj.get("content") or payload_obj.get("delta") or payload_obj.get("output")
                            if chunk_type == "answer":
                                hit_iteration_limit = (
                                    payload_obj.get("termination_reason") == "max_iterations"
                                    or payload_obj.get("truncated_by_max_iterations") is True
                                )
                                if not hit_iteration_limit and payload_obj.get("result_type") in {"error", "interrupt", "interrupted", "aborted"}:
                                    raise RuntimeError("工作台执行未正常结束")
                                received_answer = True
                                if hit_iteration_limit or (isinstance(delta, str) and delta):
                                    final_text = delta if isinstance(delta, str) else ""
                                    if hit_iteration_limit and payload_obj.get("finalization_succeeded") is not True:
                                        final_text = ""
                                    _emit("text.final", {"text": final_text})
                            elif "tool" not in chunk_type.lower() and isinstance(delta, str) and delta:
                                _emit("text.delta", {"delta": delta})
                        elif isinstance(payload_obj, str) and payload_obj:
                            _emit("text.delta", {"delta": payload_obj})
                    if not received_answer:
                        raise RuntimeError("工作台执行流缺少最终结果")

                    if collector.pending_effects:
                        _emit("turn.error", {
                            "code": "WORKBENCH_OUTCOME_UNVERIFIED",
                            "message": "业务操作已发起，需先核对实际结果，再决定是否继续。",
                            "operations": collector.pending_effects,
                            "recoverable": True,
                        })
                        return
                    if collector.report_failures:
                        pending = sorted({file_format for _, file_format in collector.report_failures})
                        _emit("turn.error", {
                            "code": "REPORT_OUTPUTS_PENDING",
                            "message": f"待生成文件格式：{', '.join(pending)}。可以用同一核对结果重试。",
                            "recoverable": True,
                        })
                        return
                    if collector.replay_failures:
                        _emit("turn.error", {
                            "code": "WORKBENCH_SKILL_REPLAY_FAILED",
                            "message": "；".join(dict.fromkeys(collector.replay_failures.values())),
                            "recoverable": True,
                        })
                        return
                    if hit_iteration_limit:
                        _emit("turn.incomplete", {
                            "code": "WORKBENCH_ITERATION_LIMIT",
                            "message": f"本轮已达到 {_MAX_TURN_ITERATIONS} 轮执行上限。已完成的结果可以在当前会话中继续使用。",
                            "recoverable": True,
                        })
                        return
                    _emit(
                        "turn.done",
                        {
                            "turn_id": turn_id,
                            "wb_session_id": wb_session_id,
                            "agent_name": agent.name,
                            "mode": exec_mode,
                            "can_compile_skill": exec_mode == "guided_auto" and replayable_steps > 0 and not replay_incomplete,
                            "artifact_count": len(collector.delivered_artifacts),
                        },
                    )
                except asyncio.CancelledError:
                    _emit("turn.error", {
                        "code": "TURN_CANCELLED",
                        "message": "已停止派发后续步骤。已有业务操作结果待核实，请检查后再继续。"
                        if collector.pending_effects else "已取消本次协同执行",
                        "operations": collector.pending_effects,
                        "recoverable": True,
                    })
                    raise
                except Exception as exc:
                    logger.warning("[workbench_runtime] Turn execution error (%s)", type(exc).__name__)
                    _emit(
                        "turn.error",
                        {
                            "code": "WORKBENCH_EXECUTION_ERROR",
                            "message": "工作台协同执行失败，请检查当前页面和浏览器连接后重试。",
                            "recoverable": True,
                        },
                    )
            terminal_event = "turn.disconnected"
            try:
                await asyncio.to_thread(_append_turn_event, entry.session_dir, turn_id, "turn.started", exec_mode)
                entry.active_turn_id = turn_id
                task = asyncio.create_task(_run_agent())
                entry.active_task = task
                task.add_done_callback(lambda _finished: event_queue.put_nowait(None))
                yield _sse_frame(
                    "turn.started",
                    {
                        "turn_id": turn_id,
                        "wb_session_id": wb_session_id,
                        "channel_id": WORKBENCH_CHANNEL_ID,
                        "agent_name": agent.name,
                        "mode": exec_mode,
                        "loaded_capabilities": entry.loaded_capabilities,
                        "browser_unavailable": browser_unavailable,
                        "mentioned_tabs": mentioned_tabs,
                    },
                )
                while True:
                    try:
                        item = await asyncio.wait_for(event_queue.get(), timeout=_SSE_HEARTBEAT_S)
                    except TimeoutError:
                        yield ": workbench keepalive\n\n"
                        continue
                    if item is None:
                        if task.cancelled() and terminal_event == "turn.disconnected":
                            if entry.browser_client is not None:
                                await entry.browser_client.disconnect(timeout=5)
                            terminal_event = "turn.cancelled"
                            await asyncio.to_thread(_append_turn_event, entry.session_dir, turn_id, terminal_event, exec_mode)
                            yield _sse_frame("turn.error", {"code": "TURN_CANCELLED", "message": "已取消本次协同执行"})
                        break
                    ev_type, ev_data = item
                    if ev_type in {"turn.done", "turn.incomplete", "turn.error"}:
                        await asyncio.gather(task, return_exceptions=True)
                        if entry.browser_client is not None:
                            await entry.browser_client.disconnect(timeout=5)
                        terminal_event = "turn.cancelled" if ev_data.get("code") == "TURN_CANCELLED" else ev_type
                        await asyncio.to_thread(_append_turn_event, entry.session_dir, turn_id, terminal_event, exec_mode)
                    yield _sse_frame(ev_type, ev_data)
            finally:
                task = entry.active_task
                entry.active_task = None
                entry.active_turn_id = None
                entry.last_used = time.monotonic()
                with CancelScope(shield=True):
                    if task is not None:
                        if not task.done():
                            task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    if entry.browser_client is not None and terminal_event == "turn.disconnected":
                        await entry.browser_client.disconnect(timeout=5)
                    collector.emit = None
                    collector.request_approval = None
                    collector.open_tab = None
                    collector.temporary_tab_origins.clear()
                    collector.captured_pages.clear()
                    entry.context_rail.clear_turn_context()
                    if task is not None and terminal_event == "turn.disconnected":
                        await asyncio.to_thread(_append_turn_event, entry.session_dir, turn_id, terminal_event, exec_mode)


_BRIDGE_SINGLETON: WorkbenchRuntimeBridge | None = None


def get_workbench_runtime_bridge() -> WorkbenchRuntimeBridge:
    global _BRIDGE_SINGLETON
    if _BRIDGE_SINGLETON is None:
        _BRIDGE_SINGLETON = WorkbenchRuntimeBridge()
    return _BRIDGE_SINGLETON


def register_workbench_http_routes(app: FastAPI) -> None:
    """Register isolated /api/v1/genesis/workbench/* routes on agent_server FastAPI app."""
    bridge = get_workbench_runtime_bridge()

    def _require_local_personal_runtime(request: Request) -> None:
        if is_enterprise() or request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
            raise HTTPException(status_code=403, detail="WORKBENCH_LOCAL_ONLY")

    def _require_same_origin(request: Request) -> None:
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            raise HTTPException(status_code=403, detail="FORBIDDEN_ORIGIN")

    router = APIRouter(prefix=WORKBENCH_API_PREFIX, dependencies=[Depends(_require_local_personal_runtime)])

    @router.post("/turn", dependencies=[Depends(_require_same_origin)])
    async def workbench_turn(request: Request) -> StreamingResponse:
        try:
            raw_body = await request.json()
        except Exception:
            raw_body = {}
        payload = dict(raw_body) if isinstance(raw_body, dict) else {}
        payload["channel_id"] = WORKBENCH_CHANNEL_ID
        return StreamingResponse(
            bridge.stream_turn(payload),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.post("/approval", dependencies=[Depends(_require_same_origin)])
    async def workbench_approval(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "INVALID_JSON"}, status_code=400)
        session_id = str(body.get("wb_session_id") or "")
        if not await bridge.owns_active_session(session_id):
            return JSONResponse({"ok": False, "error": "APPROVAL_NOT_FOUND"}, status_code=404)
        res = await bridge.resolve_approval(
            session_id,
            str(body.get("approval_id") or ""),
            str(body.get("decision") or "abort"),
            turn_id=str(body.get("turn_id") or ""),
        )
        return JSONResponse(res, status_code=200 if res.get("ok") else 404)

    @router.post("/browser-open", dependencies=[Depends(_require_same_origin)])
    async def complete_workbench_tab_open(receipt: TabOpenReceipt) -> JSONResponse:
        try:
            accepted = await bridge.complete_tab_open(receipt)
        except WorkbenchError as exc:
            return JSONResponse({"ok": False, "error": exc.code}, status_code=exc.status)
        return JSONResponse(
            {"ok": True} if accepted else {"ok": False, "error": "TAB_OPEN_NOT_PENDING"},
            status_code=200 if accepted else 404,
        )

    @router.post("/prepare-report-handoff", dependencies=[Depends(_require_same_origin)])
    async def prepare_workbench_report_handoff(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("reports"), list):
            error = WorkbenchError(400, "INVALID_HANDOFF_SELECTION", "请选择已交付的工作台报告")
            return JSONResponse(error.to_dict(), status_code=error.status)
        try:
            result = await asyncio.to_thread(
                bridge.prepare_report_handoff, str(body.get("wb_session_id") or ""), body["reports"],
            )
        except WorkbenchError as exc:
            return JSONResponse(exc.to_dict(), status_code=exc.status)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @router.post("/save-reconciliation-skill", dependencies=[Depends(_require_same_origin)])
    async def save_workbench_report_skill(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            error = WorkbenchError(400, "INVALID_RECONCILIATION_SKILL", "请指定已交付的核对结果")
            return JSONResponse(error.to_dict(), status_code=error.status)
        try:
            skill = await asyncio.to_thread(
                bridge.save_report_skill, str(body.get("wb_session_id") or ""),
                str(body.get("dataset_id") or ""), str(body.get("name") or ""),
            )
        except WorkbenchError as exc:
            return JSONResponse(exc.to_dict(), status_code=exc.status)
        return JSONResponse({"skill": skill}, headers={"Cache-Control": "no-store"})

    @router.post("/cancel", dependencies=[Depends(_require_same_origin)])
    async def workbench_cancel(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict) or not body.get("turn_id"):
            return JSONResponse({"ok": False, "error": "INVALID_TURN_ID"}, status_code=400)
        session_id = str(body.get("wb_session_id") or "")
        if not await bridge.owns_active_session(session_id):
            return JSONResponse({"ok": True, "cancelled": False})
        res = await bridge.cancel_turn(session_id, turn_id=str(body["turn_id"]))
        return JSONResponse(res, status_code=200)

    @router.post("/invalidate-skills", dependencies=[Depends(_require_same_origin)])
    async def workbench_invalidate_skills() -> JSONResponse:
        epoch = bridge.invalidate_skills_cache()
        return JSONResponse({"ok": True, "skills_epoch": epoch}, status_code=200)

    app.include_router(router)
