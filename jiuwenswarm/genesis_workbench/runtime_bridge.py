"""Personal Workbench execution bridge through its dedicated DeepAgent sessions."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import aclosing
from dataclasses import dataclass, field, replace
import inspect
import json
from hashlib import sha256
import logging
import mimetypes
from pathlib import Path
import re
from threading import Event
import time
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable
from urllib.parse import quote, urlsplit
import uuid

from anyio import CancelScope
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage
from openjiuwen.core.foundation.tool import MCPTool, McpServerConfig, McpToolResult
from openjiuwen.core.foundation.tool.mcp.base import NO_TIMEOUT
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.rails import SkillUseRail

from jiuwenswarm.common.config import get_config
from jiuwenswarm.genesis_workbench import repair_advice
from jiuwenswarm.common.mcp_config import (
    build_mcp_credential_resolver,
    build_mcp_server_config,
    extract_enabled_mcp_server_entries,
    preflight_mcp_server_reachable,
)
from jiuwenswarm.common.paths import get_agent_skills_dir, get_workspace_root_dir
from jiuwenswarm.common.config_persistence import atomic_write
from jiuwenswarm.enterprise.edition import is_enterprise
from jiuwenswarm.genesis_automation.mcp_executor import resolve_workbench_browser_launch
from jiuwenswarm.genesis_workbench.agents import (
    WorkbenchAgentOption,
    instruction_method,
    resolve_workbench_agent,
)
from jiuwenswarm.genesis_workbench.assistants.extension_routes import (
    dispatch_extension_request,
    get_extension_runtime_service,
)
from jiuwenswarm.genesis_workbench.assistants.extension_runtime import ExtensionRuntimeService
from jiuwenswarm.genesis_workbench.assistants.runtime_snapshot_adapter import (
    apply_resolved_assistant_constraints,
)
from jiuwenswarm.genesis_workbench.automation_skill_storage import compiled_skill_root, list_workbench_compiled_skills
from jiuwenswarm.genesis_workbench.datasets import (
    dataset_browser_sources,
    discover_nested_scalar_paths,
    load_dataset,
    save_dataset,
    sensitive_field,
)
from jiuwenswarm.genesis_workbench.models import utc_now_iso
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.execution_contract import RunRequirements, permitted_tools
from jiuwenswarm.genesis_workbench.file_parser import is_ocr_image
from jiuwenswarm.genesis_workbench.history_store import (
    claim_execution,
    ensure_session_binding,
    load_owned_continuation_history_turns,
    load_recent_history_turns,
    read_verified_history_artifact,
    resolve_active_owner_key as _active_owner_key,
    resolve_mentioned_open_tabs,
    snapshot_artifact_evidence,
    validate_session_id,
)
from jiuwenswarm.genesis_workbench.platform_client import get_workbench_platform_client, is_org_catalog_in_backoff
from jiuwenswarm.genesis_workbench.reconciliation import REPORT_MIME_TYPES, find_report
from jiuwenswarm.genesis_workbench.runtime_execution import ExecutionSession, WorkbenchExecution, await_claimed_work
from jiuwenswarm.genesis_workbench.store import get_workbench_store
from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool
from jiuwenswarm.genesis_workbench.multi_source import (
    MultiSourceContext,
    authorize_open_tabs as _ms_authorize_open_tabs,
    prepare_fill_target as _ms_prepare_fill_target,
    resolve_tab_for_plan as _ms_resolve_tab_for_plan,
    run_multi_source_collection as _ms_run_multi_source_collection,
)
from jiuwenswarm.genesis_workbench.resume_ticket import (
    FORM_INSPECT_TIMEOUT_S,
    RESUME_TICKET_PATTERN,
    CrossTabResumeStore,
    CrossTabResumeTicket,
    FormInspectReceipt,
    InspectedTargetForm,
    PendingFormInspect,
)
from jiuwenswarm.genesis_workbench.tab_opening import (
    TAB_ID_PATTERN,
    PendingTabOpen,
    TabChoiceTokenStore,
    TabOpenReceipt,
    compatible_temporary_origins,
    safe_tab_url_path,
    sanitize_open_tabs,
    validate_open_url,
)
from jiuwenswarm.genesis_workbench.workbench_context_rail import WorkbenchContextRail
from jiuwenswarm.genesis_workbench.observed_recipes import (
    ObservedRecipe,
    ObservedRecipeStore,
    SaveObservedRecipeRequest,
    _normalize_url_pathname,
    build_observed_recipe_candidate,
    build_staged_fallback_from_recipe,
    compile_intent_from_recipe,
    match_live_api_for_recipe,
)
from jiuwenswarm.genesis_workbench.callable_flows import (
    CallableFlowEntry,
    CallableFlowProposalStore,
    build_proposal_from_dataset,
    discover_callable_flows,
    extract_mapped_rows_from_dataset,
    format_callable_flows_section,
)
from jiuwenswarm.genesis_workbench.read_sources import SnapshotAdapter
from jiuwenswarm.genesis_workbench.automation_dataset import (
    AutomationDatasetStore,
    export_extracted_xlsx,
)
from jiuwenswarm.genesis_workbench.automation_flow import (
    AutomationRevisionRequest,
    CompileTeachingRequest,
)
from jiuwenswarm.genesis_workbench.automation_runner import (
    AutomationPreflightRequest,
    AutomationRunRequest,
    ConfirmHealRequest,
    ResolveUnknownRowRequest,
    RowLedger,
    UnifiedAutomationRunner,
    UploadDatasetRequest,
)
from jiuwenswarm.genesis_workbench.automation_safety import (
    ConfirmationTokenStore,
    TrialEvidenceStore,
    export_ledger_xlsx,
)
from jiuwenswarm.genesis_workbench.skills_recorder import SaveTeaching
from jiuwenswarm.genesis_workbench.task_lifecycle import ActivationRequest, Lifecycle, VERIFIER
from jiuwenswarm.genesis_workbench.task_entries import FavoriteRequest, set_favorite
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore, RevisionRequest, SaveDraft, Trial, prepare_trial
from jiuwenswarm.genesis_workbench.flow_contract import FlowError, parse_json
from jiuwenswarm.genesis_workbench.task_planning import _unique
from jiuwenswarm.genesis_workbench.task_execution import (
    execute_data,
    execute_mcp,
    inspect_mcp,
    read_budget,
    validate_sources,
)
from jiuwenswarm.genesis_workbench.task_planning import (
    McpRead,
    NavigationTarget,
    PlanningFailure,
    RequirementConflict,
    ReuseRead,
    SourceContractError,
    TabReadPlan,
    TaskIntent,
    TaskPlan,
    api_catalog,
    bind_data_intent,
    digest,
    interpret,
    map_source_error_to_plan_reason,
    summarize_intent_for_progress,
)
from jiuwenswarm.genesis_workbench.verification import TaskContract, TurnEvidence, claims_execution, request_hints
from jiuwenswarm.genesis_workbench.workbench_toolset import (
    DOM_COLLECTION_TIMEOUT_S,
    WorkbenchTurnEventCollector,
    build_workbench_host_tools,
)

if TYPE_CHECKING:
    from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient

logger = logging.getLogger(__name__)

_LAST_DATA_CONTEXT_FILE = "last_data_context.json"


def _read_scalar_dot_path(row: dict[str, Any], path: str) -> Any:
    if path in row:
        val = row[path]
        return None if isinstance(val, (dict, list)) else val
    cur: Any = row
    for seg in path.split("."):
        if not isinstance(cur, dict) or seg not in cur:
            return None
        cur = cur[seg]
    return None if isinstance(cur, (dict, list)) else cur


def _is_populated_scalar(val: Any) -> bool:
    if val is None or isinstance(val, (dict, list)):
        return False
    if isinstance(val, str):
        return bool(val.strip())
    return True


def _extract_reusable_column_profile(
    rows: list[dict[str, Any]],
    *,
    limit: int = 120,
    empty_limit: int = 40,
) -> tuple[list[str], list[str]]:
    """Split top-level and nested scalar columns into populated vs verified all-null (redacting sensitive fields)."""
    candidates: list[str] = []
    seen: set[str] = set()
    scan_all = len(rows) <= 2000
    sample = rows if scan_all else rows[:200]
    for row in sample[:30]:
        if not isinstance(row, dict):
            continue
        for key, val in row.items():
            if not isinstance(key, str) or not key.strip() or key in seen:
                continue
            if isinstance(val, (dict, list)):
                continue
            if not sensitive_field(key):
                seen.add(key)
                candidates.append(key)
    for nested in discover_nested_scalar_paths(sample[:30], limit=limit + empty_limit):
        if nested not in seen and not sensitive_field(nested):
            seen.add(nested)
            candidates.append(nested)

    populated: list[str] = []
    empty: list[str] = []
    for col in candidates:
        if any(isinstance(row, dict) and _is_populated_scalar(_read_scalar_dot_path(row, col)) for row in sample):
            if len(populated) < limit:
                populated.append(col)
        elif scan_all:
            if len(empty) < empty_limit:
                empty.append(col)
        else:
            # Dataset exceeds full-scan threshold: avoid falsely classifying a sparse column as all-empty.
            if len(populated) < limit:
                populated.append(col)
    if not populated and empty:
        return empty[:limit], []
    return populated, empty


def _extract_reusable_scalar_columns(rows: list[dict[str, Any]], *, limit: int = 120) -> list[str]:
    """Return populated top-level and nested scalar columns (redacting sensitive fields)."""
    populated, _ = _extract_reusable_column_profile(rows, limit=limit)
    return populated


def _save_last_data_context(session_dir: Path, summary: dict[str, Any]) -> None:
    """Persist desensitized structural metadata of the latest completed data turn for cross-turn reuse."""
    try:
        path = session_dir / _LAST_DATA_CONTEXT_FILE
        atomic_write(path, json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8"))
    except OSError:
        logger.debug("[workbench] Could not persist last_data_context.json")


def _load_reusable_last_data_summary(
    session_dir: Path,
    in_memory: dict[str, Any] | None,
    *,
    app_id: str,
    allowed_origins: list[str],
) -> dict[str, Any] | None:
    """Load and verify whether the session's prior data turn has a safe, authorized reusable dataset."""
    raw = dict(in_memory) if isinstance(in_memory, dict) else None
    if raw is None:
        path = session_dir / _LAST_DATA_CONTEXT_FILE
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
            except (OSError, ValueError):
                raw = None
    if not raw:
        return None
    if raw.get("app_id") and raw.get("app_id") != app_id:
        return None
    summary = dict(raw)
    ds_id = str(summary.get("source_dataset_id") or "").strip()
    reusable_id: str | None = None
    avail_cols = [
        str(c) for c in (summary.get("available_columns") or [])
        if isinstance(c, str) and c.strip() and not sensitive_field(c)
    ][:120]
    empty_cols = [
        str(c) for c in (summary.get("empty_columns") or [])
        if isinstance(c, str) and c.strip() and not sensitive_field(c)
    ][:40]
    has_split = "empty_columns" in summary
    if ds_id and re.fullmatch(r"ds_[a-f0-9]{32}", ds_id):
        try:
            meta, rows = load_dataset(session_dir, ds_id)
            meta_app = str(meta.get("source_app_id") or "")
            src_url = str(meta.get("source_url") or "").strip()
            src_origin = _web_origin(src_url) if src_url else ""
            origin_ok = not src_origin or not allowed_origins or src_origin in allowed_origins
            if (not meta_app or meta_app == app_id) and origin_ok:
                reusable_id = ds_id
                if rows and (not avail_cols or not has_split):
                    avail_cols, empty_cols = _extract_reusable_column_profile(rows, limit=120)
        except WorkbenchError:
            reusable_id = None
    if reusable_id:
        summary["reusable_dataset_id"] = reusable_id
    else:
        summary.pop("reusable_dataset_id", None)
    summary["available_columns"] = avail_cols
    if empty_cols:
        summary["empty_columns"] = empty_cols
    else:
        summary.pop("empty_columns", None)
    return summary


WORKBENCH_CHANNEL_ID = "workbench"
WORKBENCH_API_PREFIX = "/api/v1/genesis/workbench"
_RUNTIME_DETAIL_KEYS = {
    "WORKBENCH_DESKTOP_BUSY": "workbenchStorage.busy",
    "WORKBENCH_CATALOG_UNAVAILABLE": "workbenchRuntime.catalogUnavailable",
    "WORKBENCH_REPAIR_UNAVAILABLE": "workbenchProbe.unavailable",
    "WORKBENCH_ACTIVATION_CHANGED": "workbenchSkills.changed",
    "WORKBENCH_DRAFT_INVALID": "workbenchDraft.invalid",
    "WORKBENCH_REQUEST_CONFLICT": "workbenchPlan.requestConflict",
    "WORKBENCH_RUN_INVALID": "workbenchPlan.parameters",
    "WORKBENCH_DEFINITION_INVALID": "workbenchPlan.parameters",
    "WORKBENCH_STATE_CHANGED": "workbenchPlan.evidenceMissing",
    "WORKBENCH_EVIDENCE_CHANGED": "workbenchPlan.evidenceMissing",
    "WORKBENCH_ARTIFACT_CHANGED": "workbenchPlan.evidenceMissing",
    "WORKBENCH_REQUIREMENTS_UNMET": "workbenchVerification.unmet",
    "SKILL_VERSION_CHANGED": "workbenchPlan.expired",
    "INVALID_WORKBENCH_REQUEST": "workbenchPlan.requestConflict",
}
_MAX_SESSIONS = 16
_SESSION_IDLE_TTL_S = 30 * 60
_APPROVAL_TIMEOUT_S = 180.0
_TAB_OPEN_TIMEOUT_S = 45.0
_SSE_HEARTBEAT_S = 15.0
_MAX_TURN_ITERATIONS = 100
_BROWSER_CONNECT_TIMEOUT_S = 30
_BROWSER_LIST_TOOLS_TIMEOUT_S = 15
_DISCOVER_SETTLE_INTERVAL_S = 1.2
_DISCOVER_SETTLE_MAX_RETRIES = 2
_INTERNAL_BROWSER_TOOLS = frozenset({
    "workbench_switch_target",
    "workbench_follow_visible_link",
    "workbench_list_visible_links",
    "workbench_nav_scan",
    "workbench_nav_act",
    "workbench_nav_verify",
    "workbench_nav_shot",
    "workbench_reload_current_page",
    "workbench_read_visible_table",
    "workbench_list_apis",
    "workbench_inspect_api_schema",
    "workbench_export_api_data",
    "workbench_page_profile",
    "workbench_frame_snapshot",
    "workbench_frame_click",
    "workbench_capture_api",
    "workbench_collect_paginated_table",
    "workbench_capture_screenshot_data",
})
_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_.-]+")
_PAGE_ACTION_FAST_HINT_RE = re.compile(r"打开|进入|点击|跳转|切换|菜单|页面|填写|表单|填报|\b(?:open|click|navigate|fill|menu|page)\b", re.IGNORECASE)
_TAB_ID_RE = re.compile(TAB_ID_PATTERN)
_PRIOR_HISTORY_LIMIT = 12
_TOOL_FRIENDLY_LABELS: dict[str, str] = {
    "browser_snapshot": "读取页面快照",
    "browser_click": "点击页面控件",
    "browser_type": "输入文本",
    "browser_fill_form": "填写表单",
    "browser_find": "定位页面元素",
    "browser_navigate": "打开页面",
    "browser_navigate_back": "返回上一页",
    "browser_press_key": "按键操作",
    "browser_hover": "悬停控件",
    "browser_select_option": "选择下拉项",
    "browser_scroll": "滚动页面",
    "browser_wait_for": "等待页面加载",
    "browser_resize": "调整视口尺寸",
    "browser_network_requests": "查看接口请求列表",
    "browser_network_request": "查看接口请求详情",
    "browser_take_screenshot": "截取当前页面",
    "workbench_inspect_page": "侦察页面结构与接口",
    "workbench_visual_inspect": "视觉观察当前页面",
    "workbench_capture_api_dataset": "采集接口数据集",
    "workbench_capture_visible_table": "采集页面表格",
    "workbench_combine_datasets": "合并多页数据集",
    "workbench_analyze_dataset": "统计分析数据集",
    "workbench_count_dataset": "汇总统计数据集",
    "workbench_query_dataset": "查询数据集",
    "workbench_inspect_dataset": "检视数据集样本",
    "workbench_list_datasets": "查看已采集数据集",
    "workbench_render_chart": "生成可视化图表",
    "workbench_reconcile_datasets": "双系统数据核对",
    "workbench_generate_reconciliation_reports": "生成核对报告",
    "workbench_deliver_file": "交付生成文件",
    "workbench_open_tab": "打开联动标签页",
    "workbench_list_page_links": "提取页面链接",
    "workbench_follow_link": "进入页面链接",
    "workbench_nav_scan": "识别页面菜单",
    "workbench_nav_act": "执行菜单操作",
    "workbench_nav_verify": "核对到达页面",
    "workbench_nav_shot": "截取导航区域",
    "workbench_frame_click": "点击子框架控件",
    "workbench_list_read_targets": "查看已授权目标",
    "workbench_import_downloaded_file": "解析下载表格文件",
    "workbench_ocr_image_attachment": "识别图片文字",
    "run_workbench_automation_skill": "执行自动化技能",
    "skill_tool": "加载技能说明",
}
_PAGE_ACTIVITY_TOOLS = frozenset({
    "workbench_inspect_page",
    "workbench_visual_inspect",
    "workbench_capture_api_dataset",
    "workbench_capture_visible_table",
    "workbench_open_tab",
    "workbench_list_page_links",
    "workbench_follow_link",
    "workbench_frame_click",
    "run_workbench_automation_skill",
})
_UNCHECKED_BROWSER_EFFECTS = frozenset({
    "browser_click", "browser_type", "browser_fill_form", "browser_press_key", "browser_select_option", "workbench_frame_click",
})
_BROWSER_STEP_PERMISSIONS = {
    "browser_click": "click", "browser_type": "fill", "browser_fill_form": "fill",
    "browser_press_key": "click", "browser_select_option": "fill", "browser_navigate": "navigate",
    "browser_navigate_back": "go_back", "browser_wait_for": "wait", "browser_take_screenshot": "capture_screenshot",
}


class _TurnStageTracker:
    """Emit paired host-owned turn.stage events so progress is always visible and cleanly closed."""

    def __init__(self, emit_fn: Callable[[str, dict[str, Any]], None]) -> None:
        self._emit = emit_fn
        self._active_id: str | None = None
        self._active_label: str = ""
        self._started_at: float = 0.0

    def start(self, stage_id: str, label: str, detail: str = "") -> None:
        if self._active_id is not None:
            self.finish("done")
        self._active_id = stage_id
        self._active_label = label
        self._started_at = time.monotonic()
        self._emit(
            "turn.stage",
            {
                "stage_id": stage_id,
                "status": "running",
                "label": label,
                **({"detail": detail} if detail else {}),
            },
        )

    def update(self, detail: str, label: str | None = None) -> None:
        if self._active_id is None:
            return
        if label:
            self._active_label = label
        payload: dict[str, Any] = {
            "stage_id": self._active_id,
            "status": "running",
            "label": self._active_label,
        }
        if detail:
            payload["detail"] = detail
        self._emit("turn.stage", payload)

    def finish(self, status: str = "done", detail: str = "") -> None:
        if self._active_id is None:
            return
        duration_ms = max(0, int((time.monotonic() - self._started_at) * 1000))
        payload: dict[str, Any] = {
            "stage_id": self._active_id,
            "status": status,
            "label": self._active_label,
            "duration_ms": duration_ms,
        }
        if detail:
            payload["detail"] = detail
        self._active_id = None
        self._active_label = ""
        self._emit("turn.stage", payload)


def _parse_browser_json_payload(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if 0 <= start < end:
        try:
            parsed = json.loads(text[start:end + 1])
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _merge_profile_api_alignments(
    apis_raw: list[Any],
    profile_apis: list[Any],
) -> list[dict[str, Any]]:
    """Enrich list_apis entries with host-computed local tableAlignment metadata from page_profile."""
    by_req_id: dict[str, dict[str, Any]] = {}
    by_method_path: dict[tuple[str, str], dict[str, Any]] = {}
    for prof in profile_apis:
        if not isinstance(prof, dict):
            continue
        rid = str(prof.get("reqId") or "")
        if rid:
            by_req_id[rid] = prof
        key = (str(prof.get("method") or "").upper(), str(prof.get("urlPath") or ""))
        if key[1] and key not in by_method_path:
            by_method_path[key] = prof

    merged: list[dict[str, Any]] = []
    for item in apis_raw:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("reqId") or "")
        key = (str(item.get("method") or "").upper(), str(item.get("urlPath") or ""))
        prof = by_req_id.get(rid) or by_method_path.get(key)
        if not prof:
            merged.append(item)
            continue
        enriched = dict(item)
        for field in ("tableAlignment", "populatedKeyCount", "observedKeyCount", "schemaTruncated", "nonScalarKeys"):
            if field not in enriched and field in prof:
                enriched[field] = prof[field]
        merged.append(enriched)
    return merged


_SURFACED_COLLECTION_REASON_KEYS = frozenset({
    "COLLECTION_TIMEOUT",
    "COLLECTION_INTERRUPTED",
    "COLLECTION_AUTH_EXPIRED",
    "COLLECTION_SOURCE_REJECTED",
    "COLLECTION_DATA_CHANGED",
    "COLLECTION_TOTAL_CONFLICT",
    "COLLECTION_RESPONSE_INVALID",
    "COLLECTION_START_REQUIRED",
    "COLLECTION_KEY_REQUIRED",
    "COLLECTION_PAGE_GAP",
    "COLLECTION_PAGE_EVIDENCE_LOST",
    "PAGE_LIMIT_REACHED",
    "ROW_LIMIT_REACHED",
    "API_CAPTURE_LIMIT",
    "API_RECORD_NOT_FOUND",
    "PAGES_MISSING",
    "ROW_COUNT_CONFLICT",
    "WORKBENCH_PAGE_CHANGED",
    "WORKBENCH_PAGE_MISMATCH",
    "WORKBENCH_REPLAY_NOT_ALLOWED",
    "WORKBENCH_TARGET_UNVERIFIED",
    "POST_PAGINATION_BLOCKED",
    "NO_PAGE_PROGRESS",
    "NEXT_CLICK_FAILED",
    "REQUIRES_HUMAN_CONFIRMATION",
    "TABLE_READ_LIMIT",
    "DATASET_BUDGET_EXCEEDED",
    "DATASET_DISK_LOW",
    "DATASET_SESSION_LIMIT",
    "FULL_SCOPE_UNVERIFIED",
})


def _open_nav_memory(owner_key: str, app_id: str) -> Any:
    """Open persistent navigation memory when ``WORKPAL_NAV_MEMORY`` is enabled."""
    from jiuwenswarm.genesis_workbench.navigation import NavMemoryStore, memory_enabled

    if not memory_enabled() or not owner_key or not app_id:
        return None
    try:
        return NavMemoryStore(get_workspace_root_dir(), owner_key=owner_key, app_id=app_id)
    except WorkbenchError:
        return None


async def _run_guided_navigation(
    collector: WorkbenchTurnEventCollector,
    navigation: NavigationTarget,
    *,
    planner_model: Any = None,
    prompt: str = "",
    diag_context: dict[str, str] | None = None,
    mode: str = "interactive",
    tab_id: str | None = None,
    session_decisions: Any = None,
    authorized_override: bool = False,
    memory: Any = None,
    origin: str = "",
    expected_fingerprint: Any = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Open ``navigation.menu_path`` through the navigation engine; contract unchanged."""
    from jiuwenswarm.genesis_workbench.navigation import run_guided_navigation

    result = await run_guided_navigation(
        collector,
        list(navigation.menu_path),
        mode=mode,
        planner_model=planner_model,
        prompt=prompt,
        diag_context=diag_context,
        tab_id=tab_id,
        session_decisions=session_decisions,
        authorized_override=authorized_override,
        memory=memory,
        origin=origin,
        expected_fingerprint=expected_fingerprint,
    )
    return result.as_tuple()


def _classify_tool_span(raw_tool_name: str) -> tuple[str, str, str]:
    """Classify a tool call into (kind, short_name, friendly_label) for UI span display."""
    raw = str(raw_tool_name or "").strip()
    has_namespace = "__" in raw
    short_name = raw.rsplit("__", 1)[-1] if has_namespace else raw
    if short_name.startswith("browser_"):
        kind = "browser"
    elif has_namespace and not raw.startswith("workbench_browser"):
        kind = "mcp"
    else:
        kind = "tool"
    label = _TOOL_FRIENDLY_LABELS.get(short_name) or short_name or "执行工具"
    return kind, short_name, label


def _parse_tool_args_obj(raw_args: Any) -> Any:
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return None
        try:
            return json.loads(stripped)
        except ValueError:
            return stripped
    return raw_args


def _summarize_tool_args(raw_args: Any) -> tuple[str, str]:
    """Build (compact_preview, bounded_detail) strings for tool span display."""
    parsed = _parse_tool_args_obj(raw_args)
    if parsed is None or parsed == {} or parsed == []:
        return "", ""
    if isinstance(parsed, dict):
        pairs: list[str] = []
        for key, value in parsed.items():
            if value is None or value == "" or value == [] or value == {}:
                continue
            val_str = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            if "base64," in val_str and len(val_str) > 120:
                val_str = "<binary>"
            compact_val = re.sub(r"\s+", " ", val_str).strip()
            if len(compact_val) > 48:
                compact_val = compact_val[:47] + "…"
            pairs.append(f"{key}={compact_val}")
            if len(pairs) >= 3:
                break
        preview = " · ".join(pairs)[:110]
        try:
            full = json.dumps(parsed, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            full = str(parsed)
        if len(full) > 900:
            full = full[:899] + "…"
        return preview, full
    text = re.sub(r"\s+", " ", str(parsed)).strip()
    return text[:110], text[:900]


def _summarize_tool_result(raw_result: Any) -> tuple[bool, str, str]:
    """Extract (succeeded, compact_preview, bounded_detail) from a tool execution result."""
    succeeded = True
    text = ""
    if isinstance(raw_result, dict):
        if raw_result.get("isError") is True or raw_result.get("ok") is False or raw_result.get("success") is False or raw_result.get("error"):
            succeeded = False
        inner = raw_result.get("result") if "result" in raw_result else raw_result
        if isinstance(inner, str):
            text = inner
        else:
            try:
                text = json.dumps(inner, ensure_ascii=False)
            except (TypeError, ValueError):
                text = str(inner)
    elif raw_result is not None:
        if getattr(raw_result, "success", None) is False or getattr(raw_result, "isError", False) is True:
            succeeded = False
        for attr in ("content", "result", "output", "data", "error"):
            val = getattr(raw_result, attr, None)
            if val is not None and val != "":
                text = val if isinstance(val, str) else str(val)
                break
        if not text:
            text = str(raw_result)
    if text.lstrip().startswith("{"):
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and (
            payload.get("isError") is True or payload.get("ok") is False or payload.get("success") is False or payload.get("error")
        ):
            succeeded = False
    cleaned = re.sub(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+", "<image>", text).strip()
    compact = re.sub(r"\s+", " ", cleaned)
    preview = (compact[:139] + "…") if len(compact) > 140 else compact
    detail = (cleaned[:1199] + "…") if len(cleaned) > 1200 else cleaned
    return succeeded, preview, detail


def _format_prior_history_turn(turn: dict[str, Any]) -> str:
    """Format a compact persisted turn into plain text for ContextEngine seeding."""
    parts: list[str] = []
    content = str(turn.get("content") or "").strip()[:1600]
    if content:
        parts.append(f"[历史参考] {content}" if turn.get("continued") else content)
    steps = str(turn.get("steps") or "").strip()[:320]
    if steps:
        parts.append(f"[执行步骤: {steps}]")
    raw_files = turn.get("files")
    if isinstance(raw_files, list):
        files = [str(f).strip() for f in raw_files[:6] if str(f).strip()]
        if files:
            parts.append(f"[文件: {', '.join(files)}]")
    return "\n".join(parts)


def _build_seed_messages_from_history(
    prior_history: list[dict[str, Any]],
) -> list[UserMessage | AssistantMessage]:
    """Convert persisted disk turns into strictly alternating chat messages for cold-start seeding."""
    normalized: list[tuple[str, str]] = []
    for turn in prior_history:
        if not isinstance(turn, dict):
            continue
        role = str(turn.get("role") or "").strip()
        if role not in {"user", "assistant"}:
            continue
        text = _format_prior_history_turn(turn)
        if not text:
            continue
        if not normalized and role != "user":
            # Drop leading assistant turns sliced from the middle of a longer session.
            continue
        if normalized and normalized[-1][0] == role:
            prev_role, prev_text = normalized[-1]
            normalized[-1] = (prev_role, f"{prev_text}\n\n{text}")
        else:
            normalized.append((role, text))
    if not normalized:
        return []
    if normalized[-1][0] == "user":
        normalized.append(("assistant", "（上一轮未完成回复）"))
    return [
        UserMessage(content=text) if role == "user" else AssistantMessage(content=text)
        for role, text in normalized
    ]


def _sanitize_session_id(raw: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", str(raw or "").strip()).strip("_.")[:80]
    return cleaned or f"wb_{uuid.uuid4().hex[:12]}"


_DIAG_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_DIAG_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_DIAG_SECRET_KV_RE = re.compile(
    r"(?i)(['\"]?(?:authorization|cookie|set-cookie|token|access_token|refresh_token|id_token|api[_-]?key|secret|password|passwd|session[_-]?id)['\"]?\s*[:=]\s*)(?:'[^']*'|\"[^\"]*\"|[^\s,;}\]]+)",
)
_DIAG_WIN_PATH_RE = re.compile(r"(?i)\b[a-z]:\\(?:[^\\/:*?\"<>|\r\n]+\\)*[^\\/:*?\"<>|\r\n]*")
_DIAG_POSIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9:/])/(?:Users|home|root|var|tmp|etc|opt|mnt)/[^\s'\",;)}\]]+")


def _safe_diag_id(raw: Any, *, max_len: int = 80) -> str:
    cleaned = _DIAG_ID_RE.sub("", str(raw or "").strip())
    return cleaned[:max_len]


def _sanitize_diag_text(value: Any, *, max_len: int = 240) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return ""
    text = _DIAG_BEARER_RE.sub(r"\1 REDACTED", text)
    text = _DIAG_SECRET_KV_RE.sub(r"\1REDACTED", text)
    text = _DIAG_WIN_PATH_RE.sub("[PATH]", text)
    text = _DIAG_POSIX_PATH_RE.sub("[PATH]", text)
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def _log_workbench_diag(
    *,
    level: int = logging.WARNING,
    session_id: str,
    turn_id: str = "",
    req_id: str = "",
    stage: str,
    reason: str,
    exc: BaseException | None = None,
    duration_ms: int | None = None,
) -> None:
    exc_summary = "-"
    if exc is not None:
        detail = _sanitize_diag_text(exc)
        exc_summary = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
    logger.log(
        level,
        "[workbench.diag] session=%s turn=%s req=%s stage=%s reason=%s exc=%s ms=%s",
        _safe_diag_id(session_id) or "-",
        _safe_diag_id(turn_id) or "-",
        _safe_diag_id(req_id) or "-",
        _safe_diag_id(stage) or "-",
        _sanitize_diag_text(reason, max_len=120) or "-",
        exc_summary,
        duration_ms if duration_ms is not None else "-",
    )


def _sse_frame(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _try_expand_truncated_api_schema(
    collector: WorkbenchTurnEventCollector,
    ctx: dict[str, Any],
    *,
    keyword_hints: list[str] | None = None,
    diag_ctx: dict[str, str] | None = None,
    expanded_req_ids: set[str] | None = None,
) -> bool:
    """Host-private, single-shot on-demand schema expansion for truncated wide-table APIs (>120 cols or >5 list APIs)."""
    if collector.read_registered_browser is None:
        return False
    apis = ctx.get("apis")
    if not isinstance(apis, list) or not apis:
        return False
    already = expanded_req_ids if expanded_req_ids is not None else set()
    truncated_indices = [
        idx
        for idx, item in enumerate(apis)
        if isinstance(item, dict)
        and item.get("schemaTruncated") is True
        and isinstance(item.get("reqId"), str)
        and item["reqId"].strip()
        and item["reqId"].strip() not in already
    ]
    if not truncated_indices:
        return False
    truncated_indices.sort(
        key=lambda i: (
            int((apis[i].get("tableAlignment") or {}).get("matchedColumns") or 0),
            1 if int(apis[i].get("itemCount") or 0) > 0 else 0,
            int(apis[i].get("observedKeyCount") or 0),
        ),
        reverse=True,
    )
    target_idx = truncated_indices[0]
    target_api = apis[target_idx]
    req_id = str(target_api["reqId"]).strip()
    api_tab_id = str(target_api.get("tab_id") or "").strip()
    already.add(req_id)

    is_secondary = bool(api_tab_id and collector.context_tab_id and api_tab_id != collector.context_tab_id)
    if is_secondary and collector.read_secondary_browser is None:
        return False

    clean_hints = [
        str(h).strip()[:40]
        for h in (keyword_hints or [])
        if isinstance(h, str) and str(h).strip() and not sensitive_field(str(h))
    ][:6]
    args: dict[str, Any] = {"req_id": req_id}
    if clean_hints:
        args["keyword"] = " ".join(clean_hints)

    t0 = time.monotonic()
    try:
        async with collector.browser_read_lock:
            if is_secondary:
                sec_res = await asyncio.wait_for(
                    collector.read_secondary_browser(api_tab_id, "workbench_inspect_api_schema", args),
                    timeout=6.0,
                )
                if sec_res is None:
                    return False
                ok, raw_txt = sec_res
            else:
                ok, raw_txt = await asyncio.wait_for(
                    collector.read_registered_browser("workbench_inspect_api_schema", args),
                    timeout=6.0,
                )
    except Exception as exc:
        if diag_ctx:
            _log_workbench_diag(
                level=logging.WARNING,
                session_id=diag_ctx.get("session", ""),
                turn_id=diag_ctx.get("turn", ""),
                req_id=diag_ctx.get("req", ""),
                stage="schema_expand",
                reason=f"req_id={req_id} failed",
                exc=exc,
                duration_ms=int((time.monotonic() - t0) * 1000),
            )
        return False
    if not ok:
        return False
    payload = _parse_browser_json_payload(raw_txt)
    if not isinstance(payload, dict) or payload.get("error"):
        return False
    raw_keys = payload.get("sampleKeys")
    if not isinstance(raw_keys, list) or not raw_keys:
        return False
    before_keys = [str(k) for k in (target_api.get("sampleKeys") or []) if isinstance(k, str)]
    before_set = set(before_keys)
    clean_keys: list[str] = []
    seen: set[str] = set()
    for raw_k in raw_keys:
        if not isinstance(raw_k, str):
            continue
        k = raw_k.strip()[:120]
        if not k or k in seen or sensitive_field(k):
            continue
        seen.add(k)
        clean_keys.append(k)
        if len(clean_keys) >= 400:
            break
    if not (set(clean_keys) - before_set):
        return False

    # Enforce strict <= 36KB JSON budget on ctx before replacing sampleKeys.
    candidate_api = {
        **target_api,
        "sampleKeys": clean_keys,
        "schemaTruncated": bool(payload.get("schemaTruncated")),
    }
    if isinstance(payload.get("observedKeyCount"), int) and payload["observedKeyCount"] > 0:
        candidate_api["observedKeyCount"] = payload["observedKeyCount"]
    if isinstance(payload.get("populatedKeyCount"), int) and payload["populatedKeyCount"] >= 0:
        candidate_api["populatedKeyCount"] = payload["populatedKeyCount"]
    raw_non_scalar = payload.get("nonScalarKeys")
    if isinstance(raw_non_scalar, list):
        safe_ns = [
            str(k).strip()[:120]
            for k in raw_non_scalar[:16]
            if isinstance(k, str) and str(k).strip() and not sensitive_field(str(k))
        ]
        if safe_ns:
            candidate_api["nonScalarKeys"] = safe_ns
    trial_apis = [*apis[:target_idx], candidate_api, *apis[target_idx + 1:]]
    while len(candidate_api["sampleKeys"]) > len(before_keys):
        size_bytes = len(json.dumps({**ctx, "apis": trial_apis}, ensure_ascii=False).encode("utf-8"))
        if size_bytes <= 36_000:
            break
        candidate_api["sampleKeys"] = candidate_api["sampleKeys"][:-20]
        candidate_api["schemaTruncated"] = True
    if not (set(candidate_api["sampleKeys"]) - before_set):
        return False

    ctx["apis"] = trial_apis
    if diag_ctx:
        _log_workbench_diag(
            level=logging.INFO,
            session_id=diag_ctx.get("session", ""),
            turn_id=diag_ctx.get("turn", ""),
            req_id=diag_ctx.get("req", ""),
            stage="schema_expand",
            reason=(
                f"req_id={req_id} before={len(before_keys)} after={len(candidate_api['sampleKeys'])} "
                f"truncated={int(bool(candidate_api.get('schemaTruncated')))}"
            ),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
    return True


def _append_turn_event(
    session_dir: Path, turn_id: str, event: str, mode: str,
    artifacts: list[dict[str, Any]] | None = None,
    receipt_digest: str | None = None,
) -> int:
    record = {"turn_id": turn_id, "event": event, "mode": mode, "timestamp": time.time()}
    if receipt_digest:
        record["receipt_digest"] = receipt_digest
    if artifacts:
        digests = snapshot_artifact_evidence(session_dir, artifacts)
        if event == "turn.done" and any(
            item.get("delivery_sha256") and digests.get(item.get("checked_artifact_ref")) != item["delivery_sha256"]
            for item in artifacts
        ):
            raise WorkbenchError(409, "WORKBENCH_ARTIFACT_CHANGED", "交付文件已变化，请重新生成。")
        record["artifact_digests"] = digests
    with (session_dir / "turns.jsonl").open("ab") as handle:
        offset = handle.tell()
        handle.write(json.dumps(record, ensure_ascii=False).encode() + b"\n")
        return offset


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


def _authorize_dataset_sources(
    session_dir: Path,
    app_id: str,
    agent: WorkbenchAgentOption,
    dataset_ids: list[str],
    *,
    known_app_origins: list[str] | None = None,
) -> dict[str, list[str]]:
    sources = dataset_browser_sources(session_dir, dataset_ids)
    refs = [{"app_id": target} for target in sorted(sources) if target != app_id]
    if not refs and known_app_origins is not None:
        current = {app_id: list(known_app_origins)}
    else:
        current = _resolve_read_targets(app_id, refs, agent, True)
    origins_by_source = {target: sorted({_web_origin(url) for url in urls}) for target, urls in sources.items()}
    if any(not all(origins) or not set(origins).issubset(current.get(target, []))
           for target, origins in origins_by_source.items()):
        raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "数据集来源的应用权限已变化")
    return origins_by_source


_TRANSIENT_CATALOG_ERROR_CODES = frozenset({
    "PLATFORM_UNREACHABLE",
    "PLATFORM_INVALID_RESPONSE",
    "TOKEN_UNAVAILABLE",
})


def _is_transient_catalog_error(error: Any) -> bool:
    if not isinstance(error, dict):
        return False
    code = str(error.get("code") or "").strip()
    return code in _TRANSIENT_CATALOG_ERROR_CODES or code.startswith("PLATFORM_HTTP_5")


def _resolve_read_targets(
    app_id: str, referenced_tabs: list[Any], agent: WorkbenchAgentOption, require_current_catalog: bool = False,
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
        catalog: dict[str, Any] | None = None
        try:
            platform = get_workbench_platform_client()
            catalog = platform.get_org_apps(force_refresh=True) if require_current_catalog else platform.get_org_apps()
        except Exception as exc:
            logger.debug("[workbench] Organization catalog unavailable (%s)", type(exc).__name__)
        if isinstance(catalog, dict) and catalog.get("authenticated"):
            if require_current_catalog and _is_transient_catalog_error(catalog.get("error")):
                raise WorkbenchError(
                    503,
                    "WORKBENCH_CATALOG_UNAVAILABLE",
                    "暂时无法连接启元平台应用目录以核验应用权限，请稍后重试",
                )
            if not require_current_catalog or (catalog.get("sync_source") == "platform" and not catalog.get("error")):
                for item in catalog.get("apps") or []:
                    if isinstance(item, dict) and item.get("app_id") in selected:
                        urls.setdefault(item["app_id"], item.get("url", ""))

    allowed = {_web_origin(url) for url in agent.allowed_origins or []}
    targets = {}
    for target, url in urls.items():
        target_origin = _web_origin(url)
        if target_origin and (not allowed or target_origin in allowed):
            targets[target] = [target_origin]
    return targets


def _list_catalog_apps(
    agent: WorkbenchAgentOption,
) -> tuple[list[dict[str, str]], dict[str, list[str]], dict[str, str]]:
    """List accessible personal and org catalog apps filtered by expert allowed_origins."""
    allowed = {_web_origin(url) for url in agent.allowed_origins or []}
    entries: list[dict[str, str]] = []
    origins_map: dict[str, list[str]] = {}
    titles_map: dict[str, str] = {}

    def _register(app_id: Any, title: Any, url: Any) -> None:
        if not isinstance(app_id, str) or not 0 < len(app_id) <= 80 or app_id in origins_map:
            return
        target_origin = _web_origin(url)
        if not target_origin or (allowed and target_origin not in allowed):
            return
        clean_title = str(title or app_id).strip()[:80] or app_id
        origins_map[app_id] = [target_origin]
        titles_map[app_id] = clean_title
        if len(entries) < 40:
            entries.append({"app_id": app_id, "title": clean_title, "origin": target_origin})

    try:
        for app in get_workbench_store().list_personal_apps():
            _register(
                getattr(app, "app_id", None),
                getattr(app, "name", None) or getattr(app, "title", None),
                getattr(app, "url", None),
            )
    except (OSError, ValueError):
        pass
    try:
        catalog = get_workbench_platform_client().get_org_apps()
        if isinstance(catalog, dict) and catalog.get("authenticated"):
            for item in catalog.get("apps") or []:
                if isinstance(item, dict):
                    _register(item.get("app_id"), item.get("name") or item.get("title"), item.get("url"))
    except Exception as exc:
        logger.debug("[workbench] Organization catalog unavailable (%s)", type(exc).__name__)
    return entries, origins_map, titles_map


def _resolve_methods(slugs: list[str], root: Path, override: Path | None) -> dict[str, str]:
    methods = {}
    workflows = compiled_skill_root(override)
    for slug in dict.fromkeys(slugs):
        method = instruction_method(root, slug)
        if method and (workflows == root or not (workflows / slug).exists()):
            methods[slug] = method[0]
    return methods


def _load_explicit_skill_body(skill_slug: str, skills_dir: Path, revision: str) -> str:
    method = instruction_method(skills_dir, skill_slug)
    return method[1] if method and method[0] == revision else ""


def _list_app_skills_catalog(app_id: str, skills_dir: Path | None) -> list[dict[str, Any]]:
    return [
        item for item in list_workbench_compiled_skills(skills_dir)
        if app_id and item.get("app_id") == app_id and item.get("admission_version") == 1
        and item.get("enabled_for_chat") is True and item.get("trigger_policy") == "auto"
    ]


@dataclass
class _PendingApproval:
    approval_id: str
    wb_session_id: str
    label: str
    turn_id: str = ""
    event: asyncio.Event = field(default_factory=asyncio.Event)
    decision: str = "abort"
    created_at: float = field(default_factory=time.monotonic)


async def _invoke_pagination(browser_client: BrowserMoveStdioClient, tool: MCPTool, args: dict[str, Any]) -> Any:
    """Use the host deadline and stop the local loop when its caller goes away."""
    try:
        return await tool.invoke(args, timeout=DOM_COLLECTION_TIMEOUT_S)
    except (asyncio.CancelledError, Exception):
        # The stdio SDK can discard a cancelled response without notifying the
        # server. Closing this tab's transport also aborts its active pager.
        with CancelScope(shield=True):
            try:
                await browser_client.disconnect(timeout=5)
            except Exception:
                logger.warning("[workbench_runtime] Pagination disconnect failed", exc_info=True)
        raise


def _authorize_open_tabs(
    app_id: str,
    raw_open_tabs: list[dict[str, str]],
    agent: WorkbenchAgentOption,
    *,
    context_tab_id: str | None = None,
    require_current_catalog: bool = True,
) -> tuple[list[dict[str, str]], dict[str, list[str]]]:
    """Zero-trust server-side authorization of client-reported open tabs."""
    return _ms_authorize_open_tabs(
        app_id,
        raw_open_tabs,
        agent,
        resolve_read_targets=_resolve_read_targets,
        web_origin=_web_origin,
        context_tab_id=context_tab_id,
        require_current_catalog=require_current_catalog,
    )


_WorkbenchBrowserRouter = WorkbenchBrowserPool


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
    planner_model: Any = None
    pending_plan: TaskPlan | None = None
    mcp_servers: tuple[str, ...] = ()
    collector: WorkbenchTurnEventCollector | None = None
    active_task: asyncio.Task[None] | None = None
    active_turn_id: str | None = None
    active_cancel_event: Event | None = None
    pending_tab_open: PendingTabOpen | None = None
    pending_form_inspect: PendingFormInspect | None = None
    last_used: float = field(default_factory=time.monotonic)
    verification_only: bool = False
    declared_skills: tuple[str, ...] = ()
    method_revisions: tuple[str, ...] = ()
    bound: bool = False
    skills_version: int = 0
    loaded_capabilities: dict[str, int] = field(default_factory=dict)
    browser_mcp: McpServerConfig | None = None
    last_data_summary: dict[str, Any] | None = None
    browser_client: BrowserMoveStdioClient | None = None
    browser_router: _WorkbenchBrowserRouter | None = None
    context_tab_id: str | None = None
    fallback_prior_history: list[dict[str, Any]] = field(default_factory=list)
    continued_from_session_id: str | None = None
    continued_history_active: bool = False
    nav_tokens: Any = field(default=None)
    tab_tokens: TabChoiceTokenStore | None = field(default=None)
    resume_tickets: CrossTabResumeStore | None = field(default=None)
    cached_model_entry: dict[str, Any] | None = None
    cached_model_zone: str = "unknown"

    def get_nav_tokens(self) -> Any:
        if self.nav_tokens is None:
            from jiuwenswarm.genesis_workbench.navigation.ask import NavTokenStore

            self.nav_tokens = NavTokenStore()
        return self.nav_tokens

    def get_tab_tokens(self) -> TabChoiceTokenStore:
        if self.tab_tokens is None:
            self.tab_tokens = TabChoiceTokenStore()
        return self.tab_tokens

    def get_resume_tickets(self) -> CrossTabResumeStore:
        if self.resume_tickets is None:
            self.resume_tickets = CrossTabResumeStore()
        return self.resume_tickets


class WorkbenchRuntimeBridge:
    """Isolated runtime manager hosting workbench DeepAgent sessions inside agent_server."""

    def __init__(
        self, *, skills_dir: Path | None = None, read_adapters: tuple[SnapshotAdapter, ...] = (),
    ) -> None:
        self._skills_dir = skills_dir
        self._sessions: OrderedDict[str, _WorkbenchSessionEntry] = OrderedDict()
        self._retiring_sessions: set[str] = set()
        self._approvals: dict[str, _PendingApproval] = {}
        self._skills_epoch: int = 1
        self.execution = WorkbenchExecution(
            lambda: _active_owner_key(), lambda agent_id: resolve_workbench_agent(agent_id),
            lambda app_id, agent: _resolve_read_targets(app_id, [], agent, True).get(app_id, []),
            self._skills_dir,
            cached_origins_for=lambda app_id, agent: _resolve_read_targets(app_id, [], agent, False).get(app_id, []),
            authorize_sources=_authorize_dataset_sources,
        )
        self.execution.read_adapters = read_adapters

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

    def _owned_existing_workspace(self, session_id: str, owner_key: str) -> tuple[Path, dict[str, Any]]:
        if not session_id or _sanitize_session_id(session_id) != session_id:
            raise WorkbenchError(404, "WORKBENCH_SESSION_UNAVAILABLE", "找不到当前账号的工作台会话")
        root = (get_workspace_root_dir() / "workbench_sessions").resolve()
        directory = root / session_id
        binding_path = directory / "binding.json"
        try:
            if binding_path.resolve(strict=True) != binding_path:
                raise ValueError("Invalid Workbench session path")
            binding = json.loads(binding_path.read_text(encoding="utf-8"))
            if not isinstance(binding, dict) or binding.get("owner") != owner_key:
                raise ValueError("Incorrect Workbench session owner")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            raise WorkbenchError(404, "WORKBENCH_SESSION_UNAVAILABLE", "找不到当前账号的工作台会话") from exc
        return directory, binding

    def prepare_report_handoff(self, session_id: str, requested: list[Any]) -> dict[str, Any]:
        """Prepare a batch of already published reports for an explicit local draft transfer."""
        if not 1 <= len(requested) <= 5:
            raise WorkbenchError(400, "INVALID_HANDOFF_SELECTION", "请选择 1 至 5 份报告")
        owner = _active_owner_key()
        directory, binding = self._owned_existing_workspace(session_id, owner)
        bound_session = self.execution.authorize_history(session_id, owner) if binding.get("session_instance_id") else None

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
            if bound_session is not None:
                _authorize_dataset_sources(
                    directory, bound_session.binding["app_id"],
                    resolve_workbench_agent(bound_session.binding["agent_id"]), [dataset_id],
                )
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
        if entry.active_cancel_event is not None:
            entry.active_cancel_event.set()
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

    @staticmethod
    async def _release_browser_turn(entry: _WorkbenchSessionEntry) -> None:
        if entry.browser_router is not None:
            await entry.browser_router.close_secondary()
        if entry.browser_client is not None:
            await entry.browser_client.disconnect(timeout=5)

    async def _close_agent(self, entry: _WorkbenchSessionEntry) -> None:
        await self._release_browser_turn(entry)
        entry.browser_router = None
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
        entry.planner_model = None
        entry.mcp_servers = ()
        entry.loaded_capabilities = {}
        entry.context_rail = WorkbenchContextRail()
        entry.collector = None
        entry.fallback_prior_history = []
        entry.continued_history_active = False

    def _build_browser_mcp_config(
        self,
        *,
        app_id: str,
        wb_session_id: str,
        exec_mode: str,
        allowed_origins: list[str],
        tab_id: str | None = None,
    ) -> McpServerConfig | None:
        if not allowed_origins:
            return None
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
        env = {**env, "WORKBENCH_IDENTITY_DIR": str(self._session_workspace_dir(validate_session_id(wb_session_id)))}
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
        preflight: bool = True,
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
                if not preflight:
                    configs.append(mcp_cfg)
                    continue
                reachable, reason = await preflight_mcp_server_reachable(mcp_cfg)
                if reachable:
                    configs.append(mcp_cfg)
                else:
                    logger.warning("[workbench_runtime] Skipping unreachable expert MCP %s: %s", name, reason)
            except Exception as exc:
                logger.warning("[workbench_runtime] Skipping expert MCP %s due to error: %s", name, exc)
        return configs

    @staticmethod
    def _prepare_fixed_read(collector: WorkbenchTurnEventCollector) -> None:
        # _read_browser resolves the scoped read transport lazily, after admission. A
        # preview must not launch a browser, require click support or open any MCP.
        collector.browser_snapshot_available = bool(collector.context_tab_id and collector.allowed_origins)

    def _build_model_with_entry(self) -> tuple[Any, dict[str, Any], str]:
        from jiuwenswarm.genesis_models.catalog import classify_model_egress_zone
        from jiuwenswarm.genesis_workbench.egress_policy import collect_runtime_model_candidates
        from jiuwenswarm.server.runtime.agent_adapter.model_factory import build_model_from_entry

        cfg = get_config() or {}
        candidates = collect_runtime_model_candidates(cfg)
        for item in candidates:
            mcc = item.get("model_client_config")
            mco = item.get("model_config_obj")
            if not isinstance(mcc, dict):
                continue
            if not str(mcc.get("model_name") or "").strip():
                continue
            model = build_model_from_entry(dict(mcc), dict(mco) if isinstance(mco, dict) else {})
            return model, item, classify_model_egress_zone(item)
        raise RuntimeError("未找到可用的默认模型配置（models.defaults）")

    def _build_model(self) -> Any:
        model, _, _ = self._build_model_with_entry()
        return model

    async def _build_deep_agent(
        self,
        *,
        entry: _WorkbenchSessionEntry,
        agent: WorkbenchAgentOption,
        allowed_origins: list[str],
        collector: WorkbenchTurnEventCollector,
    ) -> Any:
        from jiuwenswarm.genesis_models.catalog import classify_model_egress_zone
        from jiuwenswarm.genesis_workbench.egress_policy import resolve_active_model_entry

        skills_dir = self._resolve_skills_dir()
        model = self._build_model()
        entry.planner_model = model
        try:
            active_entry, _ = resolve_active_model_entry(get_config() or {})
        except Exception:
            active_entry = None
        entry.cached_model_entry = active_entry
        entry.cached_model_zone = classify_model_egress_zone(active_entry) if active_entry is not None else "unknown"

        allowed = permitted_tools(
            collector.runtime_permissions,
            guided=entry.exec_mode == "guided_auto",
            knowledge=bool(agent.knowledge_bases),
            allow_tab_delegation=True,
        )
        mcps: list[McpServerConfig] = []
        browser_tools: list[MCPTool] = []
        collector.browser_snapshot_available = resolve_workbench_browser_launch(
            app_id=entry.app_id,
            tab_id=entry.context_tab_id,
            exec_mode="read_only",
            auto_open=False,
            allowed_origins=allowed_origins,
            require_discovery_opt_in=False,
        ) is not None
        on_progress = getattr(collector, "on_build_progress", None)
        if entry.exec_mode != "read_only":
            browser_mcp = entry.browser_mcp
            if browser_mcp is not None:
                from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient

                # Keep ownership local to Workbench. The SDK transport owns its
                # stdio task across calls, so it can be closed from a different task.
                if callable(on_progress):
                    on_progress("正在连接当前应用页签")
                client = BrowserMoveStdioClient(browser_mcp.model_copy(update={
                    "params": {**browser_mcp.params, "cwd": str(entry.session_dir)},
                }))
                entry.browser_client = client
                if not await client.connect(timeout=_BROWSER_CONNECT_TIMEOUT_S):
                    raise WorkbenchError(503, "WORKBENCH_BROWSER_START_FAILED", "工作台浏览器连接未能就绪。请确认目标页仍打开后重试。")
                if callable(on_progress):
                    on_progress("正在加载页面交互与采集工具")
                cards = {
                    card.name: card.model_copy(update={"id": f"{browser_mcp.server_id}.{card.name}"})
                    for card in await client.list_tools(timeout=_BROWSER_LIST_TOOLS_TIMEOUT_S)
                }
                if not {"browser_snapshot", "browser_click"}.issubset(cards):
                    raise WorkbenchError(503, "WORKBENCH_BROWSER_START_FAILED", "工作台浏览器缺少页面读取或操作工具。请重新打开工作台页签后重试。")
                collector.browser_snapshot_available = "workbench_read_visible_table" in cards

                def build_tab_config(tab_id: str, app_id: str, origins: list[str]) -> McpServerConfig | None:
                    config = self._build_browser_mcp_config(
                        app_id=app_id, wb_session_id=entry.wb_session_id, exec_mode=entry.exec_mode,
                        allowed_origins=origins, tab_id=tab_id,
                    )
                    if config is None:
                        return None
                    return config.model_copy(update={"params": {**config.params, "cwd": str(entry.session_dir)}})

                async def read_browser(
                    browser_client: BrowserMoveStdioClient, tool_name: str, args: dict[str, Any],
                ) -> tuple[bool, str]:
                    card = cards.get(tool_name)
                    if card is None:
                        return False, ""
                    tool = MCPTool(mcp_client=browser_client, tool_info=card)
                    if tool_name == "workbench_collect_paginated_table":
                        result = await _invoke_pagination(browser_client, tool, args)
                    else:
                        result = await tool.invoke(args)
                    return bool(getattr(result, "success", True)), tool.render_for_llm(result)

                router = WorkbenchBrowserPool(
                    client,
                    collector,
                    build_tab_config,
                    read_client_fn=read_browser,
                    browser_step_permissions=_BROWSER_STEP_PERMISSIONS,
                    connect_timeout_s=_BROWSER_CONNECT_TIMEOUT_S,
                    diag_context=lambda: {
                        "session": entry.wb_session_id,
                        "turn": collector.turn_id or "-",
                        "req": "-",
                    },
                )
                entry.browser_router = router
                for name, card in cards.items():
                    if entry.verification_only and name not in {"workbench_list_apis", "browser_snapshot"}:
                        continue
                    if name in _INTERNAL_BROWSER_TOOLS or entry.bound and name not in allowed:
                        continue
                    schema = card.input_params or {"type": "object"}
                    properties = {
                        **schema.get("properties", {}),
                        "tab_id": {
                            "type": "string",
                            "description": "操作工作台指定标签时，传入打开或授权后返回的 tab_id。省略时操作本轮起始标签。",
                        },
                    }
                    browser_tools.append(MCPTool(
                        mcp_client=router,
                        tool_info=card.model_copy(update={"input_params": {**schema, "properties": properties}}),
                    ))

                async def read_primary(tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
                    return await read_browser(client, tool_name, args)

                async def release_browser() -> None:
                    await client.disconnect(timeout=5)

                collector.read_registered_browser = read_primary
                collector.read_secondary_browser = router.read_tab_unlocked
                collector.release_registered_browser = release_browser
            if not entry.verification_only and not entry.bound:
                if callable(on_progress):
                    on_progress("正在加载扩展服务与技能")
                mcps.extend(await self._build_expert_mcp_configs(agent, wb_session_id=entry.wb_session_id))
        entry.mcp_servers = tuple(agent.mcps or []) if entry.bound else tuple(config.server_name for config in mcps)
        host_tools = build_workbench_host_tools(collector)
        if entry.bound:
            host_tools = [tool for tool in host_tools if tool.card.name in allowed]
        if entry.verification_only:
            host_tools = [tool for tool in host_tools if tool.card.name in {
                "workbench_inspect_page", "workbench_capture_api_dataset", "workbench_inspect_dataset",
                "workbench_list_read_targets", "workbench_analyze_dataset", "workbench_reconcile_datasets",
                "workbench_generate_reconciliation_reports", "workbench_generate_word_report",
                "workbench_generate_ppt_report", "workbench_export_excel", "workbench_render_chart",
            }]
        if entry.exec_mode == "read_only":
            host_tools = [tool for tool in host_tools if tool.card.name != "run_workbench_automation_skill"]

        enabled_skill_names = (
            []
            if (entry.bound and not agent.dynamic_app_skills and agent.skills is not None and len(agent.skills) == 0)
            else list(entry.declared_skills)
        )
        rails = [entry.context_rail]
        if enabled_skill_names:
            rails.append(SkillUseRail(
                skills_dir=str(skills_dir),
                skill_mode=SkillUseRail.SKILL_MODE_AUTO_LIST,
                enabled_skills=enabled_skill_names,
                include_tools=False,
            ))

        card = AgentCard(
            id=f"workbench:{entry.wb_session_id}",
            name=agent.name,
            description=agent.description or "启元 AI WorkPal 工作台隔离协同智能体",
        )
        deep_agent = create_deep_agent(
            model,
            card=card,
            system_prompt=agent.system_prompt,
            tools=[*host_tools, *browser_tools],
            mcps=mcps or None,
            rails=rails,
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

    async def _seed_agent_history(
        self,
        entry: _WorkbenchSessionEntry,
        prior_history: list[dict[str, Any]],
    ) -> bool:
        """Seed cold-start disk history into DeepAgent's ContextEngine without duplicating live state.

        Returns True when the agent's ContextEngine now owns the history (either restored from
        the in-memory checkpointer or freshly seeded from disk), and False when the caller should
        fall back to prompt-rail injection.
        """
        deep_agent = entry.deep_agent
        react_agent = getattr(deep_agent, "_react_agent", None)
        context_engine = getattr(react_agent, "context_engine", None)
        if context_engine is None or not callable(getattr(context_engine, "create_context", None)):
            return False

        conversation_id = f"workbench-{entry.wb_session_id}"
        card = getattr(deep_agent, "card", None)
        processors = getattr(getattr(react_agent, "_config", None), "context_processors", None)
        try:
            session = create_agent_session(session_id=conversation_id, card=card)
            await session.pre_run()
            if processors:
                context = await context_engine.create_context(session=session, processors=processors)
            else:
                context = await context_engine.create_context(session=session)
            if context.get_messages():
                # Checkpointer already restored lossless conversation history in this process.
                close_stream = getattr(session, "close_stream", None)
                if callable(close_stream):
                    await close_stream()
                return True
            seed_messages = _build_seed_messages_from_history(prior_history)
            if seed_messages:
                await context.add_messages(seed_messages)
                await context_engine.save_contexts(session)
                await session.post_run()
            else:
                close_stream = getattr(session, "close_stream", None)
                if callable(close_stream):
                    await close_stream()
            return True
        except Exception as exc:
            logger.warning(
                "[workbench_runtime] Failed to seed ContextEngine history for %s (%s); falling back to prompt rail",
                entry.wb_session_id,
                type(exc).__name__,
            )
            return False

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
            if entry.collector and entry.collector.check_runtime_access is not None:
                try:
                    await entry.collector.check_runtime_access()
                except WorkbenchError:
                    return {"ok": False, "error": "WORKBENCH_PERMISSION_CHANGED"}
                if self._approvals.get(approval_id) is not pending or pending.event.is_set():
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
        if entry.active_cancel_event is not None:
            entry.active_cancel_event.set()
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

    async def complete_form_inspect(self, receipt: FormInspectReceipt) -> bool:
        if not await self.owns_active_session(receipt.wb_session_id):
            return False
        entry = self._sessions.get(receipt.wb_session_id)
        if entry is None or entry.active_turn_id != receipt.turn_id or entry.pending_form_inspect is None:
            return False
        return entry.pending_form_inspect.resolve(receipt)

    def _reverify_context_cached(self, payload: dict[str, Any]) -> ExecutionSession:
        """Re-check session binding/owner/agent using the catalog already refreshed in this turn."""
        try:
            return self.execution.match_context(payload, allow_cached_catalog=True)
        except TypeError:
            return self.execution.match_context(payload)

    async def stream_turn(self, payload: dict[str, Any]) -> AsyncIterator[str]:
        """Execute one isolated workbench AgentRuntime turn and yield SSE frames."""
        raw_session_id = str(payload.get("wb_session_id") or "").strip()
        safe_req_id = _safe_diag_id(payload.get("turn_request_id"))
        diag_session_id = _safe_diag_id(raw_session_id)
        admitted_turn_id = ""
        turn_t0 = time.monotonic()
        try:
            wb_session_id = validate_session_id(raw_session_id or f"wb_{uuid.uuid4().hex}")
            diag_session_id = wb_session_id
            with claim_execution(wb_session_id, base_dir=get_workspace_root_dir() / "workbench_sessions"):
                if payload.get("_require_runtime_instance"):
                    session = await asyncio.to_thread(self.execution.match_context, payload)
                    request_id = str(payload.get("turn_request_id") or "")
                    if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", request_id):
                        raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "对话请求标识无效")
                    payload_fields = ("user_prompt", "explicit_skill_slug", "attachments", "referenced_tabs", "mentioned_apps")
                    payload_fields += ("page_snapshot", "captured_apis", "app_name")
                    if "method_revision" in payload:
                        payload_fields += ("method_revision",)
                    if "draft_trial" in payload:
                        payload_fields += ("draft_trial",)
                    if "plan_token" in payload or "intent_digest" in payload:
                        payload_fields += ("plan_token", "intent_digest")
                    if "resume_on_current_page" in payload:
                        if not isinstance(payload["resume_on_current_page"], bool):
                            raise WorkbenchError(409, "WORKBENCH_REQUEST_CONFLICT", "Unsupported task fields")
                        payload_fields += ("resume_on_current_page",)
                    if "resume_ticket_id" in payload:
                        raw_rt = payload["resume_ticket_id"]
                        if not isinstance(raw_rt, str) or not re.fullmatch(RESUME_TICKET_PATTERN, raw_rt):
                            raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "断点续跑票据标识无效")
                        payload_fields += ("resume_ticket_id",)
                    if "nav_choice" in payload:
                        raw_nc = payload["nav_choice"]
                        if (
                            not isinstance(raw_nc, dict)
                            or not isinstance(raw_nc.get("token"), str)
                            or not re.fullmatch(r"navt_[0-9a-f]{24}", raw_nc["token"])
                            or not isinstance(raw_nc.get("option_id"), str)
                            or not re.fullmatch(r"opt_[0-9a-zA-Z_-]{1,24}", raw_nc["option_id"])
                            or set(raw_nc.keys()) - {"token", "option_id"}
                        ):
                            raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "菜单选择参数无效")
                        payload_fields += ("nav_choice",)
                    if "tab_choice" in payload:
                        raw_tc = payload["tab_choice"]
                        if (
                            not isinstance(raw_tc, dict)
                            or not isinstance(raw_tc.get("token"), str)
                            or not re.fullmatch(r"wbtab_[0-9a-f]{24}", raw_tc["token"])
                            or not isinstance(raw_tc.get("option_id"), str)
                            or not re.fullmatch(r"topt_[0-9a-zA-Z_-]{1,24}", raw_tc["option_id"])
                            or set(raw_tc.keys()) - {"token", "option_id"}
                        ):
                            raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "标签选择参数无效")
                        payload_fields += ("tab_choice",)
                    if "open_tabs" in payload:
                        if not isinstance(payload["open_tabs"], list):
                            raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "打开标签参数无效")
                        payload_fields += ("open_tabs",)
                    if "observed_recipe_id" in payload:
                        if not isinstance(payload["observed_recipe_id"], str) or not re.fullmatch(
                            r"wbr_[0-9a-f]{16}", payload["observed_recipe_id"],
                        ):
                            raise WorkbenchError(400, "INVALID_RECIPE_ID", "常用任务标识无效")
                        payload_fields += ("observed_recipe_id",)
                    if "continue_from_session_id" in payload:
                        raw_cont = payload["continue_from_session_id"]
                        if not isinstance(raw_cont, str) or not raw_cont.strip():
                            raise WorkbenchError(400, "INVALID_SESSION_ID", "工作台续聊源会话标识无效")
                        validate_session_id(raw_cont)
                        payload_fields += ("continue_from_session_id",)
                    supported = {
                        "wb_session_id", "session_instance_id", "request_id", "turn_request_id", "app_id", "agent_id", "mode",
                        "context_tab_id", "channel_id", "_require_runtime_instance", "open_tabs", "task_contract",
                        *payload_fields,
                    }
                    if payload.keys() - supported or payload.get("request_id", wb_session_id) != wb_session_id:
                        raise WorkbenchError(409, "WORKBENCH_REQUEST_CONFLICT", "Unsupported task fields")
                    if "task_contract" in payload:
                        TaskContract.parse(payload["task_contract"])
                        payload_fields += ("task_contract",)
                    fingerprint = sha256(json.dumps(
                        {key: payload.get(key) for key in payload_fields}, sort_keys=True,
                    ).encode()).hexdigest()
                    tabs_fingerprint = sha256(json.dumps(payload.get("open_tabs"), sort_keys=True).encode()).hexdigest()
                    request_path = session.directory / "turn_requests" / (sha256(request_id.encode()).hexdigest()[:32] + ".json")
                    request_path.parent.mkdir(exist_ok=True)
                    if request_path.is_file():
                        previous = json.loads(request_path.read_text(encoding="utf-8"))
                        if (previous.get("fingerprint") != fingerprint
                                or previous.get("tabs_fingerprint", tabs_fingerprint) != tabs_fingerprint):
                            raise WorkbenchError(409, "WORKBENCH_REQUEST_CONFLICT", "对话请求的输入发生变化")
                        _log_workbench_diag(
                            level=logging.INFO,
                            session_id=wb_session_id,
                            turn_id=str(previous.get("turn_id") or ""),
                            req_id=safe_req_id,
                            stage="admit",
                            reason="WORKBENCH_REQUEST_ALREADY_ACCEPTED",
                            duration_ms=int((time.monotonic() - turn_t0) * 1000),
                        )
                        yield _sse_frame("turn.incomplete", {
                            "code": "WORKBENCH_REQUEST_ALREADY_ACCEPTED", "discard_summary": True,
                            "detail_key": "workbenchRuntime.alreadyAccepted", "turn_id": previous["turn_id"],
                            "wb_session_id": wb_session_id,
                            **({"turn_request_id": safe_req_id} if safe_req_id else {}),
                            **({"run_id": previous["run_id"]} if previous.get("run_id") else {}),
                        })
                        return
                    turn_id = f"wbt_{uuid.uuid4().hex[:12]}"
                    admitted_turn_id = turn_id
                    from .storage_manager import maintain

                    upkeep = asyncio.create_task(asyncio.to_thread(
                        maintain, session.directory.parent, session.binding["owner"],
                    ))
                    await await_claimed_work(upkeep)
                    session = await asyncio.to_thread(self._reverify_context_cached, payload)
                    atomic_write(request_path, json.dumps({
                        "fingerprint": fingerprint, "tabs_fingerprint": tabs_fingerprint, "turn_id": turn_id,
                    }).encode())
                    payload = {
                        **payload,
                        "_admitted_turn_id": turn_id,
                        "_admitted_session": session,
                        "_request_path": request_path,
                    }
                async with aclosing(self._stream_session_turn(payload, wb_session_id)) as frames:
                    async for frame in frames:
                        yield frame
        except WorkbenchError as exc:
            _log_workbench_diag(
                session_id=diag_session_id,
                turn_id=admitted_turn_id,
                req_id=safe_req_id,
                stage="admit",
                reason=exc.code,
                exc=exc,
                duration_ms=int((time.monotonic() - turn_t0) * 1000),
            )
            yield _sse_frame("turn.error", {
                "code": exc.code, "message": exc.message, "recoverable": exc.status in {409, 503},
                "detail_key": _RUNTIME_DETAIL_KEYS.get(exc.code),
                **({"wb_session_id": diag_session_id} if diag_session_id else {}),
                **({"turn_id": admitted_turn_id} if admitted_turn_id else {}),
                **({"turn_request_id": safe_req_id} if safe_req_id else {}),
            })
        except (OSError, ValueError) as exc:
            _log_workbench_diag(
                session_id=diag_session_id,
                turn_id=admitted_turn_id,
                req_id=safe_req_id,
                stage="admit",
                reason="WORKBENCH_STORAGE_UNAVAILABLE",
                exc=exc,
                duration_ms=int((time.monotonic() - turn_t0) * 1000),
            )
            yield _sse_frame("turn.error", {
                "code": "WORKBENCH_STORAGE_UNAVAILABLE", "detail_key": "workbenchPlan.evidenceMissing",
                "message": "无法访问工作台会话存储",
                **({"wb_session_id": diag_session_id} if diag_session_id else {}),
                **({"turn_id": admitted_turn_id} if admitted_turn_id else {}),
                **({"turn_request_id": safe_req_id} if safe_req_id else {}),
            })

    async def _stream_session_turn(self, payload: dict[str, Any], wb_session_id: str) -> AsyncIterator[str]:
        safe_req_id = _safe_diag_id(payload.get("turn_request_id"))
        turn_id = payload.get("_admitted_turn_id") if payload.get("_require_runtime_instance") else None
        turn_id = _safe_diag_id(turn_id) or f"wbt_{uuid.uuid4().hex[:12]}"
        turn_t0 = time.monotonic()

        def _frame_diag_meta() -> dict[str, str]:
            meta = {"wb_session_id": wb_session_id, "turn_id": turn_id}
            if safe_req_id:
                meta["turn_request_id"] = safe_req_id
            return meta

        def _early_error(
            code: str,
            message: str,
            *,
            recoverable: bool = False,
            stage: str = "preflight",
            exc: BaseException | None = None,
            level: int = logging.WARNING,
        ) -> str:
            _log_workbench_diag(
                level=level,
                session_id=wb_session_id,
                turn_id=turn_id,
                req_id=safe_req_id,
                stage=stage,
                reason=code,
                exc=exc,
                duration_ms=int((time.monotonic() - turn_t0) * 1000),
            )
            data: dict[str, Any] = {"code": code, "message": message, **_frame_diag_meta()}
            if recoverable:
                data["recoverable"] = True
            return _sse_frame("turn.error", data)

        await self._evict_stale_sessions()
        admitted_session = payload.get("_admitted_session")
        runtime_session = admitted_session if isinstance(admitted_session, ExecutionSession) else None
        if runtime_session is None and (payload.get("session_instance_id") or payload.get("_require_runtime_instance")):
            runtime_session = await asyncio.to_thread(self.execution.match_context, payload)

        app_id = str(payload.get("app_id") or "default").strip()[:80]
        context_tab_id = payload.get("context_tab_id")
        if context_tab_id is not None and (
            not isinstance(context_tab_id, str) or not _TAB_ID_RE.fullmatch(context_tab_id)
        ):
            yield _early_error("INVALID_TAB_ID", "无法识别工作台标签，请重新选择页面。")
            return
        app_name = str(payload.get("app_name") or app_id).strip()[:80]
        agent_id = str(payload.get("agent_id") or "default-general").strip()[:120]
        raw_mode = str(payload.get("mode") or "read_only").strip().lower()
        exec_mode = "guided_auto" if raw_mode == "guided_auto" else "read_only"
        user_prompt = str(payload.get("user_prompt") or "").strip()
        explicit_skill_slug = str(payload.get("explicit_skill_slug") or "").strip()
        if len(explicit_skill_slug) > 80:
            raise WorkbenchError(400, "INVALID_WORKBENCH_REQUEST", "Invalid skill reference")
        page_snapshot = payload.get("page_snapshot") if isinstance(payload.get("page_snapshot"), dict) else {}
        captured_apis = payload.get("captured_apis") if isinstance(payload.get("captured_apis"), list) else []
        raw_referenced_tabs = payload.get("referenced_tabs") if isinstance(payload.get("referenced_tabs"), list) else []
        open_tabs = sanitize_open_tabs(payload.get("open_tabs"))
        referenced_tabs, mentioned_tabs = resolve_mentioned_open_tabs(
            user_prompt,
            open_tabs,
            raw_referenced_tabs,
            current_app_id=app_id,
        )
        attachments = payload.get("attachments") if isinstance(payload.get("attachments"), list) else []

        if not user_prompt and not explicit_skill_slug:
            yield _early_error("EMPTY_PROMPT", "请输入指令或选择技能", recoverable=True, level=logging.INFO)
            return

        try:
            owner_key = await asyncio.to_thread(_active_owner_key)
        except Exception as exc:
            yield _early_error("WORKBENCH_IDENTITY_UNAVAILABLE", "无法确认当前工作台身份", exc=exc)
            return
        agent = resolve_workbench_agent(agent_id)
        # Enforce server-authoritative mode ceiling if expert restricts to read_only.
        if agent.default_exec_mode == "read_only" and agent.kind != "default":
            exec_mode = "read_only"
        scoped_tabs = [
            item for item in referenced_tabs if exec_mode == "read_only" or "tab_id" in item
        ]
        if runtime_session is not None:
            has_cross_app_tabs = any(
                isinstance(item, dict) and isinstance(item.get("app_id"), str)
                and item["app_id"] and item["app_id"] != app_id
                for item in scoped_tabs[:4]
            )
            if has_cross_app_tabs:
                read_targets = await asyncio.to_thread(_resolve_read_targets, app_id, scoped_tabs, agent, True)
            else:
                read_targets = {app_id: list(runtime_session.origins)} if runtime_session.origins else {}
        else:
            read_targets = await asyncio.to_thread(_resolve_read_targets, app_id, scoped_tabs, agent)
        if runtime_session is not None and sorted(read_targets.get(app_id, [])) != runtime_session.origins:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "应用权限已变化")
        requested_apps = payload.get("mentioned_apps")
        selected_apps = {
            item["app_id"]: item["title"][:80]
            for item in (requested_apps[:4] if isinstance(requested_apps, list) else [])
            if isinstance(item, dict) and isinstance(item.get("app_id"), str) and 0 < len(item["app_id"]) <= 80
            and isinstance(item.get("title"), str)
        }
        if exec_mode == "guided_auto":
            catalog_entries, open_app_targets, catalog_titles = await asyncio.to_thread(_list_catalog_apps, agent)
            for app_key, app_title in selected_apps.items():
                if app_key in open_app_targets and app_title:
                    catalog_titles[app_key] = app_title
        else:
            catalog_entries, open_app_targets, catalog_titles = [], {}, {}
        authorized_open_tabs, authorized_open_origins = await asyncio.to_thread(
            _authorize_open_tabs,
            app_id,
            open_tabs,
            agent,
            context_tab_id=context_tab_id,
            require_current_catalog=True,
        )
        if runtime_session is not None and runtime_session.origins:
            authorized_open_origins[app_id] = list(runtime_session.origins)
        expert_origins = {_web_origin(url) for url in agent.allowed_origins or []}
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
        if runtime_session is not None:
            permissions = set(agent.tool_allowlist)
            if attachments and "read_attachment" not in permissions:
                _log_workbench_diag(
                    session_id=wb_session_id,
                    turn_id=turn_id,
                    req_id=safe_req_id,
                    stage="preflight",
                    reason="workbenchPlan.attachmentDenied",
                    duration_ms=int((time.monotonic() - turn_t0) * 1000),
                )
                yield _sse_frame("turn.incomplete", {
                    "code": "WORKBENCH_PERMISSION_CHANGED", "detail_key": "workbenchPlan.attachmentDenied",
                    "discard_summary": True, "recoverable": True,
                    **_frame_diag_meta(),
                })
                return
            if "read_api_data" not in permissions:
                captured_apis = []
                for item in referenced_tabs:
                    item.pop("apis", None)
            if "inspect_page" not in permissions:
                page_snapshot = {"url": page_snapshot.get("url")} if page_snapshot else {}
                mentioned_tabs = []
                referenced_tabs = [
                    {"app_id": item["app_id"], "tab_id": item["tab_id"], "apis": item.get("apis", []),
                     "snapshot": {"url": item["snapshot"]["url"]}}
                    for item in referenced_tabs if item.get("snapshot") and item.get("tab_id")
                ]

        existing = self._sessions.get(wb_session_id)
        if wb_session_id in self._retiring_sessions:
            yield _early_error("WORKBENCH_TURN_BUSY", "工作台会话正在释放资源，请稍后重试。")
            return
        if existing is not None and existing.owner_key != owner_key:
            yield _early_error("WORKBENCH_SESSION_UNAVAILABLE", "无法继续此工作台会话")
            return
        if existing is not None and existing.app_id != app_id:
            yield _early_error("WORKBENCH_SESSION_TARGET_CHANGED", "该会话已绑定其他工作台页面")
            return
        if existing is not None and existing.lock.locked():
            yield _early_error(
                "WORKBENCH_TURN_BUSY",
                "当前页面正在执行上一个协同任务，请稍候或先停止",
                recoverable=True,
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
                    yield _early_error(
                        "WORKBENCH_CAPACITY_REACHED",
                        "工作台执行已达到并发上限，请稍后重试。",
                        recoverable=True,
                    )
                    return
            try:
                session_dir = self._bind_session_workspace(wb_session_id, app_id, owner_key)
            except WorkbenchError as exc:
                if retired is not None:
                    await self._close_retired_session(retired)
                if exc.status != 403:
                    raise
                yield _early_error("WORKBENCH_SESSION_UNAVAILABLE", "无法继续此工作台会话", exc=exc)
                return
            except (OSError, ValueError, RuntimeError) as exc:
                if retired is not None:
                    await self._close_retired_session(retired)
                yield _early_error("WORKBENCH_STORAGE_UNAVAILABLE", "无法打开当前工作台会话的存储目录", exc=exc)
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
            contract = TaskContract.parse(payload.get("task_contract"))
            if retired is not None:
                await self._close_retired_session(retired)
            # A draft preview and its confirmation are host jobs, even on a cold/offline start.
            fixed = runtime_session is not None and (
                "draft_trial" in payload or "plan_token" in payload and (
                    not entry.pending_plan or entry.pending_plan.draft_id is not None
                )
            )
            raw_continue_from = payload.get("continue_from_session_id")
            if (
                isinstance(raw_continue_from, str)
                and raw_continue_from.strip()
                and not fixed
                and not contract
                and not payload.get("plan_token")
                and not payload.get("draft_trial")
                and not payload.get("observed_recipe_id")
            ):
                candidate_source_id = raw_continue_from.strip()
                if candidate_source_id != wb_session_id:
                    try:
                        await asyncio.to_thread(
                            load_owned_continuation_history_turns,
                            candidate_source_id,
                            owner_key=owner_key,
                            app_id=app_id,
                            limit=1,
                        )
                    except WorkbenchError as exc:
                        yield _early_error(exc.code, exc.message, recoverable=False, exc=exc)
                        return
                    if not entry.continued_from_session_id:
                        entry.continued_from_session_id = candidate_source_id
            browser_mcp = self._build_browser_mcp_config(
                app_id=app_id,
                wb_session_id=wb_session_id,
                exec_mode=exec_mode,
                allowed_origins=allowed_origins,
                tab_id=context_tab_id,
            ) if not fixed and exec_mode == "guided_auto" and allowed_origins and agent.tool_allowlist else None
            browser_unavailable = not fixed and exec_mode == "guided_auto" and bool(allowed_origins) and browser_mcp is None
            skill_root = self._resolve_skills_dir()
            methods = {} if fixed or contract else await asyncio.to_thread(
                _resolve_methods, agent.skills, skill_root, self._skills_dir,
            )
            declared_skills = tuple(methods)
            revisions = tuple(methods.values())
            if (
                fixed or entry.verification_only != bool(contract)
                or entry.bound != (runtime_session is not None)
                or entry.declared_skills != declared_skills
                or entry.method_revisions != revisions
                or entry.exec_mode != exec_mode
                or entry.agent_id != agent.agent_id
                or entry.allowed_origins != tuple(allowed_origins)
                or entry.skills_version != self._skills_epoch
                or entry.browser_mcp != browser_mcp
                or entry.context_tab_id != context_tab_id
            ):
                await self._close_agent(entry)
                entry.verification_only = bool(contract)
                entry.declared_skills = declared_skills
                entry.method_revisions = revisions
                entry.bound = runtime_session is not None
                entry.exec_mode = exec_mode
                entry.agent_id = agent.agent_id
                entry.allowed_origins = tuple(allowed_origins)
                entry.skills_version = self._skills_epoch
                entry.browser_mcp = browser_mcp
                entry.context_tab_id = context_tab_id
            entry.last_used = time.monotonic()
            event_queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
            stage_tracker_box: list[_TurnStageTracker] = []

            def _emit(event_type: str, data: dict[str, Any]) -> None:
                if event_type in {"turn.done", "turn.incomplete", "turn.error"} and stage_tracker_box:
                    final_stage_status = (
                        "done" if event_type == "turn.done"
                        else "blocked" if event_type == "turn.incomplete" and data.get("phase") == "preflight"
                        else "error"
                    )
                    stage_tracker_box[0].finish(final_stage_status)
                if event_type == "ui.artifact" and data.get("checked_output") and runtime_session is not None:
                    dataset_ids = data.pop("source_dataset_ids", None) or ([data["dataset_id"]] if data.get("dataset_id") else [])
                    sources = _authorize_dataset_sources(entry.session_dir, app_id, agent, dataset_ids) if dataset_ids else {}
                    evidence = snapshot_artifact_evidence(entry.session_dir, [data])
                    if len(evidence) != 1:
                        raise WorkbenchError(409, "WORKBENCH_ARTIFACT_CHANGED", "交付文件无法核验，请从原数据集重新生成")
                    artifact_ref, digest = next(iter(evidence.items()))
                    data["delivery_sha256"] = digest
                    data["checked_artifact_ref"] = artifact_ref
                    collector.evidence.record_output(data, dataset_ids)
                    stamp = {
                        "turn_id": turn_id, "event": "artifact.published", "artifact_digests": evidence,
                        "source_policy_version": 2,
                        "delivery_sources": {target: origins for target, origins in sources.items() if target != app_id},
                    }
                    with (entry.session_dir / "turns.jsonl").open("a", encoding="utf-8") as journal:
                        journal.write(json.dumps(stamp, ensure_ascii=False) + "\n")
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
            collector.check_runtime_access = None
            collector.authorize_dataset_sources = None
            collector.dataset_access_denied = False
            collector.execute_runtime_skill = None
            collector.runtime_permissions = frozenset(agent.tool_allowlist)
            if runtime_session is not None:
                async def check_runtime_access() -> list[str]:
                    if explicit_skill_slug and explicit_skill_slug in methods:
                        current = await asyncio.to_thread(
                            _resolve_methods, [explicit_skill_slug], skill_root, self._skills_dir,
                        )
                        if current.get(explicit_skill_slug) != methods[explicit_skill_slug]:
                            raise WorkbenchError(409, "SKILL_VERSION_CHANGED", "Method changed")
                    if entry.skills_version != self._skills_epoch:
                        raise WorkbenchError(409, "SKILL_VERSION_CHANGED", "Skill catalog changed")
                    try:
                        exec_session = await asyncio.to_thread(
                            self.execution.authorize,
                            wb_session_id,
                            runtime_session.instance_id,
                            allow_cached_catalog=True,
                        )
                    except TypeError:
                        exec_session = await asyncio.to_thread(
                            self.execution.authorize,
                            wb_session_id,
                            runtime_session.instance_id,
                        )
                    secondary = [item for item in scoped_tabs if read_targets.get(item.get("app_id"))]
                    if secondary:
                        current = await asyncio.to_thread(_resolve_read_targets, app_id, secondary, agent, False)
                        if any(current.get(item["app_id"]) != read_targets[item["app_id"]] for item in secondary):
                            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "关联应用权限已变化")
                    return list(exec_session.origins)

                consumed_dataset_ids: set[str] = set()

                async def execute_runtime_skill(task_id: str, params: dict[str, Any]) -> dict[str, Any]:
                    await check_runtime_access()
                    revision = None
                    if entry.planner_model is not None:
                        if task_id not in available_flows or not collector.evidence.intent or collector.evidence.intent.route != "skill":
                            raise WorkbenchError(403, "WORKBENCH_REPLAY_NOT_ALLOWED", "Flow not in reviewed plan")
                        revision = available_flows[task_id][1]
                    if collector.release_registered_browser is not None:
                        await collector.release_registered_browser()
                    def on_accepted(run: dict[str, Any]) -> None:
                        _emit("ui.run", {"run_id": run["run_id"], "task_id": task_id})

                    origin = digest([user_prompt, binding, explicit_skill_slug])
                    return await self.execution.execute_in_turn(
                        runtime_session, turn_id, task_id, params, on_accepted, origin=origin, revision=revision,
                    )

                collector.check_runtime_access = check_runtime_access
                async def authorize_dataset_sources(ids: list[str]) -> None:
                    verified_origins = await check_runtime_access()
                    await asyncio.to_thread(
                        _authorize_dataset_sources,
                        entry.session_dir,
                        app_id,
                        agent,
                        ids,
                        known_app_origins=verified_origins,
                    )
                    consumed_dataset_ids.update(ids)

                collector.authorize_dataset_sources = authorize_dataset_sources
                collector.execute_runtime_skill = execute_runtime_skill
            collector.app_name = app_name
            collector.field_labels = {}
            collector.enum_dictionaries = []
            collector.context_tab_id = context_tab_id
            collector.read_targets = read_targets
            collector.read_target_tabs = {
                item["tab_id"]: item["app_id"] for item in referenced_tabs if "tab_id" in item
            }
            if context_tab_id and allowed_origins:
                collector.read_target_tabs[context_tab_id] = app_id
            collector.temporary_tab_origins.clear()
            collector.captured_pages.clear()
            collector.image_attachments = {
                att["attachment_id"]: att["filename"]
                for att in attachments[:5]
                if isinstance(att, dict) and att.get("image_ocr_pending") is True
                and isinstance(att.get("attachment_id"), str) and re.fullmatch(r"att-[a-f0-9]{10}", att["attachment_id"])
                and isinstance(att.get("filename"), str) and len(att["filename"]) <= 255
                and Path(att["filename"]).name == att["filename"] and is_ocr_image(att["filename"])
            }
            collector.emit = _emit
            collector.request_approval = _request_approval_async

            async def _open_tab(target: dict[str, str], new_tab: bool, activate: bool = False) -> dict[str, Any]:
                if collector.check_runtime_access is not None:
                    await collector.check_runtime_access()
                if exec_mode != "guided_auto":
                    raise WorkbenchError(403, "TARGET_NOT_AUTHORIZED", "当前处于仅查看模式，无法自动打开新标签。")
                kind = target.get("kind")
                app_target = target.get("app_id") if kind == "app" else None
                url_target = target.get("url") if kind == "url" else None
                if app_target is not None:
                    origins = open_app_targets.get(app_target)
                    if not origins:
                        raise WorkbenchError(
                            403,
                            "TARGET_NOT_AUTHORIZED",
                            "目标应用不在当前账号可访问的工作台目录中，或超出当前专家允许范围。",
                        )
                elif url_target is not None:
                    validated = validate_open_url(url_target)
                    if validated is None:
                        raise WorkbenchError(
                            403,
                            "TARGET_NOT_AUTHORIZED",
                            "目标网址无效或命中安全拦截规则（仅支持公网或内网 HTTP/HTTPS 地址，禁止本机回环与元数据地址）。",
                        )
                    url_target, origin = validated
                    if expert_origins and origin not in expert_origins:
                        raise WorkbenchError(
                            403,
                            "TARGET_NOT_AUTHORIZED",
                            "目标网址超出当前专家助手允许访问的来源范围。",
                        )
                    origins = [
                        candidate
                        for candidate in compatible_temporary_origins(origin)
                        if not expert_origins or candidate in expert_origins
                    ] or [origin]
                else:
                    raise WorkbenchError(400, "INVALID_TAB_TARGET", "无效的标签打开目标。")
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
                    "activate": bool(activate),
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

            async def _inspect_target_form(target_tid: str) -> InspectedTargetForm:
                if exec_mode != "guided_auto" or "fill" not in collector.runtime_permissions:
                    raise WorkbenchError(403, "READ_ONLY_POLICY_BLOCKED", "仅在自动操作模式且具备填表权限时允许读取目标表单")
                eff_app = collector.read_target_tabs.get(target_tid, "")
                eff_origins = collector.origins_for_tab(eff_app, target_tid) if eff_app else []
                if not eff_app or not eff_origins:
                    raise WorkbenchError(403, "TARGET_NOT_AUTHORIZED", "目标标签未在本轮获得授权")
                if entry.pending_form_inspect is not None:
                    raise WorkbenchError(409, "FORM_INSPECT_IN_PROGRESS", "已有目标表单采集正在进行中")
                pending_fi = PendingFormInspect.create(turn_id, target_tid, eff_origins)
                entry.pending_form_inspect = pending_fi
                _emit("browser.inspect_form.requested", {
                    "wb_session_id": wb_session_id,
                    "turn_id": turn_id,
                    "inspect_id": pending_fi.inspect_id,
                    "tab_id": target_tid,
                    "expected_origins": list(eff_origins),
                    "timeout_ms": int(FORM_INSPECT_TIMEOUT_S * 1000),
                })
                try:
                    receipt = await asyncio.wait_for(pending_fi.future, timeout=FORM_INSPECT_TIMEOUT_S)
                except TimeoutError as exc:
                    raise WorkbenchError(504, "FORM_INSPECT_TIMEOUT", "读取目标标签表单超时，请确认该标签页处于响应状态。") from exc
                finally:
                    if entry.pending_form_inspect is pending_fi:
                        entry.pending_form_inspect = None
                if receipt.error:
                    err_map = {
                        "DESKTOP_REQUIRED": "读取目标标签表单需在启元桌面客户端工作台中运行。",
                        "TAB_NOT_FOUND": "目标标签页已关闭或不存在。",
                        "TAB_BUSY": "目标标签页正忙（录制或拾取中），请稍后再试。",
                        "ORIGIN_MISMATCH": "目标标签页当前域名与已授权范围不匹配，已拦截。",
                    }
                    raise WorkbenchError(409, receipt.error, err_map.get(receipt.error, "无法读取目标标签页表单。"))
                actual_origin = _web_origin(receipt.url)
                if not actual_origin or actual_origin.lower() not in {o.lower() for o in eff_origins}:
                    raise WorkbenchError(409, "ORIGIN_MISMATCH", "目标标签页当前域名超出授权范围，已拒绝签发预填护栏。")
                if not receipt.fill_guard:
                    raise WorkbenchError(409, "TARGET_FORM_EMPTY", "目标页面未发现可填表单字段，请先在目标系统打开具体表单页。")
                eff_app_name = (
                    collector.evidence.app_names.get(eff_app)
                    or catalog_titles.get(eff_app)
                    or (app_name if eff_app == app_id else eff_app)
                )
                inspected = InspectedTargetForm.from_receipt(
                    receipt, app_id=eff_app, app_name=eff_app_name,
                )
                if not inspected.valid_field_ids:
                    raise WorkbenchError(409, "TARGET_FORM_EMPTY", "目标页面未发现可安全预填的表单字段。")
                collector.inspected_target_forms[target_tid] = inspected
                return inspected

            opened_targets: dict[tuple[str | None, str | None, bool], dict[str, Any] | None] = {}
            collector.open_tab = _open_tab if exec_mode == "guided_auto" else None
            collector.inspect_target_form = _inspect_target_form
            collector.inspected_target_forms.clear()
            collector.fill_plan_target_tab_id = None
            collector.fill_plan_target_app_name = ""
            collector.open_app_titles = dict(catalog_titles)
            collector.step_counter = 0
            collector.turn_id = turn_id
            collector.delivered_artifacts.clear()
            collector.report_failures.clear()
            collector.replay_failures.clear()
            collector.evidence = TurnEvidence(contract, turn_id=turn_id)
            collector.evidence.app_names = {
                k: v.strip()[:80]
                for k, v in catalog_titles.items()
                if isinstance(k, str) and k and isinstance(v, str) and v.strip()
            }
            if app_name:
                collector.evidence.app_names[app_id] = app_name
            for ref in referenced_tabs:
                ref_app_id = ref.get("app_id")
                ref_title = ref.get("title")
                if isinstance(ref_app_id, str) and ref_app_id and isinstance(ref_title, str) and ref_title.strip():
                    collector.evidence.app_names.setdefault(ref_app_id, ref_title.strip()[:80])
            collector.unverified_full_capture = False
            collector.fatal_full_capture = False
            collector.hard_collection_failure = False
            collector.collection_failure_reason = ""
            collector.stopped_pagers.clear()
            collector.verified_source_capture = False
            collector.calculation_issues.clear()
            collector.verified_reconciliation = False
            collector.requested_reconciliation = bool(contract and contract.comparisons)
            collector.requested_full_scope = bool(contract)
            collector.unverified_page_reads.clear()
            collector.pending_effects.clear()
            collector.fill_plan.clear()
            collector.risk_findings.clear()
            collector.requires_human_submit = False
            replayable_steps = 0
            replay_incomplete = False
            unverified_tools: set[tuple[str, str]] = set()
            reasoning_span_seq = 0
            active_reasoning_span_id: str | None = None
            tool_span_seq = 0
            active_tool_spans: dict[str, tuple[str, float]] = {}
            tool_span_stack: list[tuple[str, float]] = []

            def _tool_call_key(call: Any) -> str:
                raw_call = getattr(call, "tool_call", None)
                call_id = getattr(raw_call, "id", None) if raw_call is not None else None
                if isinstance(call_id, str) and call_id:
                    return call_id
                return ""

            used_tools: set[str] = set()

            def observe_tool_start(call: Any) -> None:
                nonlocal active_reasoning_span_id, tool_span_seq
                active_reasoning_span_id = None
                tool_span_seq += 1
                span_id = f"tool_{tool_span_seq}"
                started = time.monotonic()
                call_key = _tool_call_key(call)
                if call_key:
                    active_tool_spans[call_key] = (span_id, started)
                else:
                    tool_span_stack.append((span_id, started))
                kind, short_name, label = _classify_tool_span(getattr(call, "tool_name", ""))
                used_tools.add(short_name)
                args_preview, args_detail = _summarize_tool_args(getattr(call, "tool_args", None))
                is_page_tool = short_name.startswith("browser_") or short_name in _PAGE_ACTIVITY_TOOLS
                _emit(
                    "tool.start",
                    {
                        "span_id": span_id,
                        "tool_name": short_name,
                        "kind": kind,
                        "label": label,
                        "args_preview": args_preview,
                        "args": args_detail,
                        "page_activity": is_page_tool,
                    },
                )

            def _pop_tool_span(call: Any) -> tuple[str, int]:
                call_key = _tool_call_key(call)
                pair = active_tool_spans.pop(call_key, None) if call_key else None
                if pair is None and tool_span_stack:
                    pair = tool_span_stack.pop()
                if pair is None:
                    return "", 0
                span_id, started = pair
                return span_id, max(0, int((time.monotonic() - started) * 1000))

            def observe_tool(call: Any) -> None:
                nonlocal replayable_steps, replay_incomplete
                raw_name = getattr(call, "tool_name", "")
                kind, name, label = _classify_tool_span(raw_name)
                span_id, duration_ms = _pop_tool_span(call)
                result = getattr(call, "tool_result", None)
                result_ok, result_preview, result_detail = _summarize_tool_result(result)
                succeeded = result_ok and result is not None
                tool_args = _parse_tool_args_obj(getattr(call, "tool_args", None))
                if runtime_session is not None and name in _UNCHECKED_BROWSER_EFFECTS:
                    # A read, even on the same tab, cannot prove an unrelated effect.
                    args = tool_args if isinstance(tool_args, dict) else {}
                    collector.evidence.pending_operations[span_id or uuid.uuid4().hex] = (
                        name, args.get("tab_id") or context_tab_id,
                    )
                if not succeeded and (collector.evidence.intent or name.startswith("workbench_")):
                    collector.evidence.failed_tools.add(name)
                if name.startswith("browser_") or name in _PAGE_ACTIVITY_TOOLS:
                    key = (name, repr(_parse_tool_args_obj(getattr(call, "tool_args", None))))
                    if succeeded:
                        unverified_tools.discard(key)
                    else:
                        unverified_tools.add(key)
                if span_id:
                    _emit(
                        "tool.end",
                        {
                            "span_id": span_id,
                            "tool_name": name,
                            "kind": kind,
                            "label": label,
                            "status": "done" if succeeded else "error",
                            "duration_ms": duration_ms,
                            "result_preview": result_preview,
                            "result": result_detail,
                        },
                    )
                if name in {
                    "browser_snapshot",
                    "workbench_inspect_page",
                    "workbench_inspect_dataset",
                    "workbench_list_read_targets",
                    "workbench_list_datasets",
                    "workbench_list_page_links",
                }:
                    return
                if name in {"workbench_open_tab", "workbench_follow_link"}:
                    replay_incomplete = True
                    return
                args = _parse_tool_args_obj(getattr(call, "tool_args", None))
                browser_ok = succeeded
                url = args.get("url") if name == "browser_navigate" and isinstance(args, dict) else None
                on_primary_tab = isinstance(args, dict) and args.get("tab_id") in (None, context_tab_id)
                if browser_ok and on_primary_tab and _web_origin(url) in allowed_origins and "?" not in url and "#" not in url:
                    replayable_steps += 1
                    collector.emit_step(tool_op=name, label="打开已授权页面", locator={"url": url})
                    return
                replay_incomplete = True
                if name.startswith("browser_"):
                    collector.emit_step(tool_op=name, label=name, status="done" if browser_ok else "error",
                                        summary="浏览器工具执行成功" if browser_ok else "浏览器未确认执行成功")

            def observe_tool_error(call: Any) -> None:
                raw_name = getattr(call, "tool_name", "")
                kind, name, label = _classify_tool_span(raw_name)
                if collector.evidence.intent or name.startswith("workbench_"):
                    collector.evidence.failed_tools.add(name)
                if name.startswith("browser_") or name in _PAGE_ACTIVITY_TOOLS:
                    unverified_tools.add((name, repr(_parse_tool_args_obj(getattr(call, "tool_args", None)))))
                span_id, duration_ms = _pop_tool_span(call)
                if span_id:
                    _emit(
                        "tool.end",
                        {
                            "span_id": span_id,
                            "tool_name": name,
                            "kind": kind,
                            "label": label,
                            "status": "error",
                            "duration_ms": duration_ms,
                            "result_preview": "工具执行异常",
                            "result": "工具执行异常",
                        },
                    )

            def allow_planned_tool(call: Any) -> bool:
                if fixed:
                    return False
                intent = collector.evidence.intent
                if not intent:
                    return True
                raw = call.tool_name
                allowed = raw in permitted_tools(
                    collector.runtime_permissions, guided=exec_mode == "guided_auto",
                    knowledge=bool(agent.knowledge_bases), route=intent.route,
                    callable_flows=bool(callable_flows_by_id),
                    has_fill_target=bool(intent.fill_target is not None),
                    allow_tab_delegation=bool(collector.delegate_tab_task is not None),
                )
                if allowed and raw == "run_workbench_automation_skill":
                    args = _parse_tool_args_obj(call.tool_args)
                    selected = args.get("skill_slug") if isinstance(args, dict) else None
                    allowed = bool(isinstance(selected, str) and selected in available_flows and (
                        not explicit_skill_slug or selected == explicit_skill_slug
                    ))
                if allowed and raw == "workbench_invoke_saved_flow":
                    args = _parse_tool_args_obj(call.tool_args)
                    fid = args.get("flow_id") if isinstance(args, dict) else None
                    allowed = bool(isinstance(fid, str) and fid in callable_flows_by_id)
                if not allowed:
                    collector.evidence.failed_tools.add(raw)
                return allowed

            entry.context_rail.check_access = collector.check_runtime_access
            entry.context_rail.tool_allowed = allow_planned_tool
            entry.context_rail.tool_start_observer = observe_tool_start
            entry.context_rail.tool_observer = observe_tool
            entry.context_rail.tool_error_observer = observe_tool_error

            if fixed:
                entry.mcp_servers = tuple(agent.mcps or ())
                self._prepare_fixed_read(collector)
            needs_build = not fixed and entry.deep_agent is None
            app_catalog: list[Any] = []
            available_flows: dict[str, Any] = {}
            callable_flows: list[CallableFlowEntry] = []
            callable_flows_by_id: dict[str, CallableFlowEntry] = {}
            explicit_body = ""
            hints = None

            effective_query = (
                user_prompt
                or f"请执行显式选定的技能 `{explicit_skill_slug}` 并汇报结果。"
            )

            if contract:
                effective_query += "\n[Host verification requirements]\n" + contract.model_dump_json(exclude_none=True)

            prior_plan, entry.pending_plan = entry.pending_plan, None
            next_plan: TaskPlan | None = None
            data_run: dict | None = None
            requirements: RunRequirements | None = None
            trial_requested = "draft_trial" in payload or bool(
                prior_plan and prior_plan.draft_id and payload.get("plan_token")
            )
            api_choices = api_catalog(context_tab_id, captured_apis, referenced_tabs, trial=trial_requested)
            stage_tracker = _TurnStageTracker(_emit)
            stage_tracker_box.append(stage_tracker)

            def _compute_binding(current_url: Any) -> str:
                return digest([
                    wb_session_id, payload.get("session_instance_id"), owner_key, app_id, context_tab_id,
                    exec_mode, agent.agent_id, sorted(agent.tool_allowlist), sorted(agent.mcps or []),
                    entry.skills_version, read_targets, collector.read_target_tabs, current_url,
                    {ref.get("tab_id"): (ref.get("snapshot") or {}).get("url") for ref in referenced_tabs if ref.get("tab_id")},
                ])

            binding = _compute_binding(page_snapshot.get("url"))

            readers = self.execution.readers_for(app_id, agent) if runtime_session else {}

            def stop_plan(
                reason: str,
                question: str | None = None,
                *,
                stage: str = "planning",
                exc: BaseException | None = None,
                duration_ms: int | None = None,
                phase: str = "preflight",
                recovery: dict[str, Any] | None = None,
            ) -> None:
                interactive_guidance_reasons = {
                    "clarify", "review", "reviewSnapshot", "reviewDraft",
                    "navigationRequired", "chooseMenu", "confirmMenu", "ambiguousTab",
                }
                is_policy_or_fault = (
                    phase != "preflight"
                    or reason not in interactive_guidance_reasons
                )
                stage_tracker.finish("error" if is_policy_or_fault else "blocked")
                _log_workbench_diag(
                    level=logging.INFO if reason in interactive_guidance_reasons else logging.WARNING,
                    session_id=wb_session_id,
                    turn_id=turn_id,
                    req_id=safe_req_id,
                    stage=stage,
                    reason="workbenchPlan." + reason,
                    exc=exc,
                    duration_ms=duration_ms if duration_ms is not None else int((time.monotonic() - turn_t0) * 1000),
                )
                is_preflight_block = (
                    phase == "preflight"
                    and reason not in {"review", "reviewSnapshot", "reviewDraft"}
                    and not collector.evidence.pending_operations
                    and not collector.pending_effects
                    and not collector.evidence.sources
                    and not collector.delivered_artifacts
                )
                emitted_code = (
                    exc.code
                    if isinstance(exc, WorkbenchError) and exc.code
                    else "WORKBENCH_PLAN_UNRESOLVED"
                )
                _emit("turn.incomplete", {
                    "code": emitted_code,
                    "discard_summary": True,
                    "recoverable": True,
                    "detail_key": "workbenchPlan." + reason,
                    **({"phase": "preflight"} if is_preflight_block else {}),
                    **({"reason_code": reason} if reason else {}),
                    **({"question": question} if question else {}),
                    **({"recovery": recovery} if recovery else {}),
                })

            read_timeout = None
            used_recipe_fast_path = False
            completed_direct_nav_reply: str | None = None

            async def planned_stream(inputs: dict):
                nonlocal requirements, data_run
                intent = collector.evidence.intent
                if intent and intent.route == "answer":
                    yield {"type": "answer", "payload": {"content": intent.answer}}
                elif completed_direct_nav_reply is not None:
                    yield {"type": "answer", "payload": {"content": completed_direct_nav_reply}}
                elif intent and intent.route == "data":
                    heal_model = (
                        None
                        if (
                            used_recipe_fast_path
                            or collector.evidence.contract is not None
                            or (requirements is not None and requirements.trial)
                        )
                        else entry.planner_model
                    )
                    exec_kwargs: dict[str, Any] = {
                        "stage_callback": stage_tracker.start,
                        "planner_model": heal_model,
                        "prompt": user_prompt,
                    }
                    if read_timeout is not None:
                        exec_kwargs["timeout"] = read_timeout
                    await execute_data(
                        intent,
                        collector,
                        api_choices,
                        **exec_kwargs,
                    )
                    healed_intent = collector.evidence.intent
                    if (
                        healed_intent is not None
                        and healed_intent is not intent
                        and requirements is not None
                        and not requirements.contract_digest
                        and not requirements.trial
                        and [g.quote for g in healed_intent.goals] == [g.quote for g in intent.goals]
                        and healed_intent.full_scope == intent.full_scope
                        and healed_intent.kinds == intent.kinds
                    ):
                        requirements = RunRequirements.data(user_prompt, healed_intent, binding, None, None, None)
                        if data_run is not None and runtime_session is not None:
                            data_run = await asyncio.to_thread(
                                self.execution.rebind_observed_data_requirements,
                                runtime_session,
                                data_run,
                                requirements,
                            )
                    yield {"type": "answer", "payload": {"content": "host"}}
                elif fixed:
                    raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "Fixed read requires an admitted data plan")
                else:
                    async for chunk in entry.deep_agent.stream(inputs):
                        yield chunk

            def _resolve_prior_history(limit: int) -> tuple[list[dict[str, Any]], bool]:
                own_turns = load_recent_history_turns(entry.session_dir, limit=limit)
                if own_turns:
                    has_continued = entry.continued_history_active or any(
                        bool(turn.get("continued")) for turn in own_turns
                    )
                    return own_turns, has_continued
                if entry.continued_from_session_id:
                    continued_turns = load_owned_continuation_history_turns(
                        entry.continued_from_session_id,
                        owner_key=owner_key,
                        app_id=app_id,
                        limit=limit,
                    )
                    if continued_turns:
                        marked = [{**turn, "continued": True} for turn in continued_turns]
                        return marked, True
                return [], False

            async def _run_agent() -> None:
                nonlocal reasoning_span_seq, active_reasoning_span_id, next_plan, data_run, requirements, read_timeout
                nonlocal used_recipe_fast_path, completed_direct_nav_reply
                nonlocal api_choices, binding, page_snapshot
                nonlocal app_catalog, available_flows, callable_flows, callable_flows_by_id, explicit_body, hints
                try:
                    # Fail-fast primary-app enterprise forced-blocker & egress gate BEFORE
                    # browser MCP attach (~7s) and Stage-1 LLM planning (~12s) so real policy
                    # blocks return immediately without leaking page snapshots to non-compliant LLMs.
                    from jiuwenswarm.genesis_workbench.delegation_bridge import (
                        preflight_primary_app_policy,
                    )

                    early_preflight_url = str(page_snapshot.get("url") or "")
                    try:
                        preflight_primary_app_policy(
                            wb_session_id=wb_session_id,
                            turn_id=turn_id,
                            owner_key=owner_key,
                            app_id=app_id,
                            app_name=app_name,
                            context_tab_id=context_tab_id,
                            current_url=early_preflight_url,
                            collector=collector,
                            cached_model_entry=entry.cached_model_entry,
                        )
                    except WorkbenchError as early_policy_exc:
                        stop_plan(
                            "policyBlocked",
                            early_policy_exc.message,
                            stage="preflight",
                            exc=early_policy_exc,
                            recovery={"action": "edit_prompt", "original_prompt": user_prompt},
                        )
                        return

                    # Build/reuse DeepAgent inside the streaming task so turn.started and live
                    # preparation progress reach the UI immediately instead of blocking for 20-30s.
                    if needs_build:
                        stage_tracker.start("preparing", "连接当前页面与运行环境", "正在初始化浏览器连接与工具能力")
                        setattr(collector, "on_build_progress", lambda msg: stage_tracker.update(msg))
                        try:
                            entry.deep_agent = await self._build_deep_agent(
                                entry=entry,
                                agent=agent,
                                allowed_origins=allowed_origins,
                                collector=collector,
                            )
                        except (Exception, asyncio.CancelledError) as build_exc:
                            stage_tracker.finish("error")
                            with CancelScope(shield=True):
                                await self._close_agent(entry)
                            if isinstance(build_exc, asyncio.CancelledError):
                                raise
                            logger.warning(
                                "[workbench_runtime] Failed to initialize workbench agent (%s)",
                                type(build_exc).__name__,
                            )
                            _log_workbench_diag(
                                session_id=wb_session_id,
                                turn_id=turn_id,
                                req_id=safe_req_id,
                                stage="preparing",
                                reason=(
                                    build_exc.code
                                    if isinstance(build_exc, WorkbenchError)
                                    else "WORKBENCH_RUNTIME_UNAVAILABLE"
                                ),
                                exc=build_exc,
                                duration_ms=int((time.monotonic() - turn_t0) * 1000),
                            )
                            code, message = (
                                (build_exc.code, build_exc.message) if isinstance(build_exc, WorkbenchError)
                                else ("WORKBENCH_RUNTIME_UNAVAILABLE", "工作台高级运行时暂不可用")
                            )
                            _emit(
                                "turn.error",
                                {
                                    "code": code,
                                    "message": message,
                                    "recoverable": True,
                                },
                            )
                            return
                        finally:
                            setattr(collector, "on_build_progress", None)

                        loaded_history, from_continued_history = await asyncio.to_thread(
                            _resolve_prior_history,
                            _PRIOR_HISTORY_LIMIT,
                        )
                        if from_continued_history:
                            entry.continued_history_active = True
                        if loaded_history:
                            seeded = await self._seed_agent_history(entry, loaded_history)
                            entry.fallback_prior_history = [] if seeded else loaded_history
                        else:
                            entry.fallback_prior_history = []
                        if exec_mode == "guided_auto" and entry.browser_mcp is None and collector.read_registered_browser is None:
                            prep_detail = (
                                "未能从应用目录核验当前页面权限，暂不支持自动操作"
                                if not allowed_origins
                                else "未检测到桌面端页面连接，暂不支持自动操作"
                            )
                            stage_tracker.finish("blocked", prep_detail)
                        else:
                            stage_tracker.finish("done", "运行环境已就绪")

                        # Re-validate egress once _build_deep_agent populates entry.cached_model_entry
                        # before recipe fast-path or Stage-1 LLM planning sends any page content.
                        if entry.cached_model_entry is not None:
                            try:
                                preflight_primary_app_policy(
                                    wb_session_id=wb_session_id,
                                    turn_id=turn_id,
                                    owner_key=owner_key,
                                    app_id=app_id,
                                    app_name=app_name,
                                    context_tab_id=context_tab_id,
                                    current_url=str(page_snapshot.get("url") or ""),
                                    collector=collector,
                                    cached_model_entry=entry.cached_model_entry,
                                )
                            except WorkbenchError as post_build_policy_exc:
                                stop_plan(
                                    "policyBlocked",
                                    post_build_policy_exc.message,
                                    stage="preflight",
                                    exc=post_build_policy_exc,
                                    recovery={"action": "edit_prompt", "original_prompt": user_prompt},
                                )
                                return

                    # Fail fast before burning 20s+ on LLM planning when the org catalog is
                    # confirmed unreachable and the request clearly requires live page/data work.
                    if (
                        not allowed_origins
                        and not fixed
                        and not contract
                        and not attachments
                        and not explicit_skill_slug
                        and not readers
                        and not entry.mcp_servers
                        and is_org_catalog_in_backoff()
                    ):
                        fast_hints = request_hints(user_prompt)
                        needs_page_or_data = not fast_hints.advice and (
                            fast_hints.count
                            or fast_hints.metric
                            or fast_hints.action
                            or fast_hints.full_scope
                            or fast_hints.charts
                            or fast_hints.reconcile
                            or bool(fast_hints.formats)
                            or bool(_PAGE_ACTION_FAST_HINT_RE.search(user_prompt))
                        )
                        if needs_page_or_data:
                            stop_plan(
                                "catalogUnavailable",
                                stage="preparing",
                                duration_ms=int((time.monotonic() - turn_t0) * 1000),
                                recovery={"action": "retry", "original_prompt": user_prompt},
                            )
                            return

                    # Refresh transient page context & catalog for this turn.
                    if runtime_session is None or (
                        exec_mode == "guided_auto" and not fixed and not contract and agent.tool_allowlist
                    ):
                        app_catalog = await asyncio.to_thread(
                            _list_app_skills_catalog, app_id, self._skills_dir,
                        )
                        if runtime_session is not None:
                            available_flows = await asyncio.to_thread(
                                self.execution.dialogue_catalog, runtime_session, agent, app_catalog, explicit_skill_slug,
                            )
                            app_catalog = [manifest for manifest, _ in available_flows.values()]
                    if (runtime_session and explicit_skill_slug in methods
                            and methods[explicit_skill_slug] == payload.get("method_revision")):
                        explicit_body = await asyncio.to_thread(
                            _load_explicit_skill_body, explicit_skill_slug, skill_root, methods[explicit_skill_slug],
                        )

                    # Discover AI-callable saved data recipes and automation flows across authorized open apps.
                    if not fixed and not contract:
                        flow_read_targets: dict[str, list[str]] = dict(read_targets)
                        flow_read_target_tabs: dict[str, str] = dict(collector.read_target_tabs)
                        flow_app_titles: dict[str, str] = {**catalog_titles, **selected_apps, app_id: app_name}
                        # Include uniquely open or session-pinned authorized_open_tabs so A->B saved flows
                        # can be discovered without requiring explicit @mention.
                        open_by_app: dict[str, list[dict[str, str]]] = {}
                        for item in authorized_open_tabs:
                            open_by_app.setdefault(item["app_id"], []).append(item)
                        live_open_ids = {item["tab_id"] for item in authorized_open_tabs}
                        for o_app, o_items in open_by_app.items():
                            if o_app in flow_read_target_tabs.values():
                                continue
                            o_origins = authorized_open_origins.get(o_app) or []
                            if not o_origins:
                                continue
                            chosen_o_tid: str | None = None
                            pinned_o = entry.get_tab_tokens().lookup_pinned_tab(o_app, live_open_ids)
                            if pinned_o:
                                chosen_o_tid = pinned_o
                            elif len(o_items) == 1:
                                chosen_o_tid = o_items[0]["tab_id"]
                            if chosen_o_tid:
                                flow_read_targets[o_app] = list(o_origins)
                                flow_read_target_tabs[chosen_o_tid] = o_app
                                collector.read_targets.setdefault(o_app, list(o_origins))
                                collector.read_target_tabs.setdefault(chosen_o_tid, o_app)
                                read_targets.setdefault(o_app, list(o_origins))
                        draft_bindings_by_app: dict[str, dict[str, Any]] = {}
                        for target_app in set(flow_read_target_tabs.values()):
                            if target_app and target_app in flow_read_targets:
                                try:
                                    draft_bindings_by_app[target_app] = await asyncio.to_thread(
                                        self.execution.draft_binding, target_app, agent_id, exec_mode,
                                        allow_cached_catalog=True,
                                    )
                                except WorkbenchError:
                                    pass
                        callable_flows = await asyncio.to_thread(
                            discover_callable_flows,
                            get_workspace_root_dir(),
                            owner_key=owner_key,
                            read_targets=flow_read_targets,
                            read_target_tabs=flow_read_target_tabs,
                            app_titles=flow_app_titles,
                            draft_bindings_by_app=draft_bindings_by_app,
                        )
                        callable_flows_by_id = {f.flow_id: f for f in callable_flows}

                        async def _invoke_callable_flow(call_args: dict[str, Any]) -> dict[str, Any]:
                            flow_id = str(call_args.get("flow_id") or "").strip()
                            flow_entry = callable_flows_by_id.get(flow_id)
                            if flow_entry is None:
                                raise WorkbenchError(404, "WORKBENCH_FLOW_NOT_FOUND", "未找到该可调用流程或未开启 AI 调用权限")
                            if flow_entry.app_id not in read_targets or collector.read_target_tabs.get(flow_entry.tab_id) != flow_entry.app_id:
                                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "目标应用或标签页未在当前授权范围内")
                            target_origins = read_targets.get(flow_entry.app_id) or []
                            if not target_origins:
                                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "目标应用缺少授权来源")

                            if flow_entry.kind == "data_recipe":
                                if "read_api_data" not in collector.runtime_permissions:
                                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "当前助理缺少读取数据权限")
                                r_store = ObservedRecipeStore(
                                    get_workspace_root_dir(), owner_key=owner_key, app_id=flow_entry.app_id,
                                )
                                recipe = await asyncio.to_thread(r_store.get, flow_entry.ref_id)

                                async def _call_tab_tool(tool_name: str, tool_args: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
                                    if flow_entry.tab_id == context_tab_id and flow_entry.app_id == app_id and collector.read_registered_browser is not None:
                                        async with collector.browser_read_lock:
                                            ok_t, raw_t = await asyncio.wait_for(
                                                collector.read_registered_browser(tool_name, tool_args),
                                                timeout=125.0 if tool_name == "workbench_capture_api" else 15.0,
                                            )
                                        return ok_t, _parse_browser_json_payload(raw_t)
                                    if collector.read_secondary_browser is not None:
                                        async with collector.browser_read_lock:
                                            res_t = await asyncio.wait_for(
                                                collector.read_secondary_browser(flow_entry.tab_id, tool_name, tool_args),
                                                timeout=125.0 if tool_name == "workbench_capture_api" else 15.0,
                                            )
                                        if res_t is not None:
                                            return res_t[0], _parse_browser_json_payload(res_t[1])
                                    return False, {"error": "BROWSER_UNAVAILABLE"}

                                ok_prof, prof_obj = await _call_tab_tool("workbench_page_profile", {})
                                cur_url = str(prof_obj.get("url") or "") if ok_prof else ""
                                ok_apis, apis_obj = await _call_tab_tool("workbench_list_apis", {})
                                live_apis = apis_obj.get("apis") if (ok_apis and isinstance(apis_obj.get("apis"), list)) else []
                                matched_api, _ = match_live_api_for_recipe(
                                    recipe, live_apis, flow_entry.tab_id, current_page_url=cur_url,
                                )
                                if (
                                    matched_api is None
                                    and recipe.menu_path
                                    and exec_mode == "guided_auto"
                                ):
                                    from jiuwenswarm.genesis_workbench.navigation import NavFingerprint

                                    flow_origin = _web_origin(cur_url) or (
                                        target_origins[0] if len(target_origins) == 1 else ""
                                    )
                                    nav_ok_c, _, nav_meta_c = await _run_guided_navigation(
                                        collector,
                                        NavigationTarget(
                                            menu_path=list(recipe.menu_path),
                                            target_hint=recipe.menu_path[-1],
                                            tab_id=flow_entry.tab_id,
                                        ),
                                        mode="unattended",
                                        tab_id=flow_entry.tab_id,
                                        origin=flow_origin,
                                        expected_fingerprint=NavFingerprint.from_dict(recipe.nav_fingerprint),
                                    )
                                    if nav_ok_c:
                                        since_seq = int(nav_meta_c.get("nav_start_seq") or 0)
                                        ok_apis2, apis_obj2 = await _call_tab_tool(
                                            "workbench_list_apis",
                                            {"since_seq": since_seq} if since_seq > 0 else {},
                                        )
                                        live_apis2 = apis_obj2.get("apis") if (ok_apis2 and isinstance(apis_obj2.get("apis"), list)) else []
                                        cur_url2 = str(nav_meta_c.get("url") or cur_url)
                                        matched_api, _ = match_live_api_for_recipe(
                                            recipe, live_apis2 or live_apis, flow_entry.tab_id, current_page_url=cur_url2,
                                        )
                                if matched_api is None:
                                    return {
                                        "ok": False,
                                        "code": "RECIPE_API_NOT_READY",
                                        "flow_id": flow_id,
                                        "flow_name": recipe.name,
                                        "error": f"请先在「{flow_entry.app_name}」标签页打开「{' → '.join(recipe.menu_path) or recipe.name}」对应页面，再重试调用。",
                                    }
                                fetch_all = bool(recipe.full_scope and exec_mode == "guided_auto" and "fetch_paginated" in collector.runtime_permissions)
                                cap_args: dict[str, Any] = {
                                    "req_id": str(matched_api.get("reqId") or ""),
                                    "fetch_all_pages": fetch_all,
                                    "max_pages": 50,
                                    "max_records": 10000,
                                    **({"items_path": recipe.items_path} if recipe.items_path else {}),
                                    **({"page_param": recipe.page_param} if recipe.page_param else {}),
                                }
                                ok_cap, cap_obj = await _call_tab_tool("workbench_capture_api", cap_args)
                                if not ok_cap or cap_obj.get("ok") is not True or not isinstance(cap_obj.get("records"), list):
                                    return {
                                        "ok": False,
                                        "code": str(cap_obj.get("error") or "API_CAPTURE_FAILED"),
                                        "flow_id": flow_id,
                                        "flow_name": recipe.name,
                                        "error": f"调用「{recipe.name}」采集数据失败，请刷新目标页后重试。",
                                    }
                                src_url = str(cap_obj.get("source_url") or "")
                                src_origin = _web_origin(src_url)
                                if src_origin and src_origin.lower() not in {o.lower() for o in target_origins}:
                                    raise WorkbenchError(403, "DATASET_SOURCE_NOT_ALLOWED", "接口来源超出目标应用授权范围")
                                meta, _, _ = await asyncio.to_thread(
                                    save_dataset,
                                    collector.session_dir,
                                    json.dumps(cap_obj["records"], ensure_ascii=False),
                                    name=f"{flow_entry.app_name} · {recipe.name}",
                                    source_app_id=flow_entry.app_id,
                                    source_url=src_url,
                                    pages_fetched=max(1, int(cap_obj.get("pages_fetched") or 1)),
                                    source_kind="api_capture",
                                    source_tab_id=flow_entry.tab_id,
                                    coverage=cap_obj.get("coverage"),
                                    collection=cap_obj.get("collection"),
                                )
                                collector.emit_collection(meta, required_full=fetch_all)
                                collector.field_labels.update(recipe.field_labels)
                                collector.evidence.field_labels.update(recipe.field_labels)
                                try:
                                    await asyncio.to_thread(r_store.mark_run, recipe.recipe_id)
                                except Exception:
                                    pass
                                return {
                                    "ok": True,
                                    "kind": "data_recipe",
                                    "flow_id": flow_id,
                                    "flow_name": recipe.name,
                                    "app_id": flow_entry.app_id,
                                    "app_name": flow_entry.app_name,
                                    "dataset_id": meta["dataset_id"],
                                    "total_records": meta["total_records"],
                                    "columns": meta.get("columns") or [],
                                    "field_labels": dict(recipe.field_labels),
                                    "coverage": meta.get("coverage") or {},
                                }

                            # kind == "automation_flow"
                            if exec_mode != "guided_auto":
                                raise WorkbenchError(403, "READ_ONLY_POLICY_BLOCKED", "当前为仅查看模式，执行页面操作流程需切换至协同模式")
                            src_ds_id = call_args.get("source_dataset_id")
                            field_map = call_args.get("field_mapping")
                            raw_in = call_args.get("inputs")
                            if (
                                flow_entry.risk_tier == "readonly"
                                and not src_ds_id
                                and not flow_entry.inputs
                                and not flow_entry.has_batch_loop
                            ):
                                flow_binding = draft_bindings_by_app.get(flow_entry.app_id)
                                if not isinstance(flow_binding, dict):
                                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无法核验目标流程权限")
                                d_store = DraftStore(get_workspace_root_dir(), flow_binding)
                                doc, _, _ = await asyncio.to_thread(d_store.load_automation_document, flow_entry.ref_id)
                                runner = UnifiedAutomationRunner()
                                res = await asyncio.to_thread(
                                    runner.execute,
                                    document=doc,
                                    namespace=d_store.namespace,
                                    tab_id=flow_entry.tab_id,
                                    execution_mode="execute",
                                    inputs={},
                                    expected_origin=target_origins[0] if target_origins else None,
                                )
                                return {
                                    "ok": res.get("status") == "completed",
                                    "kind": "automation_flow",
                                    "flow_id": flow_id,
                                    "flow_name": flow_entry.name,
                                    "app_id": flow_entry.app_id,
                                    "status": res.get("status"),
                                    "counters": res.get("counters") or {},
                                }
                            src_app_name = ""
                            if isinstance(src_ds_id, str) and src_ds_id.strip():
                                src_ds_id = src_ds_id.strip()
                                await collector.require_dataset_sources([src_ds_id])
                                if src_ds_id in collector.evidence.sources:
                                    src_meta = collector.evidence.sources[src_ds_id]
                                    src_app_id = str(src_meta.get("source_app_id") or "")
                                    src_app_name = str(selected_apps.get(src_app_id) or src_meta.get("name") or src_app_id)
                            else:
                                src_ds_id = None
                            proposal = await asyncio.to_thread(
                                build_proposal_from_dataset,
                                session_dir=entry.session_dir,
                                owner_key=owner_key,
                                entry=flow_entry,
                                source_dataset_id=src_ds_id,
                                field_mapping=field_map,
                                inputs=raw_in,
                                source_app_name=src_app_name,
                                expected_origin=target_origins[0] if target_origins else "",
                            )
                            await asyncio.to_thread(CallableFlowProposalStore(entry.session_dir).save, proposal)
                            card_payload = CallableFlowProposalStore.public_card_payload(proposal)
                            collector.emit_event("ui.flow_proposal", card_payload)
                            return {
                                "ok": True,
                                "kind": "automation_flow",
                                "flow_id": flow_id,
                                "flow_name": flow_entry.name,
                                "status": "confirmation_required",
                                "proposal_id": proposal["proposal_id"],
                                "mode": proposal["mode"],
                                "source_row_count": proposal["source_row_count"],
                                "mapping_display": proposal["mapping_display"],
                                "message": "已生成执行确认卡片并展示给用户，请简洁说明数据条数与字段对应关系，等待用户在卡片上点击「试跑前 3 条」或「确认执行」，切勿绕过卡片直接操作页面。",
                            }

                        collector.invoke_callable_flow = _invoke_callable_flow

                    def _sync_turn_context_rail() -> None:
                        entry.context_rail.set_turn_context(
                            app_id=app_id,
                            app_name=app_name,
                            exec_mode=exec_mode,
                            browser_unavailable=browser_unavailable,
                            page_snapshot=page_snapshot,
                            captured_apis=captured_apis,
                            referenced_tabs=referenced_tabs,
                            mentioned_tabs=mentioned_tabs,
                            open_apps=[
                                {"app_id": target, "title": selected_apps[target]}
                                for target in selected_apps if target in open_app_targets
                            ],
                            catalog_apps=catalog_entries,
                            attachments=attachments,
                            image_attachments=collector.image_attachments,
                            prior_history=entry.fallback_prior_history,
                            continued_history_notice=entry.continued_history_active,
                            explicit_skill_slug=explicit_skill_slug,
                            explicit_skill_body=explicit_body,
                            app_skills_catalog=app_catalog,
                            callable_flows_section=format_callable_flows_section(callable_flows),
                        )

                    _sync_turn_context_rail()
                    if not fixed and not contract and (runtime_session is None or entry.planner_model is None):
                        hints = request_hints(user_prompt)
                        collector.requested_reconciliation = hints.reconcile
                        collector.requested_full_scope = hints.full_scope

                    query = effective_query
                    if (explicit_skill_slug or "method_revision" in payload) and not explicit_body:
                        stop_plan("expired")
                        return
                    token = payload.get("plan_token")
                    trial = None
                    trial_version = None
                    pin = None
                    observed_recipe_id = (
                        str(payload.get("observed_recipe_id") or "").strip()
                        if isinstance(payload.get("observed_recipe_id"), str)
                        else ""
                    )
                    active_recipe: ObservedRecipe | None = None
                    recipe_drifted = False
                    active_menu_path: list[str] = []
                    active_nav_fingerprint: dict[str, Any] | None = None
                    pending_nav_memories: list[tuple[str, Any]] = []
                    memory_hit_turns: list[tuple[str, str, list[str]]] = []
                    non_data_nav_handled = False
                    _nav_memory_stores: dict[str, Any] = {}

                    def _open_nav_memory_for_app(target_app: str) -> Any:
                        key_app = str(target_app or app_id).strip() or app_id
                        if key_app not in _nav_memory_stores:
                            _nav_memory_stores[key_app] = _open_nav_memory(owner_key, key_app)
                        return _nav_memory_stores[key_app]

                    nav_memory_store = _open_nav_memory_for_app(app_id)
                    if fixed and "draft_trial" not in payload and not (token and prior_plan and prior_plan.draft_id):
                        stop_plan("expired")
                        return
                    if runtime_session is not None and (
                        entry.planner_model is not None or token or prior_plan or "draft_trial" in payload or observed_recipe_id
                    ):
                        await collector.check_runtime_access()
                        used_staged_binding = False
                        staged_intent: TaskIntent | None = None
                        if token or contract:
                            if (not prior_plan or not prior_plan.matches(token, binding, contract)
                                    or prior_plan.intent_digest != payload.get("intent_digest")
                                    or prior_plan.original != user_prompt or explicit_skill_slug or attachments):
                                stop_plan("expired")
                                return
                            if "draft_trial" in payload:
                                stop_plan("expired")
                                return
                            if prior_plan.draft_id:
                                store = DraftStore(get_workspace_root_dir(), runtime_session.binding)
                                try:
                                    definition = await asyncio.to_thread(store.load, prior_plan.draft_id)
                                    read_timeout = definition.timeout_ms / 1000 if definition.timeout_ms else None
                                    if prior_plan.pin.get("calendar") != definition.calendar():
                                        stop_plan("dateChanged")
                                        return
                                    definition.recheck_sources(prior_plan.intent, collector.read_target_tabs,
                                                               read_targets, api_choices)
                                except (ValueError, WorkbenchError):
                                    stop_plan("draftInvalid")
                                    return
                            intent = prior_plan.intent
                        elif "draft_trial" in payload:
                            try:
                                trial = Trial.model_validate(payload["draft_trial"])
                                store = DraftStore(get_workspace_root_dir(), runtime_session.binding)
                                definition, trial_version, values, pin = await asyncio.to_thread(
                                    Lifecycle(store, self.execution).preflight, trial,
                                )
                                if (user_prompt != definition.prompt() or attachments or explicit_skill_slug
                                        or payload.get("intent_digest") or "plan_token" in payload):
                                    raise ValueError("Changed draft")
                                intent, trial_contract = prepare_trial(
                                    definition, values, collector.read_target_tabs, read_targets,
                                    api_choices, readers, context_tab_id, calendar=pin.get("calendar"),
                                )
                                sample = digest(definition.bind(values, pin.get("calendar")))
                            except (ValueError, WorkbenchError, TypeError) as exc:
                                changed = isinstance(exc, WorkbenchError) and exc.code == "WORKBENCH_ACTIVATION_CHANGED"
                                stop_plan("revisionChanged" if changed else "draftInvalid")
                                return
                        elif observed_recipe_id:
                            if attachments or explicit_skill_slug:
                                stop_plan("unsupported", stage="planning")
                                return
                            recipe_t0 = time.monotonic()
                            diag_ctx = {"session": wb_session_id, "turn": turn_id, "req": safe_req_id}
                            try:
                                recipe_store = ObservedRecipeStore(
                                    get_workspace_root_dir(), owner_key=owner_key, app_id=app_id,
                                )
                                active_recipe = await asyncio.to_thread(recipe_store.get, observed_recipe_id)
                            except WorkbenchError as exc:
                                stop_plan("draftInvalid", stage="planning", exc=exc)
                                return
                            active_menu_path = list(active_recipe.menu_path)
                            if isinstance(active_recipe.nav_fingerprint, dict):
                                active_nav_fingerprint = dict(active_recipe.nav_fingerprint)
                            if (active_recipe.menu_path or active_recipe.full_scope) and exec_mode != "guided_auto":
                                stop_plan(
                                    "sourcePermission",
                                    stage="planning",
                                    recovery={
                                        "action": "switch_guided_mode",
                                        "original_prompt": active_recipe.original_prompt,
                                    },
                                )
                                return
                            stage_tracker.start("planning", "加载常用任务蓝图", f"「{active_recipe.name}」 · 正在校验当前页面与接口")
                            recipe_tables: list[Any] = []
                            recipe_pagination: dict[str, Any] | None = None

                            async def _refresh_recipe_live_state(since_seq: int = 0) -> tuple[str, bool]:
                                nonlocal api_choices, page_snapshot, binding, recipe_tables, recipe_pagination
                                live_url = str(page_snapshot.get("url") or "").strip()
                                if collector.read_registered_browser is None or not allowed_origins:
                                    return live_url, True
                                try:
                                    async with collector.browser_read_lock:
                                        r_prof: dict[str, Any] = {}
                                        ok_p, p_txt = await asyncio.wait_for(
                                            collector.read_registered_browser("workbench_page_profile", {}),
                                            timeout=12.0,
                                        )
                                        if ok_p:
                                            r_prof = _parse_browser_json_payload(p_txt)
                                            cand_url = str(r_prof.get("url") or "").strip()
                                            if cand_url:
                                                live_url = cand_url
                                        if live_url and _web_origin(live_url) not in allowed_origins:
                                            return live_url, False
                                        if isinstance(r_prof.get("tables"), list):
                                            recipe_tables = r_prof["tables"]
                                        if isinstance(r_prof.get("pagination"), dict):
                                            recipe_pagination = r_prof["pagination"]
                                        if isinstance(r_prof.get("enum_dictionaries"), list):
                                            collector.enum_dictionaries = [
                                                d for d in r_prof["enum_dictionaries"][:12]
                                                if isinstance(d, dict) and isinstance(d.get("map"), dict)
                                            ]
                                        ok_a, a_txt = await asyncio.wait_for(
                                            collector.read_registered_browser(
                                                "workbench_list_apis",
                                                {"since_seq": since_seq} if since_seq > 0 else {},
                                            ),
                                            timeout=12.0,
                                        )
                                        prof_apis = r_prof.get("apis") if isinstance(r_prof.get("apis"), list) else []
                                        raw_list = _parse_browser_json_payload(a_txt).get("apis") if ok_a else None
                                        if since_seq > 0 and ok_a and isinstance(raw_list, list):
                                            # Strictly honor since_seq post-navigation/reload; never fall back to stale profile APIs.
                                            live_source = raw_list
                                        else:
                                            live_source = raw_list if isinstance(raw_list, list) and raw_list else prof_apis
                                        merged_live = _merge_profile_api_alignments(live_source, prof_apis)
                                        api_choices = api_catalog(context_tab_id, merged_live, referenced_tabs, trial=False)
                                        if live_url:
                                            page_snapshot = {
                                                **page_snapshot,
                                                "url": live_url,
                                                "title": r_prof.get("title") or page_snapshot.get("title") or "",
                                            }
                                            binding = _compute_binding(live_url)
                                except Exception:
                                    pass
                                return live_url, True

                            async def _wait_for_recipe_api(
                                since_seq: int,
                                initial_url: str,
                                initial_matched: dict[str, Any] | None,
                                initial_reason: str | None,
                                *,
                                max_wait_s: float = 4.0,
                                poll_interval_s: float = 0.6,
                            ) -> tuple[str, bool, dict[str, Any] | None, str | None]:
                                """Bounded short poll after SPA navigation/reload so slow main list APIs can settle."""
                                cur_u, matched, reason = initial_url, initial_matched, initial_reason
                                if (
                                    matched is not None
                                    or reason not in {"api_path_changed", "no_live_apis", "api_not_paginatable"}
                                    or collector.read_registered_browser is None
                                ):
                                    return cur_u, True, matched, reason
                                deadline_ts = time.monotonic() + max_wait_s
                                while time.monotonic() < deadline_ts:
                                    remaining = deadline_ts - time.monotonic()
                                    if remaining <= 0.05:
                                        break
                                    await asyncio.sleep(min(poll_interval_s, remaining))
                                    cur_u, ok_origin = await _refresh_recipe_live_state(since_seq)
                                    if not ok_origin:
                                        return cur_u, False, None, "origin_blocked"
                                    matched, reason = match_live_api_for_recipe(
                                        active_recipe, api_choices, context_tab_id, current_page_url=cur_u,
                                    )
                                    if matched is not None or reason == "page_path_mismatch":
                                        break
                                return cur_u, True, matched, reason

                            cur_recipe_url, origin_ok = await _refresh_recipe_live_state(0)
                            if not origin_ok:
                                stop_plan("navigationBlocked", stage="planning")
                                return
                            matched_api, drift_reason = match_live_api_for_recipe(
                                active_recipe, api_choices, context_tab_id, current_page_url=cur_recipe_url,
                            )
                            navigated_for_recipe = False
                            on_target_path = bool(
                                active_recipe.target_url_path
                                and cur_recipe_url
                                and _normalize_url_pathname(cur_recipe_url) == _normalize_url_pathname(active_recipe.target_url_path)
                            )
                            # Case S3: Already sitting on target page (or menu-less recipe with unknown target_url_path),
                            # but CDP networkRing has no paginatable capture (e.g., cold MCP attach or stale page_tap).
                            # Reload safely in-place to capture fresh GET.
                            allow_in_place_reload = on_target_path or (
                                not active_recipe.menu_path and not active_recipe.target_url_path
                            )
                            if (
                                matched_api is None
                                and allow_in_place_reload
                                and drift_reason in {"no_live_apis", "api_not_paginatable", "api_path_changed"}
                                and collector.read_registered_browser is not None
                                and "navigate" in collector.runtime_permissions
                            ):
                                stage_tracker.update("当前已在目标页，正在刷新页面以获取实时数据接口")
                                reload_t0 = time.monotonic()
                                reload_ok = False
                                reload_res: dict[str, Any] = {}
                                try:
                                    async with collector.browser_read_lock:
                                        raw_ok, raw_txt = await asyncio.wait_for(
                                            collector.read_registered_browser("workbench_reload_current_page", {"wait_ms": 4500}),
                                            timeout=25.0,
                                        )
                                    reload_res = _parse_browser_json_payload(raw_txt)
                                    reload_ok = bool(raw_ok and reload_res.get("ok") is True and not reload_res.get("error"))
                                except Exception:
                                    reload_ok = False
                                _log_workbench_diag(
                                    level=logging.INFO,
                                    session_id=wb_session_id,
                                    turn_id=turn_id,
                                    req_id=safe_req_id,
                                    stage="recipe_reload",
                                    reason=(
                                        f"recipe_id={active_recipe.recipe_id} ok={int(reload_ok)} "
                                        f"new_apis={int(reload_res.get('new_list_apis') or 0)} "
                                        f"unsafe={int(reload_res.get('unsafe_effect') is True)}"
                                    ),
                                    duration_ms=int((time.monotonic() - reload_t0) * 1000),
                                )
                                if reload_res.get("unsafe_effect") is True:
                                    stage_tracker.finish("error")
                                    _emit("turn.incomplete", {
                                        "code": "WORKBENCH_PAGE_READ_UNVERIFIED",
                                        "pending_operations": [{
                                            "operation_id": f"reload_{uuid.uuid4().hex[:6]}",
                                            "tool": "workbench_reload_current_page",
                                            "tab_id": collector.context_tab_id or "",
                                        }],
                                        "discard_summary": True,
                                        "detail_key": "workbenchRuntime.outcomeUnverified",
                                        "recoverable": True,
                                    })
                                    return
                                if reload_ok:
                                    reload_seq = int(reload_res.get("nav_start_seq") or 0)
                                    cur_recipe_url, origin_ok = await _refresh_recipe_live_state(reload_seq)
                                    if not origin_ok:
                                        stop_plan("navigationBlocked", stage="discovering")
                                        return
                                    matched_api, drift_reason = match_live_api_for_recipe(
                                        active_recipe, api_choices, context_tab_id, current_page_url=cur_recipe_url,
                                    )
                                    if matched_api is None and drift_reason in {"api_path_changed", "no_live_apis", "api_not_paginatable"}:
                                        cur_recipe_url, origin_ok, matched_api, drift_reason = await _wait_for_recipe_api(
                                            reload_seq, cur_recipe_url, matched_api, drift_reason, max_wait_s=3.0,
                                        )
                                        if not origin_ok:
                                            stop_plan("navigationBlocked", stage="discovering")
                                            return
                            # Case S2 / S4: Not on target page (or reload redirected to home / still lacked live API).
                            if matched_api is None and (
                                drift_reason == "page_path_mismatch"
                                or (active_recipe.menu_path and drift_reason in {"no_live_apis", "api_not_paginatable", "api_path_changed"})
                            ):
                                if active_recipe.menu_path:
                                    navigated_for_recipe = True
                                    stage_tracker.finish("done", f"已加载常用任务「{active_recipe.name}」，准备打开目标菜单")
                                    menu_desc = " → ".join(active_recipe.menu_path)
                                    stage_tracker.start("navigating", "打开目标菜单页面", menu_desc)
                                    from jiuwenswarm.genesis_workbench.navigation import NavFingerprint

                                    nav_t0 = time.monotonic()
                                    nav_ok, nav_reason, nav_meta = await _run_guided_navigation(
                                        collector,
                                        NavigationTarget(menu_path=list(active_recipe.menu_path), target_hint=active_recipe.menu_path[-1]),
                                        diag_context=diag_ctx,
                                        mode="unattended",
                                        expected_fingerprint=NavFingerprint.from_dict(active_recipe.nav_fingerprint),
                                    )
                                    if nav_ok and isinstance(nav_meta.get("nav_fingerprint"), dict):
                                        active_nav_fingerprint = dict(nav_meta["nav_fingerprint"])
                                    if collector.evidence.pending_operations:
                                        stage_tracker.finish("error")
                                        _emit("turn.incomplete", {
                                            "code": "WORKBENCH_PAGE_READ_UNVERIFIED",
                                            "pending_operations": [
                                                {"operation_id": key, "tool": tool, "tab_id": tab}
                                                for key, (tool, tab) in collector.evidence.pending_operations.items()
                                            ],
                                            "discard_summary": True,
                                            "detail_key": "workbenchRuntime.outcomeUnverified",
                                            "recoverable": True,
                                        })
                                        return
                                    if not nav_ok:
                                        nav_err = str(nav_meta.get("error") or "").strip()
                                        stop_plan(
                                            nav_reason,
                                            menu_desc or None,
                                            stage="navigating",
                                            duration_ms=int((time.monotonic() - nav_t0) * 1000),
                                            exc=ValueError(f"nav_failed={nav_err}") if nav_err else None,
                                            recovery={
                                                "action": "continue_on_current_page",
                                                "target_menu": list(active_recipe.menu_path),
                                                "original_prompt": active_recipe.original_prompt,
                                                "blocked_url": str(nav_meta.get("url") or page_snapshot.get("url") or ""),
                                            },
                                        )
                                        return
                                    stage_tracker.finish("done", menu_desc)
                                    stage_tracker.start("discovering", "读取目标页面结构与接口", "正在校验页面接口与字段指纹")
                                    nav_start_seq = int(nav_meta.get("nav_start_seq") or 0)
                                    cur_recipe_url, origin_ok = await _refresh_recipe_live_state(nav_start_seq)
                                    if not origin_ok:
                                        stop_plan("navigationBlocked", stage="discovering")
                                        return
                                    matched_api, drift_reason = match_live_api_for_recipe(
                                        active_recipe, api_choices, context_tab_id, current_page_url=cur_recipe_url,
                                    )
                                    if matched_api is None and drift_reason in {"api_path_changed", "no_live_apis", "api_not_paginatable"}:
                                        stage_tracker.update("等待目标列表数据接口返回")
                                        cur_recipe_url, origin_ok, matched_api, drift_reason = await _wait_for_recipe_api(
                                            nav_start_seq, cur_recipe_url, matched_api, drift_reason, max_wait_s=4.0,
                                        )
                                        if not origin_ok:
                                            stop_plan("navigationBlocked", stage="discovering")
                                            return
                                    stage_tracker.finish("done", f"发现 {len(api_choices)} 个数据接口" if api_choices else "目标页已就绪")
                                elif (
                                    active_recipe.target_url_path
                                    and drift_reason == "page_path_mismatch"
                                    and collector.read_registered_browser is not None
                                    and "navigate" in collector.runtime_permissions
                                ):
                                    # Case S4: Blueprint has no menu_path; try following a unique visible same-origin link matching target_url_path.
                                    followed_link = False
                                    follow_seq = 0
                                    try:
                                        async with collector.browser_read_lock:
                                            ok_seq, seq_txt = await asyncio.wait_for(
                                                collector.read_registered_browser("workbench_list_apis", {}),
                                                timeout=8.0,
                                            )
                                            if ok_seq:
                                                follow_seq = int(_parse_browser_json_payload(seq_txt).get("seq") or 0)
                                            ok_links, links_txt = await asyncio.wait_for(
                                                collector.read_registered_browser("workbench_list_visible_links", {}),
                                                timeout=8.0,
                                            )
                                            links_list = _parse_browser_json_payload(links_txt).get("links") if ok_links else []
                                            exp_path = _normalize_url_pathname(active_recipe.target_url_path)
                                            matching_links = [
                                                item for item in (links_list if isinstance(links_list, list) else [])
                                                if isinstance(item, dict)
                                                and isinstance(item.get("url"), str)
                                                and _normalize_url_pathname(item["url"]) == exp_path
                                            ]
                                            if len(matching_links) == 1:
                                                ok_f, f_txt = await asyncio.wait_for(
                                                    collector.read_registered_browser(
                                                        "workbench_follow_visible_link",
                                                        {"url": matching_links[0]["url"]},
                                                    ),
                                                    timeout=20.0,
                                                )
                                                f_res = _parse_browser_json_payload(f_txt)
                                                followed_link = bool(ok_f and f_res.get("ok") is True and not f_res.get("error"))
                                    except Exception:
                                        followed_link = False
                                    if followed_link:
                                        navigated_for_recipe = True
                                        cur_recipe_url, origin_ok = await _refresh_recipe_live_state(follow_seq)
                                        if not origin_ok:
                                            stop_plan("navigationBlocked", stage="discovering")
                                            return
                                        matched_api, drift_reason = match_live_api_for_recipe(
                                            active_recipe, api_choices, context_tab_id, current_page_url=cur_recipe_url,
                                        )
                                        if matched_api is None and drift_reason in {"api_path_changed", "no_live_apis", "api_not_paginatable"}:
                                            cur_recipe_url, origin_ok, matched_api, drift_reason = await _wait_for_recipe_api(
                                                follow_seq, cur_recipe_url, matched_api, drift_reason, max_wait_s=4.0,
                                            )
                                            if not origin_ok:
                                                stop_plan("navigationBlocked", stage="discovering")
                                                return
                            if matched_api is None and drift_reason == "page_path_mismatch":
                                target_label = " → ".join(active_recipe.menu_path) if active_recipe.menu_path else active_recipe.target_url_path
                                stop_plan(
                                    "navigationRequired",
                                    target_label or None,
                                    stage="navigating",
                                    recovery={
                                        "action": "continue_on_current_page",
                                        "target_menu": list(active_recipe.menu_path),
                                        "original_prompt": active_recipe.original_prompt,
                                        "blocked_url": cur_recipe_url,
                                    },
                                )
                                return
                            compiled_intent: TaskIntent | None = None
                            if matched_api is not None:
                                try:
                                    compiled_intent = compile_intent_from_recipe(active_recipe, matched_api, context_tab_id)
                                except (SourceContractError, ValueError) as exc:
                                    drift_reason = f"compile_failed:{type(exc).__name__}"
                                    compiled_intent = None
                            if compiled_intent is not None:
                                used_recipe_fast_path = True
                                intent = compiled_intent
                                collector.field_labels.update(active_recipe.field_labels)
                                collector.evidence.field_labels.update(active_recipe.field_labels)
                                if navigated_for_recipe:
                                    stage_tracker.start("binding", "复用常用任务字段绑定", f"已命中「{active_recipe.name}」 · 跳过模型规划")
                                else:
                                    stage_tracker.update(f"已命中常用任务「{active_recipe.name}」 · 跳过模型规划直接执行")
                                _log_workbench_diag(
                                    level=logging.INFO,
                                    session_id=wb_session_id,
                                    turn_id=turn_id,
                                    req_id=safe_req_id,
                                    stage="recipe_fast_path",
                                    reason=f"recipe_id={active_recipe.recipe_id} hit=1 api={active_recipe.api_url_path}",
                                    duration_ms=int((time.monotonic() - recipe_t0) * 1000),
                                )
                            else:
                                recipe_drifted = True
                                observed_paths = [
                                    _normalize_url_pathname(str(a.get("urlPath") or ""))
                                    for a in api_choices[:6]
                                    if isinstance(a, dict) and a.get("urlPath")
                                ]
                                _log_workbench_diag(
                                    level=logging.INFO,
                                    session_id=wb_session_id,
                                    turn_id=turn_id,
                                    req_id=safe_req_id,
                                    stage="recipe_drift",
                                    reason=(
                                        f"recipe_id={active_recipe.recipe_id} drift={drift_reason or 'unknown'} "
                                        f"expected={active_recipe.api_url_path} "
                                        f"live_paths={','.join(observed_paths) if observed_paths else '-'}"
                                    ),
                                    duration_ms=int((time.monotonic() - recipe_t0) * 1000),
                                )
                                if entry.planner_model is None or (not api_choices and not recipe_tables):
                                    stop_plan(
                                        "sourceMissing",
                                        stage="binding",
                                        recovery={
                                            "action": "continue_on_current_page",
                                            "target_menu": list(active_recipe.menu_path),
                                            "original_prompt": active_recipe.original_prompt,
                                        },
                                    )
                                    return
                                fallback_staged, fallback_prompt = build_staged_fallback_from_recipe(active_recipe)
                                staged_intent = fallback_staged
                                used_staged_binding = True
                                stage_tracker.start("binding", "检测到页面结构变化，正在自动重新匹配字段", f"常用任务「{active_recipe.name}」自愈重绑定")
                                drift_ctx: dict[str, Any] = {
                                    "app": app_name,
                                    "tab": context_tab_id,
                                    "tabs": collector.read_target_tabs,
                                    "url": str(page_snapshot.get("url") or ""),
                                    "page": str(page_snapshot.get("textExcerpt") or "")[:2500],
                                    "tables": recipe_tables[:10],
                                    **({"pagination": recipe_pagination} if recipe_pagination else {}),
                                    "apis": api_choices,
                                    "mode": exec_mode,
                                    "role": agent.name,
                                }
                                bind_hints = [
                                    hint
                                    for dg in (fallback_staged.deferred_goals or [])
                                    for hint in (dg.group_hint, dg.value_hint)
                                    if isinstance(hint, str) and hint.strip()
                                ]
                                expanded_drift_ids: set[str] = set()
                                drift_expanded = False
                                bind_params = inspect.signature(bind_data_intent).parameters
                                bind_kwargs: dict[str, Any] = {}
                                if "progress_callback" in bind_params:
                                    bind_kwargs["progress_callback"] = lambda _step, msg: stage_tracker.update(msg)
                                if "diag_context" in bind_params:
                                    bind_kwargs["diag_context"] = diag_ctx
                                for _drift_try in range(2):
                                    try:
                                        intent = await bind_data_intent(
                                            entry.planner_model,
                                            fallback_prompt,
                                            fallback_staged,
                                            drift_ctx,
                                            **bind_kwargs,
                                        )
                                    except (RequirementConflict, PlanningFailure, Exception) as exc:
                                        if (
                                            isinstance(exc, PlanningFailure)
                                            and not drift_expanded
                                            and exc.reason_code in {"sourceFieldUnresolved", "bindingFailed"}
                                            and await _try_expand_truncated_api_schema(
                                                collector,
                                                drift_ctx,
                                                keyword_hints=bind_hints,
                                                diag_ctx=diag_ctx,
                                                expanded_req_ids=expanded_drift_ids,
                                            )
                                        ):
                                            drift_expanded = True
                                            continue
                                        reason_key = (
                                            str(exc)
                                            if isinstance(exc, RequirementConflict)
                                            else exc.reason_code
                                            if isinstance(exc, PlanningFailure)
                                            else "bindingFailed"
                                        )
                                        stop_plan(
                                            reason_key,
                                            stage="binding",
                                            exc=exc,
                                            recovery={
                                                "action": "continue_on_current_page",
                                                "original_prompt": active_recipe.original_prompt,
                                            },
                                        )
                                        return
                                    if (
                                        intent.route == "clarify"
                                        and not drift_expanded
                                        and await _try_expand_truncated_api_schema(
                                            collector,
                                            drift_ctx,
                                            keyword_hints=bind_hints,
                                            diag_ctx=diag_ctx,
                                            expanded_req_ids=expanded_drift_ids,
                                        )
                                    ):
                                        drift_expanded = True
                                        continue
                                    break
                                if isinstance(drift_ctx.get("apis"), list):
                                    api_choices = drift_ctx["apis"]
                                if intent.route == "clarify":
                                    stop_plan(
                                        "sourceFieldUnresolved",
                                        intent.question,
                                        stage="binding",
                                        recovery={
                                            "action": "continue_on_current_page",
                                            "original_prompt": active_recipe.original_prompt,
                                            "blocked_url": str(page_snapshot.get("url") or ""),
                                        },
                                    )
                                    return
                        else:
                            stage_tracker.start("planning", "解析任务目标与当前页面", "正在理解任务意图、目标页面与执行方式")
                            history, _ = await asyncio.to_thread(_resolve_prior_history, 6)
                            prior_user_requests = [item.get("content", "")[:1200] for item in history if item.get("role") == "user"]
                            prior_clarify = ""
                            if history and history[-1].get("role") == "assistant":
                                last_assistant_text = str(history[-1].get("content") or "").strip()
                                if last_assistant_text and ("候选字段" in last_assistant_text or "请回复确认" in last_assistant_text or "请确认" in last_assistant_text):
                                    prior_clarify = last_assistant_text[:300]
                            prior_full_summary = await asyncio.to_thread(
                                _load_reusable_last_data_summary,
                                entry.session_dir,
                                entry.last_data_summary,
                                app_id=app_id,
                                allowed_origins=allowed_origins,
                            )
                            if prior_full_summary is not None:
                                entry.last_data_summary = prior_full_summary
                            prior_prompt_summary = (
                                {
                                    k: v
                                    for k, v in prior_full_summary.items()
                                    if k not in {"enum_dictionaries", "source_dataset_id", "result_dataset_ids"}
                                }
                                if isinstance(prior_full_summary, dict)
                                else None
                            )
                            resume_on_current_page = payload.get("resume_on_current_page") is True
                            chosen_tab_choice: Any = None
                            raw_tab_choice = payload.get("tab_choice")
                            if isinstance(raw_tab_choice, dict):
                                resolved_tab = entry.get_tab_tokens().consume(
                                    token=str(raw_tab_choice.get("token") or ""),
                                    option_id=str(raw_tab_choice.get("option_id") or ""),
                                    session_id=wb_session_id,
                                )
                                if resolved_tab is None:
                                    stop_plan(
                                        "expired",
                                        stage="preflight",
                                        recovery={"action": "retry", "original_prompt": user_prompt},
                                    )
                                    return
                                tab_origins = authorized_open_origins.get(resolved_tab.app_id) or read_targets.get(resolved_tab.app_id, [])
                                live_authorized_tab_ids = {item["tab_id"] for item in authorized_open_tabs}
                                if context_tab_id:
                                    live_authorized_tab_ids.add(context_tab_id)
                                if not tab_origins or (open_tabs and resolved_tab.tab_id not in live_authorized_tab_ids):
                                    entry.get_tab_tokens().unpin_tab(resolved_tab.app_id, resolved_tab.tab_id)
                                    stop_plan(
                                        "expired",
                                        stage="preflight",
                                        recovery={"action": "retry", "original_prompt": user_prompt},
                                    )
                                    return
                                chosen_tab_choice = resolved_tab
                                collector.read_target_tabs[resolved_tab.tab_id] = resolved_tab.app_id
                                collector.read_targets[resolved_tab.app_id] = list(tab_origins)
                                read_targets[resolved_tab.app_id] = list(tab_origins)
                                if resolved_tab.app_name:
                                    collector.evidence.app_names[resolved_tab.app_id] = resolved_tab.app_name[:80]
                                if not any(item.get("tab_id") == resolved_tab.tab_id for item in referenced_tabs):
                                    referenced_tabs.append({
                                        "tab_id": resolved_tab.tab_id,
                                        "app_id": resolved_tab.app_id,
                                        "title": resolved_tab.title or resolved_tab.app_name,
                                    })
                            authorized_nav_override: list[str] | None = None
                            chosen_nav_choice: Any = None
                            nav_choice_is_secondary = False
                            raw_nav_choice = payload.get("nav_choice")
                            if isinstance(raw_nav_choice, dict):
                                resolved_choice = entry.get_nav_tokens().consume(
                                    token=str(raw_nav_choice.get("token") or ""),
                                    option_id=str(raw_nav_choice.get("option_id") or ""),
                                    session_id=wb_session_id,
                                )
                                if resolved_choice is None:
                                    stop_plan(
                                        "expired",
                                        stage="navigating",
                                        recovery={"action": "retry", "original_prompt": user_prompt},
                                    )
                                    return
                                chosen_nav_choice = resolved_choice
                                choice_tab_id = resolved_choice.target_tab_id or context_tab_id
                                nav_choice_is_secondary = bool(
                                    resolved_choice.target_tab_id and resolved_choice.target_tab_id != context_tab_id
                                )
                                choice_app_id = collector.read_target_tabs.get(choice_tab_id or "", "") or app_id
                                choice_mem_store = _open_nav_memory_for_app(choice_app_id)
                                if (
                                    resolved_choice.rejected_option is not None
                                    and choice_mem_store is not None
                                    and resolved_choice.requested_menu_path
                                ):
                                    choice_origins = collector.origins_for_tab(choice_app_id, choice_tab_id) or allowed_origins
                                    rej_origin = resolved_choice.origin or (
                                        _web_origin(str(page_snapshot.get("url") or ""))
                                        if choice_tab_id == context_tab_id
                                        else ""
                                    )
                                    if not rej_origin and len(choice_origins) == 1:
                                        rej_origin = next(iter(choice_origins))
                                    if rej_origin:
                                        try:
                                            await asyncio.to_thread(
                                                choice_mem_store.record_rejection,
                                                origin=rej_origin,
                                                requested_path=list(resolved_choice.requested_menu_path),
                                                rejected_label=resolved_choice.rejected_option.label,
                                            )
                                        except Exception:
                                            pass
                                if resolved_choice.already_open:
                                    if not nav_choice_is_secondary:
                                        resume_on_current_page = True
                                        active_menu_path = list(resolved_choice.selected.full_menu_path)
                                        active_nav_fingerprint = resolved_choice.selected.to_fingerprint().to_dict()
                                else:
                                    authorized_nav_override = resolved_choice.selected.full_menu_path
                            is_followup_turn = bool(prior_user_requests or prior_full_summary)
                            resume_tables: list[Any] = []
                            resume_pagination: dict[str, Any] | None = None
                            if (resume_on_current_page or is_followup_turn) and collector.read_registered_browser is not None and allowed_origins:
                                try:
                                    async with collector.browser_read_lock:
                                        r_prof: dict[str, Any] = {}
                                        r_url = ""
                                        ok_p, p_txt = await asyncio.wait_for(
                                            collector.read_registered_browser("workbench_page_profile", {}),
                                            timeout=10.0,
                                        )
                                        if ok_p:
                                            r_prof = _parse_browser_json_payload(p_txt)
                                            r_url = str(r_prof.get("url") or "").strip()
                                            if not r_url or _web_origin(r_url) in allowed_origins:
                                                if isinstance(r_prof.get("tables"), list):
                                                    resume_tables = r_prof["tables"]
                                                if isinstance(r_prof.get("pagination"), dict):
                                                    resume_pagination = r_prof["pagination"]
                                                if isinstance(r_prof.get("enum_dictionaries"), list):
                                                    collector.enum_dictionaries = [
                                                        d for d in r_prof["enum_dictionaries"][:12]
                                                        if isinstance(d, dict) and isinstance(d.get("map"), dict)
                                                    ]
                                            if r_url and _web_origin(r_url) in allowed_origins:
                                                r_excerpt = str(r_prof.get("text_excerpt") or r_prof.get("textExcerpt") or "").strip()
                                                page_snapshot = {
                                                    **page_snapshot,
                                                    "url": r_url,
                                                    "title": r_prof.get("title") or page_snapshot.get("title") or "",
                                                    **({"textExcerpt": r_excerpt[:2500]} if r_excerpt else {}),
                                                }
                                                binding = _compute_binding(r_url)
                                        if not r_url or _web_origin(r_url) in allowed_origins:
                                            ok_a, a_txt = await asyncio.wait_for(
                                                collector.read_registered_browser("workbench_list_apis", {}),
                                                timeout=10.0,
                                            )
                                            prof_apis = r_prof.get("apis") if isinstance(r_prof.get("apis"), list) else []
                                            raw_resume_apis: list[dict[str, Any]] = []
                                            if ok_a:
                                                a_obj = _parse_browser_json_payload(a_txt)
                                                if isinstance(a_obj.get("apis"), list):
                                                    raw_resume_apis = a_obj["apis"]
                                            merged_resume_apis = _merge_profile_api_alignments(
                                                raw_resume_apis or prof_apis,
                                                prof_apis,
                                            )
                                            if merged_resume_apis:
                                                api_choices = api_catalog(
                                                    context_tab_id, merged_resume_apis, referenced_tabs, trial=trial_requested,
                                                )
                                except Exception:
                                    pass
                            if chosen_nav_choice is not None and chosen_nav_choice.already_open:
                                choice_tab_id = chosen_nav_choice.target_tab_id or context_tab_id
                                choice_app_id = (
                                    collector.read_target_tabs.get(choice_tab_id or "", "")
                                    or next(
                                        (
                                            it["app_id"]
                                            for it in authorized_open_tabs
                                            if it.get("tab_id") == choice_tab_id
                                        ),
                                        "",
                                    )
                                    or app_id
                                )
                                choice_origins = (
                                    collector.origins_for_tab(choice_app_id, choice_tab_id)
                                    or authorized_open_origins.get(choice_app_id)
                                    or allowed_origins
                                )
                                choice_origin = chosen_nav_choice.origin or (
                                    _web_origin(str(page_snapshot.get("url") or ""))
                                    if choice_tab_id == context_tab_id
                                    else ""
                                )
                                if not choice_origin and len(choice_origins) == 1:
                                    choice_origin = next(iter(choice_origins))
                                if choice_origin and chosen_nav_choice.requested_menu_path:
                                    from jiuwenswarm.genesis_workbench.navigation import PendingNavMemory

                                    pending_nav_memories.append((
                                        choice_app_id,
                                        PendingNavMemory(
                                            origin=choice_origin,
                                            requested_path=chosen_nav_choice.requested_menu_path,
                                            resolved_path=tuple(
                                                chosen_nav_choice.selected.full_menu_path
                                                if nav_choice_is_secondary
                                                else (active_menu_path or chosen_nav_choice.selected.full_menu_path)
                                            ),
                                            fingerprint=chosen_nav_choice.selected.to_fingerprint(),
                                        ),
                                    ))
                            has_reusable_ctx = bool(
                                isinstance(prior_prompt_summary, dict)
                                and prior_prompt_summary.get("reusable_dataset_id")
                            )
                            primary_nav_override = authorized_nav_override if not nav_choice_is_secondary else None
                            if primary_nav_override:
                                # User explicitly chose a different target menu on the primary tab: do not expose
                                # stale/rejected page APIs to Stage-1 planning.
                                prompt_apis = []
                            elif has_reusable_ctx and len(api_choices) > 5:
                                # Keep aligned and list APIs first so follow-up planning stays compact & fast.
                                ranked_apis = sorted(
                                    api_choices,
                                    key=lambda item: (
                                        1 if isinstance(item, dict) and item.get("tableAlignment") else 0,
                                        1 if isinstance(item, dict) and (item.get("itemCount") or 0) > 0 else 0,
                                    ),
                                    reverse=True,
                                )
                                prompt_apis = ranked_apis[:5]
                            else:
                                prompt_apis = api_choices
                            prompt_page_limit = 800 if has_reusable_ctx else 2500
                            prompt_skills = [*declared_skills, *sorted(available_flows)][:16 if has_reusable_ctx else 32]
                            prompt_open_tabs = [
                                {
                                    "tab_id": item["tab_id"],
                                    "app_id": item["app_id"],
                                    "app_name": (
                                        collector.evidence.app_names.get(item["app_id"])
                                        or catalog_titles.get(item["app_id"])
                                        or item.get("title")
                                        or item["app_id"]
                                    )[:80],
                                    "title": item.get("title", "")[:120],
                                    "url_path": safe_tab_url_path(item.get("url")),
                                }
                                for item in authorized_open_tabs[:16]
                            ]
                            context = {
                                "app": app_name, "tab": context_tab_id, "tabs": collector.read_target_tabs,
                                **({"open_tabs": prompt_open_tabs} if prompt_open_tabs else {}),
                                "url": str(page_snapshot.get("url") or ""),
                                "page": str(page_snapshot.get("textExcerpt") or "")[:prompt_page_limit],
                                "apis": prompt_apis,
                                **({"nav_target_override": list(primary_nav_override)} if primary_nav_override else {}),
                                **({"tables": resume_tables[:10]} if resume_tables and not primary_nav_override else {}),
                                **({"pagination": resume_pagination} if resume_pagination and not primary_nav_override else {}),
                                **({"user_confirmed_on_target_page": True} if resume_on_current_page and (api_choices or resume_tables) else {}),
                                **({"prior_turn_summary": prior_prompt_summary} if prior_prompt_summary and not primary_nav_override else {}),
                                **({"prior_assistant_clarification": prior_clarify} if prior_clarify else {}),
                                "other_pages": [{"tab": item.get("tab_id"), "title": str(item.get("title"))[:120],
                                                 "text": str((item.get("snapshot") or {}).get("textExcerpt") or "")[:800]}
                                                for item in referenced_tabs],
                                "mode": exec_mode, "selected_skill": explicit_skill_slug,
                                "role": agent.name, "role_description": agent.description[:500],
                                "knowledge_available": bool(agent.knowledge_bases),
                                "snapshot_readers": [
                                    {"server": reader.server, "tool": reader.tool, "fields": dict(reader.fields),
                                     "scope_fields": reader.scope_fields, "scope_columns": dict(reader.scope_columns),
                                     "units": dict(reader.units), "measures": dict(reader.measures), "path": ["items"]}
                                    for reader in readers.values()
                                ],
                                "mcps": entry.mcp_servers, "skills": prompt_skills,
                                **({"callable_flows": [f.to_prompt_dict() for f in callable_flows]} if callable_flows else {}),
                                "attachments": [str(a.get("filename", ""))[:120] for a in attachments[:5] if isinstance(a, dict)],
                                "prior_user_requests": prior_user_requests,
                            }
                            resumed_ticket: CrossTabResumeTicket | None = None
                            raw_resume_ticket_id = payload.get("resume_ticket_id")
                            if (
                                isinstance(raw_resume_ticket_id, str)
                                and re.fullmatch(RESUME_TICKET_PATTERN, raw_resume_ticket_id.strip())
                                and (isinstance(raw_nav_choice, dict) or resume_on_current_page)
                            ):
                                nav_tok_for_resume = (
                                    str(raw_nav_choice.get("token") or "").strip() or None
                                    if isinstance(raw_nav_choice, dict)
                                    else None
                                )
                                resumed_ticket = entry.get_resume_tickets().consume(
                                    ticket_id=raw_resume_ticket_id.strip(),
                                    session_id=wb_session_id,
                                    owner_key=owner_key,
                                    user_prompt=user_prompt,
                                    nav_token=nav_tok_for_resume,
                                )
                                _log_workbench_diag(
                                    level=logging.INFO,
                                    session_id=wb_session_id,
                                    turn_id=turn_id,
                                    req_id=safe_req_id,
                                    stage="resume_ticket",
                                    reason=(
                                        f"hit completed={len(resumed_ticket.completed_steps)}"
                                        if resumed_ticket is not None
                                        else "expired_or_mismatch_fallback"
                                    ),
                                )
                            plan_t0 = time.monotonic()
                            diag_ctx = {"session": wb_session_id, "turn": turn_id, "req": safe_req_id}
                            schema_expanded_once = False
                            expanded_req_ids: set[str] = set()
                            resumed_intent_ok = False
                            if resumed_ticket is not None:
                                try:
                                    intent = TaskIntent.model_validate(resumed_ticket.intent_dump)
                                    resumed_intent_ok = True
                                except Exception:
                                    resumed_ticket = None
                            if not resumed_intent_ok:
                                interpret_params = inspect.signature(interpret).parameters
                                interpret_kwargs: dict[str, Any] = {}
                                if "progress_callback" in interpret_params:
                                    interpret_kwargs["progress_callback"] = lambda _step, msg: stage_tracker.update(msg)
                                if "diag_context" in interpret_params:
                                    interpret_kwargs["diag_context"] = diag_ctx
                                for _plan_attempt in range(2):
                                    try:
                                        intent = await interpret(
                                            entry.planner_model,
                                            effective_query,
                                            context,
                                            **interpret_kwargs,
                                        )
                                    except RequirementConflict as exc:
                                        stop_plan(
                                            str(exc),
                                            stage="planning",
                                            exc=exc,
                                            duration_ms=int((time.monotonic() - plan_t0) * 1000),
                                            recovery={"action": "edit_prompt", "original_prompt": user_prompt},
                                        )
                                        return
                                    except PlanningFailure as exc:
                                        if (
                                            not schema_expanded_once
                                            and exc.reason_code == "sourceFieldUnresolved"
                                            and await _try_expand_truncated_api_schema(
                                                collector,
                                                context,
                                                diag_ctx=diag_ctx,
                                                expanded_req_ids=expanded_req_ids,
                                            )
                                        ):
                                            schema_expanded_once = True
                                            stage_tracker.update("检测到接口字段较多，正在展开完整字段目录重新匹配")
                                            continue
                                        plan_rec_action = (
                                            "retry"
                                            if exc.reason_code == "timeout"
                                            else "continue_on_current_page"
                                            if exc.reason_code in {"sourceMultiple", "sourceFieldUnresolved", "sourceMissing"}
                                            else "edit_prompt"
                                        )
                                        stop_plan(
                                            exc.reason_code,
                                            stage="planning",
                                            exc=exc,
                                            duration_ms=int((time.monotonic() - plan_t0) * 1000),
                                            recovery={
                                                "action": plan_rec_action,
                                                "original_prompt": user_prompt,
                                            },
                                        )
                                        return
                                    except Exception as exc:
                                        stop_plan(
                                            "invalid",
                                            stage="planning",
                                            exc=exc,
                                            duration_ms=int((time.monotonic() - plan_t0) * 1000),
                                            recovery={"action": "edit_prompt", "original_prompt": user_prompt},
                                        )
                                        return
                                    if (
                                        intent.route == "clarify"
                                        and not schema_expanded_once
                                        and await _try_expand_truncated_api_schema(
                                            collector,
                                            context,
                                            diag_ctx=diag_ctx,
                                            expanded_req_ids=expanded_req_ids,
                                        )
                                    ):
                                        schema_expanded_once = True
                                        stage_tracker.update("检测到接口字段较多，正在展开完整字段目录重新匹配")
                                        continue
                                    break
                            if isinstance(context.get("apis"), list):
                                api_choices = context["apis"]
                            _log_workbench_diag(
                                level=logging.INFO,
                                session_id=wb_session_id,
                                turn_id=turn_id,
                                req_id=safe_req_id,
                                stage="planning",
                                reason=(
                                    f"route={intent.route} "
                                    f"goals={len(intent.deferred_goals) if intent.route == 'staged_data' else len(intent.goals)} "
                                    f"full_scope={int(intent.full_scope)}"
                                ),
                                duration_ms=int((time.monotonic() - plan_t0) * 1000),
                            )
                            if intent.route == "clarify":
                                stop_plan(
                                    "clarify",
                                    intent.question,
                                    recovery={"action": "edit_prompt", "original_prompt": user_prompt},
                                )
                                return
                            if (explicit_skill_slug and intent.route != "skill"
                                    or intent.route == "mcp" and not entry.mcp_servers
                                    or intent.route in {"data", "staged_data"} and attachments):
                                stop_plan(
                                    "unsupported",
                                    recovery={"action": "edit_prompt", "original_prompt": user_prompt},
                                )
                                return
                            nav_override_consumed = False

                            async def _execute_guided_nav_stage(
                                nav_target_obj: NavigationTarget | None,
                                *,
                                target_tab_id: str | None = None,
                                target_app_id: str | None = None,
                                allow_nav_override: bool = True,
                                on_pause_recovery: Callable[[dict[str, Any]], None] | None = None,
                            ) -> tuple[bool, dict[str, Any], str]:
                                nonlocal active_menu_path, active_nav_fingerprint, nav_override_consumed
                                eff_tab_id = (
                                    target_tab_id
                                    or (nav_target_obj.tab_id if nav_target_obj else None)
                                    or (chosen_nav_choice.target_tab_id if chosen_nav_choice is not None else None)
                                    or context_tab_id
                                )
                                eff_app_id = (
                                    target_app_id
                                    or collector.read_target_tabs.get(eff_tab_id or "", "")
                                    or app_id
                                )
                                eff_app_name = (
                                    collector.evidence.app_names.get(eff_app_id)
                                    or catalog_titles.get(eff_app_id)
                                    or (app_name if eff_app_id == app_id else eff_app_id)
                                )
                                is_secondary_tab = bool(eff_tab_id and eff_tab_id != context_tab_id)
                                override_matches_tab = bool(
                                    allow_nav_override
                                    and not nav_override_consumed
                                    and authorized_nav_override
                                    and (
                                        chosen_nav_choice is None
                                        or not chosen_nav_choice.target_tab_id
                                        or chosen_nav_choice.target_tab_id == eff_tab_id
                                    )
                                )
                                if override_matches_tab:
                                    nav_override_consumed = True
                                effective_nav_target = (
                                    NavigationTarget(
                                        menu_path=list(authorized_nav_override),
                                        target_hint=authorized_nav_override[-1],
                                        tab_id=eff_tab_id,
                                    )
                                    if override_matches_tab and authorized_nav_override
                                    else nav_target_obj
                                )
                                if effective_nav_target and effective_nav_target.menu_path:
                                    active_menu_path = list(effective_nav_target.menu_path)
                                menu_desc = " → ".join(effective_nav_target.menu_path) if effective_nav_target else ""
                                stage_title = (
                                    f"打开「{eff_app_name}」菜单页面" if is_secondary_tab else "打开目标菜单页面"
                                )
                                eff_origins = (
                                    collector.origins_for_tab(eff_app_id, eff_tab_id)
                                    if eff_tab_id
                                    else list(allowed_origins)
                                ) or list(allowed_origins)
                                tab_url_hint = ""
                                if not is_secondary_tab:
                                    tab_url_hint = str(page_snapshot.get("url") or "")
                                else:
                                    for item in authorized_open_tabs:
                                        if item.get("tab_id") == eff_tab_id and item.get("url"):
                                            tab_url_hint = item["url"]
                                            break
                                if exec_mode != "guided_auto":
                                    stage_tracker.start("navigating", stage_title, menu_desc)
                                    stop_plan(
                                        "navigationRequired",
                                        menu_desc or None,
                                        stage="navigating",
                                        recovery={
                                            "action": "continue_on_current_page",
                                            "target_menu": list(effective_nav_target.menu_path) if effective_nav_target else [],
                                            "original_prompt": user_prompt,
                                            "blocked_url": tab_url_hint,
                                            **({"target_tab_id": eff_tab_id} if eff_tab_id else {}),
                                            **({"target_app_name": eff_app_name} if is_secondary_tab and eff_app_name else {}),
                                        },
                                    )
                                    return False, {}, menu_desc
                                stage_tracker.start("navigating", stage_title, menu_desc)
                                nav_origin = _web_origin(tab_url_hint)
                                if not nav_origin and len(eff_origins) == 1:
                                    nav_origin = next(iter(eff_origins))
                                eff_nav_memory = _open_nav_memory_for_app(eff_app_id)
                                nav_ok, nav_reason, nav_meta = await _run_guided_navigation(
                                    collector,
                                    effective_nav_target,
                                    planner_model=entry.planner_model,
                                    prompt=user_prompt,
                                    diag_context=diag_ctx,
                                    tab_id=eff_tab_id,
                                    session_decisions=entry.get_nav_tokens(),
                                    authorized_override=override_matches_tab,
                                    memory=eff_nav_memory,
                                    origin=nav_origin,
                                    expected_fingerprint=(
                                        chosen_nav_choice.selected.to_fingerprint()
                                        if override_matches_tab and chosen_nav_choice is not None
                                        else None
                                    ),
                                )
                                if nav_ok and isinstance(nav_meta.get("resolved_menu_path"), list) and nav_meta["resolved_menu_path"]:
                                    active_menu_path = list(nav_meta["resolved_menu_path"])
                                if nav_ok and isinstance(nav_meta.get("nav_fingerprint"), dict):
                                    active_nav_fingerprint = dict(nav_meta["nav_fingerprint"])
                                if nav_ok and override_matches_tab and chosen_nav_choice is not None and not chosen_nav_choice.already_open:
                                    from jiuwenswarm.genesis_workbench.navigation import NavFingerprint, PendingNavMemory

                                    resolved_path_list = list(active_menu_path or chosen_nav_choice.selected.full_menu_path)
                                    resolved_origin = _web_origin(str(nav_meta.get("url") or "")) or nav_origin
                                    if chosen_nav_choice.requested_menu_path:
                                        entry.get_nav_tokens().confirm_alias(
                                            chosen_nav_choice.requested_menu_path,
                                            resolved_path_list,
                                            origin=resolved_origin,
                                            tab_id=eff_tab_id,
                                        )
                                    fp_live = (
                                        NavFingerprint.from_dict(active_nav_fingerprint)
                                        or chosen_nav_choice.selected.to_fingerprint()
                                    )
                                    if resolved_origin and chosen_nav_choice.requested_menu_path:
                                        pending_nav_memories.append((
                                            eff_app_id,
                                            PendingNavMemory(
                                                origin=resolved_origin,
                                                requested_path=chosen_nav_choice.requested_menu_path,
                                                resolved_path=tuple(resolved_path_list),
                                                fingerprint=fp_live,
                                            ),
                                        ))
                                if (
                                    nav_ok
                                    and nav_meta.get("memory_hit") is True
                                    and nav_origin
                                    and isinstance(nav_meta.get("memory_requested_path"), list)
                                ):
                                    memory_hit_turns.append((eff_app_id, nav_origin, list(nav_meta["memory_requested_path"])))
                                if collector.evidence.pending_operations:
                                    stage_tracker.finish("error")
                                    _emit("turn.incomplete", {
                                        "code": "WORKBENCH_PAGE_READ_UNVERIFIED",
                                        "pending_operations": [
                                            {"operation_id": key, "tool": tool, "tab_id": tab}
                                            for key, (tool, tab) in collector.evidence.pending_operations.items()
                                        ],
                                        "discard_summary": True,
                                        "detail_key": "workbenchRuntime.outcomeUnverified",
                                        "recoverable": True,
                                    })
                                    return False, nav_meta, menu_desc
                                if not nav_ok:
                                    raw_nav_options = nav_meta.get("options")
                                    if (
                                        nav_reason in {"chooseMenu", "confirmMenu"}
                                        and isinstance(raw_nav_options, list)
                                        and raw_nav_options
                                    ):
                                        rec_action = "confirm_menu" if nav_reason == "confirmMenu" else "choose_menu"
                                        req_path_for_issue = (
                                            list(chosen_nav_choice.requested_menu_path)
                                            if override_matches_tab and chosen_nav_choice is not None and chosen_nav_choice.requested_menu_path
                                            else (
                                                list(nav_target_obj.menu_path)
                                                if nav_target_obj and nav_target_obj.menu_path
                                                else (list(effective_nav_target.menu_path) if effective_nav_target else [])
                                            )
                                        )
                                        issue_origin = _web_origin(str(nav_meta.get("url") or "")) or nav_origin
                                        issued_recovery = entry.get_nav_tokens().issue(
                                            session_id=wb_session_id,
                                            turn_id=turn_id,
                                            action=rec_action,
                                            requested_menu_path=req_path_for_issue,
                                            original_prompt=user_prompt,
                                            raw_options=raw_nav_options,
                                            raw_alternatives=(
                                                nav_meta.get("alternatives")
                                                if isinstance(nav_meta.get("alternatives"), list)
                                                else None
                                            ),
                                            blocked_url=str(nav_meta.get("url") or tab_url_hint or ""),
                                            target_tab_id=eff_tab_id,
                                            origin=issue_origin,
                                        )
                                        if issued_recovery is not None:
                                            if is_secondary_tab and eff_app_name:
                                                issued_recovery["target_app_name"] = eff_app_name
                                            if on_pause_recovery is not None:
                                                on_pause_recovery(issued_recovery)
                                            opened_path_list = nav_meta.get("resolved_menu_path")
                                            hint_text = (
                                                " → ".join(str(p) for p in opened_path_list if p)
                                                if nav_reason == "confirmMenu" and isinstance(opened_path_list, list) and opened_path_list
                                                else menu_desc
                                            )
                                            stop_plan(
                                                nav_reason,
                                                hint_text or None,
                                                stage="navigating",
                                                recovery=issued_recovery,
                                            )
                                            return False, nav_meta, menu_desc
                                    nav_err = str(nav_meta.get("error") or "").strip()
                                    nav_subreason = str(nav_meta.get("reason") or "").strip()
                                    raw_keys = nav_meta.get("changed_keys")
                                    key_hint = (
                                        ":" + ",".join(str(k)[:40] for k in raw_keys[:4])
                                        if isinstance(raw_keys, list) and raw_keys
                                        else ""
                                    )
                                    nav_diag_detail = (
                                        f"{nav_err}({nav_subreason}{key_hint})"
                                        if nav_subreason
                                        else nav_err
                                    )
                                    manual_rec: dict[str, Any] = {
                                        "action": "continue_on_current_page",
                                        "target_menu": list(effective_nav_target.menu_path) if effective_nav_target else [],
                                        "original_prompt": user_prompt,
                                        "blocked_url": tab_url_hint,
                                        **({"target_tab_id": eff_tab_id} if eff_tab_id else {}),
                                        **({"target_app_name": eff_app_name} if is_secondary_tab and eff_app_name else {}),
                                    }
                                    if on_pause_recovery is not None:
                                        on_pause_recovery(manual_rec)
                                    stop_plan(
                                        nav_reason or "navigationBlocked",
                                        menu_desc or None,
                                        stage="navigating",
                                        exc=ValueError(f"nav_failed={nav_diag_detail}") if nav_diag_detail else None,
                                        recovery=manual_rec,
                                    )
                                    return False, nav_meta, menu_desc
                                disclosed = nav_meta.get("disclosed_match")
                                if nav_meta.get("memory_hit") is True and isinstance(disclosed, dict) and disclosed.get("actual"):
                                    stage_tracker.finish(
                                        "done",
                                        f"已按已确认记忆打开「{disclosed['actual']}」（对应请求：{disclosed.get('requested') or menu_desc}）",
                                    )
                                elif isinstance(disclosed, dict) and disclosed.get("actual") and disclosed.get("requested"):
                                    stage_tracker.finish(
                                        "done",
                                        f"已打开「{disclosed['actual']}」（对应请求：{disclosed['requested']}）",
                                    )
                                else:
                                    stage_tracker.finish("done", " → ".join(active_menu_path) if active_menu_path else menu_desc)
                                return True, nav_meta, menu_desc

                            from jiuwenswarm.genesis_workbench.delegation_bridge import (
                                TurnDelegationCoordinator,
                                TurnDelegationDeps,
                            )

                            def _build_multi_source_ctx() -> MultiSourceContext:
                                return MultiSourceContext(
                                    wb_session_id=wb_session_id,
                                    turn_id=turn_id,
                                    owner_key=owner_key,
                                    app_id=app_id,
                                    app_name=app_name,
                                    context_tab_id=context_tab_id,
                                    exec_mode=exec_mode,
                                    user_prompt=user_prompt,
                                    page_snapshot=page_snapshot,
                                    authorized_open_tabs=authorized_open_tabs,
                                    authorized_open_origins=authorized_open_origins,
                                    read_targets=read_targets,
                                    open_app_targets=open_app_targets,
                                    catalog_titles=catalog_titles,
                                    collector=collector,
                                    tab_tokens=entry.get_tab_tokens(),
                                    planner_model=entry.planner_model,
                                    diag_ctx=diag_ctx,
                                    stage_tracker=stage_tracker,
                                    chosen_nav_choice=chosen_nav_choice,
                                    stop_plan=stop_plan,
                                    execute_guided_nav_stage=_execute_guided_nav_stage,
                                    open_tab=_open_tab if exec_mode == "guided_auto" else None,
                                    parse_browser_json=_parse_browser_json_payload,
                                    merge_profile_api_alignments=_merge_profile_api_alignments,
                                    workspace_root=get_workspace_root_dir(),
                                    settle_max_retries=_DISCOVER_SETTLE_MAX_RETRIES,
                                    settle_interval_s=_DISCOVER_SETTLE_INTERVAL_S,
                                    resume_store=entry.get_resume_tickets(),
                                    resumed_ticket=resumed_ticket,
                                    resume_on_current_page=resume_on_current_page,
                                    intent_dump=intent.model_dump(exclude_none=True),
                                    inspect_target_form=_inspect_target_form,
                                    resolve_tab_assistant=delegation_coord.resolve_tab_assistant,
                                    validate_turn_egress=delegation_coord.validate_turn_egress,
                                    execute_tab_delegation=delegation_coord.execute_plan_item_delegation,
                                )

                            delegation_coord = TurnDelegationCoordinator(TurnDelegationDeps(
                                wb_session_id=wb_session_id,
                                turn_id=turn_id,
                                owner_key=owner_key,
                                app_id=app_id,
                                app_name=app_name,
                                context_tab_id=context_tab_id,
                                exec_mode=exec_mode,
                                user_prompt=user_prompt,
                                page_snapshot=page_snapshot,
                                authorized_open_tabs=authorized_open_tabs,
                                authorized_open_origins=authorized_open_origins,
                                catalog_titles=catalog_titles,
                                collector=collector,
                                session_dir=entry.session_dir,
                                planner_model=entry.planner_model,
                                cached_model_entry=entry.cached_model_entry,
                                nav_tokens=entry.get_nav_tokens(),
                                diag_ctx=diag_ctx,
                                cancel_event=entry.active_cancel_event,
                                run_guided_navigation=_run_guided_navigation,
                                open_nav_memory_for_app=_open_nav_memory_for_app,
                                web_origin=_web_origin,
                                inspect_target_form=_inspect_target_form,
                                build_multi_source_ctx=_build_multi_source_ctx,
                            ))
                            collector.delegate_tab_task = delegation_coord.delegate_tab_task_tool

                            # P0-1: Defense-in-depth re-check of primary-app forced-blocker, egress (Q-01),
                            # and S4 vision gate before dispatching if URL changed or envelope was not yet established.
                            if (
                                collector.active_egress_envelope is None
                                or str(page_snapshot.get("url") or "") != early_preflight_url
                            ):
                                try:
                                    delegation_coord.preflight_primary_app()
                                except WorkbenchError as pre_egress_exc:
                                    stop_plan(
                                        "policyBlocked",
                                        pre_egress_exc.message,
                                        stage="preflight",
                                        exc=pre_egress_exc,
                                        recovery={"action": "edit_prompt", "original_prompt": user_prompt},
                                    )
                                    return

                            if intent.route == "multi_source":
                                non_data_nav_handled = True
                                stage_tracker.finish("done", f"已识别跨 {len(intent.tab_plans)} 个系统联合分析计划")
                                collector.evidence.intent = intent
                                collector.requested_full_scope = bool(
                                    intent.full_scope or any(p.full_scope for p in intent.tab_plans)
                                )
                                ms_ok, collected_catalog = await _ms_run_multi_source_collection(
                                    _build_multi_source_ctx(), intent,
                                )
                                if not ms_ok:
                                    return
                                datasets_mapping = {item["alias"]: item["dataset_id"] for item in collected_catalog}
                                if intent.fill_target is not None:
                                    stage_tracker.start("analyzing", "整理数据并生成跨标签表单预填建议", f"已就绪 {len(collected_catalog)} 份数据集与目标表单")
                                    inspected_forms_payload = [
                                        form_obj.to_llm_payload()
                                        for form_obj in collector.inspected_target_forms.values()
                                    ]
                                    query += (
                                        "\n[Multi-source datasets & target form collected by host; DO NOT attempt raw browser writes]\n"
                                        "Available datasets: "
                                        + json.dumps(datasets_mapping, ensure_ascii=False)
                                        + "\nCollected dataset schemas (row-free metadata):\n"
                                        + json.dumps(collected_catalog, ensure_ascii=False)
                                        + "\nInspected target form fields (use exact `field_id` in `workbench_propose_fill_plan` with `target_tab_id` and `source_dataset_id`):\n"
                                        + json.dumps(inspected_forms_payload, ensure_ascii=False)
                                        + "\nIf multiple datasets need joining/aggregation, call `workbench_query_datasets` with `save_as_dataset=true` first, "
                                        "otherwise inspect the dataset with `workbench_inspect_dataset`, then call `workbench_propose_fill_plan`."
                                    )
                                else:
                                    stage_tracker.start("analyzing", "多源 SQL 联合计算与交付", f"已就绪 {len(collected_catalog)} 份数据集，正在执行只读 SQL 关联分析")
                                    query += (
                                        "\n[Multi-source datasets collected by host; DO NOT attempt browser collection]\n"
                                        "Use `workbench_query_datasets` with `datasets="
                                        + json.dumps(datasets_mapping, ensure_ascii=False)
                                        + "` and `save_as_dataset=true` to perform the requested SQL join/aggregation, "
                                        "then generate any requested chart/docx/xlsx/pptx deliverables.\n"
                                        "Collected dataset schemas (row-free metadata):\n"
                                        + json.dumps(collected_catalog, ensure_ascii=False)
                                    )
                            elif intent.route == "staged_data":
                                used_staged_binding = True
                                stage_tracker.finish("done", summarize_intent_for_progress(intent))
                                staged_intent = intent
                                nav_ok, nav_meta, menu_desc = await _execute_guided_nav_stage(staged_intent.navigation)
                                if not nav_ok:
                                    return
                                stage_tracker.start("discovering", "读取目标页面结构与接口")
                                await collector.check_runtime_access()
                                nav_start_seq = int(nav_meta.get("nav_start_seq") or 0)
                                from jiuwenswarm.genesis_workbench.navigation.policy import is_framework_meta_api

                                async def _probe_target_page() -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
                                    prof: dict[str, Any] = {}
                                    apis_raw: list[dict[str, Any]] = []
                                    ok_a = False
                                    since_args = {"since_seq": nav_start_seq} if nav_start_seq > 0 else {}
                                    if collector.read_registered_browser is not None:
                                        async with collector.browser_read_lock:
                                            ok_p, p_txt = await asyncio.wait_for(
                                                collector.read_registered_browser("workbench_page_profile", since_args),
                                                timeout=12.0,
                                            )
                                            if ok_p:
                                                prof = _parse_browser_json_payload(p_txt)
                                            ok_a, a_txt = await asyncio.wait_for(
                                                collector.read_registered_browser(
                                                    "workbench_list_apis",
                                                    since_args,
                                                ),
                                                timeout=12.0,
                                            )
                                            if ok_a:
                                                a_obj = _parse_browser_json_payload(a_txt)
                                                if isinstance(a_obj.get("apis"), list):
                                                    apis_raw = a_obj["apis"]
                                    tbls = prof.get("tables") if isinstance(prof.get("tables"), list) else []
                                    prof_apis = prof.get("apis") if isinstance(prof.get("apis"), list) else []
                                    # Strictly honor post-navigation since_seq: never fall back to stale
                                    # pre-navigation profile APIs when workbench_list_apis succeeded with [].
                                    effective_apis = apis_raw if (nav_start_seq > 0 and ok_a) else (apis_raw or prof_apis)
                                    merged = _merge_profile_api_alignments(effective_apis, prof_apis)
                                    choices = api_catalog(context_tab_id, merged, referenced_tabs, trial=trial_requested)
                                    return prof, apis_raw, tbls, choices

                                fresh_profile, fresh_apis_raw, tables_summary, api_choices = await _probe_target_page()
                                has_business_api = any(
                                    not is_framework_meta_api(str(a.get("urlPath") or a.get("url_path") or ""))
                                    for a in api_choices
                                )
                                settle_retries = 0
                                # After navigation, either a SPA cold boot (/getRouters before view mounts)
                                # or an SPA async route transition (old home view's table temporarily still in DOM
                                # while the target route chunk & list API load) needs a brief settle window.
                                is_spa_post_nav = nav_start_seq > 0 and not bool(nav_meta.get("doc_replaced"))
                                need_settle = (
                                    collector.read_registered_browser is not None
                                    and not has_business_api
                                    and (not tables_summary or is_spa_post_nav)
                                )
                                if need_settle:
                                    stage_tracker.update("等待目标页面数据接口与表格加载")
                                    for _ in range(_DISCOVER_SETTLE_MAX_RETRIES):
                                        if _DISCOVER_SETTLE_INTERVAL_S > 0:
                                            await asyncio.sleep(_DISCOVER_SETTLE_INTERVAL_S)
                                        await collector.check_runtime_access()
                                        settle_retries += 1
                                        fresh_profile, fresh_apis_raw, tables_summary, api_choices = await _probe_target_page()
                                        has_business_api = any(
                                            not is_framework_meta_api(str(a.get("urlPath") or a.get("url_path") or ""))
                                            for a in api_choices
                                        )
                                        if has_business_api or (not is_spa_post_nav and tables_summary):
                                            break
                                fresh_url = str(nav_meta.get("url") or fresh_profile.get("url") or page_snapshot.get("url") or "")
                                if isinstance(fresh_profile.get("enum_dictionaries"), list):
                                    collector.enum_dictionaries = [
                                        d for d in fresh_profile["enum_dictionaries"][:12]
                                        if isinstance(d, dict) and isinstance(d.get("map"), dict)
                                    ]
                                fresh_excerpt = str(fresh_profile.get("text_excerpt") or fresh_profile.get("textExcerpt") or "").strip()
                                if not fresh_excerpt:
                                    summary_parts = [str(fresh_profile.get("title") or "").strip()]
                                    for tbl in tables_summary[:4]:
                                        if isinstance(tbl, dict) and isinstance(tbl.get("headers"), list):
                                            summary_parts.append("表格列: " + ", ".join(str(h) for h in tbl["headers"][:12]))
                                    fresh_excerpt = "\n".join(part for part in summary_parts if part)
                                if fresh_url:
                                    page_snapshot = {
                                        **page_snapshot,
                                        "url": fresh_url,
                                        "title": fresh_profile.get("title") or page_snapshot.get("title") or "",
                                        "textExcerpt": fresh_excerpt[:2500],
                                    }
                                    binding = _compute_binding(fresh_url)
                                if not tables_summary and not has_business_api:
                                    _log_workbench_diag(
                                        level=logging.INFO,
                                        session_id=wb_session_id,
                                        turn_id=turn_id,
                                        req_id=safe_req_id,
                                        stage="discovering",
                                        reason=(
                                            f"apis={len(api_choices)} meta_only={int(bool(api_choices))} "
                                            f"tables=0 settle_retries={settle_retries} source_not_found=1"
                                        ),
                                        duration_ms=int((time.monotonic() - turn_t0) * 1000),
                                    )
                                    stop_plan(
                                        "sourceNotFound",
                                        menu_desc or None,
                                        stage="discovering",
                                        recovery={
                                            "action": "continue_on_current_page",
                                            "target_menu": list(active_menu_path) or (
                                                list(staged_intent.navigation.menu_path) if staged_intent.navigation else []
                                            ),
                                            "original_prompt": user_prompt,
                                            "blocked_url": fresh_url,
                                        },
                                    )
                                    return
                                discover_parts = []
                                if api_choices:
                                    discover_parts.append(f"发现 {len(api_choices)} 个数据接口")
                                if tables_summary:
                                    discover_parts.append(f"{len(tables_summary)} 个页面表格")
                                stage_tracker.finish("done", "、".join(discover_parts) if discover_parts else "目标页已就绪")
                                max_aligned_cols = max(
                                    (
                                        int((a.get("tableAlignment") or {}).get("matchedColumns") or 0)
                                        for a in api_choices
                                    ),
                                    default=0,
                                )
                                top_align_pairs: list[str] = []
                                top_unmatched: list[str] = []
                                if api_choices:
                                    best_api_align = max(
                                        (a.get("tableAlignment") for a in api_choices if isinstance(a.get("tableAlignment"), dict)),
                                        key=lambda al: int(al.get("matchedColumns") or 0),
                                        default=None,
                                    )
                                    if isinstance(best_api_align, dict):
                                        for col in (best_api_align.get("columns") or [])[:8]:
                                            if isinstance(col, dict) and col.get("header") and col.get("field"):
                                                fld = str(col["field"])
                                                if not sensitive_field(fld):
                                                    top_align_pairs.append(f"{str(col['header'])[:24]}->{fld[:48]}({col.get('match', '?')})")
                                        top_unmatched = [
                                            str(h)[:24] for h in (best_api_align.get("unmatchedHeaders") or [])[:6]
                                            if isinstance(h, str) and h.strip()
                                        ]
                                _log_workbench_diag(
                                    level=logging.INFO,
                                    session_id=wb_session_id,
                                    turn_id=turn_id,
                                    req_id=safe_req_id,
                                    stage="discovering",
                                    reason=(
                                        f"apis={len(api_choices)} tables={len(tables_summary)} "
                                        f"settle_retries={settle_retries} "
                                        f"top_keys={len(api_choices[0].get('sampleKeys') or []) if api_choices else 0} "
                                        f"observed_keys={api_choices[0].get('observedKeyCount', 0) if api_choices else 0} "
                                        f"truncated={int(bool(api_choices[0].get('schemaTruncated'))) if api_choices else 0} "
                                        f"aligned_cols={max_aligned_cols} "
                                        f"aligned=[{','.join(top_align_pairs) or '-'}] "
                                        f"unmatched=[{','.join(top_unmatched) or '-'}]"
                                    ),
                                    duration_ms=int((time.monotonic() - turn_t0) * 1000),
                                )
                                stage_tracker.start("binding", "绑定目标页数据源与统计维度", "正在将统计维度映射到目标页真实接口字段（双路核验）")
                                fresh_pagination = fresh_profile.get("pagination") if isinstance(fresh_profile.get("pagination"), dict) else None
                                fresh_context = {
                                    **context,
                                    "url": fresh_url,
                                    "page": str(page_snapshot.get("textExcerpt") or "")[:2500],
                                    "tables": tables_summary[:10],
                                    **({"pagination": fresh_pagination} if fresh_pagination else {}),
                                    "apis": api_choices,
                                }
                                bind_t0 = time.monotonic()
                                bind_params = inspect.signature(bind_data_intent).parameters
                                bind_kwargs: dict[str, Any] = {}
                                if "progress_callback" in bind_params:
                                    bind_kwargs["progress_callback"] = lambda _step, msg: stage_tracker.update(msg)
                                if "diag_context" in bind_params:
                                    bind_kwargs["diag_context"] = diag_ctx
                                bind_hints = [
                                    hint
                                    for dg in (staged_intent.deferred_goals or [])
                                    for hint in (dg.group_hint, dg.value_hint)
                                    if isinstance(hint, str) and hint.strip()
                                ]
                                for _bind_attempt in range(2):
                                    try:
                                        intent = await bind_data_intent(
                                            entry.planner_model,
                                            effective_query,
                                            staged_intent,
                                            fresh_context,
                                            **bind_kwargs,
                                        )
                                    except RequirementConflict as exc:
                                        stop_plan(
                                            str(exc),
                                            stage="binding",
                                            exc=exc,
                                            duration_ms=int((time.monotonic() - bind_t0) * 1000),
                                            recovery={
                                                "action": "continue_on_current_page",
                                                "original_prompt": user_prompt,
                                                "blocked_url": fresh_url,
                                            },
                                        )
                                        return
                                    except PlanningFailure as exc:
                                        if (
                                            not schema_expanded_once
                                            and exc.reason_code in {"sourceFieldUnresolved", "bindingFailed"}
                                            and await _try_expand_truncated_api_schema(
                                                collector,
                                                fresh_context,
                                                keyword_hints=bind_hints,
                                                diag_ctx=diag_ctx,
                                                expanded_req_ids=expanded_req_ids,
                                            )
                                        ):
                                            schema_expanded_once = True
                                            stage_tracker.update("检测到接口字段较多，正在展开完整字段目录重新匹配")
                                            continue
                                        bind_reason = (
                                            exc.reason_code
                                            if exc.reason_code in {
                                                "timeout",
                                                "sourceMultiple",
                                                "sourceFieldUnresolved",
                                                "sourceMissing",
                                                "sourcePermission",
                                            }
                                            else "bindingFailed"
                                        )
                                        stop_plan(
                                            bind_reason,
                                            stage="binding",
                                            exc=exc,
                                            duration_ms=int((time.monotonic() - bind_t0) * 1000),
                                            recovery={
                                                "action": "continue_on_current_page",
                                                "original_prompt": user_prompt,
                                                "blocked_url": fresh_url,
                                            },
                                        )
                                        return
                                    except Exception as exc:
                                        stop_plan(
                                            "bindingFailed",
                                            stage="binding",
                                            exc=exc,
                                            duration_ms=int((time.monotonic() - bind_t0) * 1000),
                                            recovery={
                                                "action": "continue_on_current_page",
                                                "original_prompt": user_prompt,
                                                "blocked_url": fresh_url,
                                            },
                                        )
                                        return
                                    if (
                                        intent.route == "clarify"
                                        and not schema_expanded_once
                                        and await _try_expand_truncated_api_schema(
                                            collector,
                                            fresh_context,
                                            keyword_hints=bind_hints,
                                            diag_ctx=diag_ctx,
                                            expanded_req_ids=expanded_req_ids,
                                        )
                                    ):
                                        schema_expanded_once = True
                                        stage_tracker.update("检测到接口字段较多，正在展开完整字段目录重新匹配")
                                        continue
                                    break
                                if isinstance(fresh_context.get("apis"), list):
                                    api_choices = fresh_context["apis"]
                                if intent.route == "clarify":
                                    stop_plan(
                                        "sourceFieldUnresolved",
                                        intent.question,
                                        stage="binding",
                                        recovery={
                                            "action": "continue_on_current_page",
                                            "original_prompt": user_prompt,
                                            "blocked_url": fresh_url,
                                        },
                                    )
                                    return
                                bound_group_cols = [
                                    m.group_column for m in intent.metrics
                                    if m.group_column and not sensitive_field(m.group_column)
                                ][:6]
                                bound_source_kinds = [getattr(s, "kind", "?") for s in intent.sources]
                                _log_workbench_diag(
                                    level=logging.INFO,
                                    session_id=wb_session_id,
                                    turn_id=turn_id,
                                    req_id=safe_req_id,
                                    stage="binding",
                                    reason=(
                                        f"route={intent.route} sources={','.join(bound_source_kinds) or 'none'} "
                                        f"metrics={len(intent.metrics)} groups={','.join(bound_group_cols) or 'none'}"
                                    ),
                                    duration_ms=int((time.monotonic() - bind_t0) * 1000),
                                )
                            elif intent.route in {"navigation", "action", "general"} and (
                                (intent.navigation is not None and intent.navigation.menu_path)
                                or authorized_nav_override
                            ):
                                non_data_nav_handled = True
                                stage_tracker.finish("done", summarize_intent_for_progress(intent))
                                if resume_on_current_page:
                                    if intent.route == "navigation":
                                        opened_label = (
                                            " → ".join(active_menu_path)
                                            if active_menu_path
                                            else (
                                                " → ".join(intent.navigation.menu_path)
                                                if intent.navigation and intent.navigation.menu_path
                                                else "目标页面"
                                            )
                                        )
                                        collector.step_counter += 1
                                        completed_direct_nav_reply = f"已确认并停留在「{opened_label}」页面。"
                                    else:
                                        _sync_turn_context_rail()
                                else:
                                    nav_target_tid = (
                                        (intent.navigation.tab_id if intent.navigation else None)
                                        or (chosen_nav_choice.target_tab_id if chosen_nav_choice is not None else None)
                                        or context_tab_id
                                    )
                                    nav_target_aid = collector.read_target_tabs.get(nav_target_tid or "", "") or app_id
                                    if (
                                        intent.navigation is not None
                                        and intent.navigation.app_hint
                                        and not intent.navigation.tab_id
                                        and (chosen_nav_choice is None or not chosen_nav_choice.target_tab_id)
                                    ):
                                        probe_plan = TabReadPlan(
                                            alias="nav_target",
                                            app_hint=intent.navigation.app_hint,
                                            menu_path=list(intent.navigation.menu_path),
                                            goal_hint=intent.navigation.target_hint or intent.navigation.menu_path[-1],
                                        )
                                        res_tid, res_aid, _ = await _ms_resolve_tab_for_plan(
                                            _build_multi_source_ctx(), probe_plan,
                                        )
                                        if not res_tid:
                                            return
                                        nav_target_tid, nav_target_aid = res_tid, res_aid or app_id
                                    is_sec_nav = bool(nav_target_tid and nav_target_tid != context_tab_id)
                                    nav_ok, nav_meta, menu_desc = await _execute_guided_nav_stage(
                                        intent.navigation,
                                        target_tab_id=nav_target_tid,
                                        target_app_id=nav_target_aid,
                                    )
                                    if not nav_ok:
                                        return
                                    if intent.route in {"navigation", "general"}:
                                        collector.step_counter += 1
                                    fresh_url = str(nav_meta.get("url") or ("" if is_sec_nav else page_snapshot.get("url") or ""))
                                    fresh_title = "" if is_sec_nav else str(page_snapshot.get("title") or "")
                                    fresh_excerpt = "" if is_sec_nav else str(page_snapshot.get("textExcerpt") or "")
                                    if is_sec_nav and nav_target_tid:
                                        sec_origins = collector.origins_for_tab(nav_target_aid, nav_target_tid)
                                        if collector.read_secondary_browser is not None and sec_origins:
                                            try:
                                                async with collector.browser_read_lock:
                                                    p_sec = await asyncio.wait_for(
                                                        collector.read_secondary_browser(nav_target_tid, "workbench_page_profile", {}),
                                                        timeout=10.0,
                                                    )
                                                if p_sec is not None and p_sec[0]:
                                                    p_obj = _parse_browser_json_payload(p_sec[1])
                                                    cand_url = str(p_obj.get("url") or "").strip()
                                                    if cand_url and _web_origin(cand_url) in sec_origins:
                                                        fresh_url = cand_url
                                                        fresh_title = str(p_obj.get("title") or fresh_title)
                                            except Exception:
                                                pass
                                    elif collector.read_registered_browser is not None and allowed_origins:
                                        try:
                                            async with collector.browser_read_lock:
                                                ok_p, p_txt = await asyncio.wait_for(
                                                    collector.read_registered_browser("workbench_page_profile", {}),
                                                    timeout=10.0,
                                                )
                                            if ok_p:
                                                p_obj = _parse_browser_json_payload(p_txt)
                                                cand_url = str(p_obj.get("url") or "").strip()
                                                if cand_url and _web_origin(cand_url) in allowed_origins:
                                                    fresh_url = cand_url
                                                    fresh_title = str(p_obj.get("title") or fresh_title)
                                                    cand_excerpt = str(p_obj.get("text_excerpt") or p_obj.get("textExcerpt") or "").strip()
                                                    if cand_excerpt:
                                                        fresh_excerpt = cand_excerpt[:2500]
                                        except Exception:
                                            pass
                                    if not is_sec_nav and fresh_url and (not allowed_origins or _web_origin(fresh_url) in allowed_origins):
                                        page_snapshot = {
                                            **page_snapshot,
                                            "url": fresh_url,
                                            "title": fresh_title,
                                            **({"textExcerpt": fresh_excerpt} if fresh_excerpt else {}),
                                        }
                                        binding = _compute_binding(fresh_url)
                                    path_desc = " → ".join(active_menu_path) if active_menu_path else menu_desc
                                    if intent.route == "navigation":
                                        disclosed = nav_meta.get("disclosed_match")
                                        if nav_meta.get("memory_hit") is True and isinstance(disclosed, dict) and disclosed.get("actual"):
                                            completed_direct_nav_reply = (
                                                f"已按已确认记忆为您打开「{path_desc or disclosed['actual']}」页面"
                                                f"（对应请求：{disclosed.get('requested') or menu_desc}）。"
                                            )
                                        elif isinstance(disclosed, dict) and disclosed.get("actual") and disclosed.get("requested"):
                                            completed_direct_nav_reply = (
                                                f"已为您打开「{path_desc or disclosed['actual']}」页面"
                                                f"（对应请求：{disclosed['requested']}）。"
                                            )
                                        else:
                                            completed_direct_nav_reply = f"已为您打开「{path_desc or '目标'}」页面。"
                                    else:
                                        _sync_turn_context_rail()
                                        query += (
                                            f"\n[已通过菜单导航引擎到达目标页「{path_desc}」"
                                            f"（{fresh_url}），请直接在当前页面完成后续操作，无需重复点击菜单]"
                                        )
                            if intent.route == "action" and intent.fill_target is not None:
                                non_data_nav_handled = True
                                stage_tracker.finish("done", summarize_intent_for_progress(intent))
                                fill_ok_act, inspected_act = await _ms_prepare_fill_target(
                                    _build_multi_source_ctx(), intent.fill_target,
                                )
                                if not fill_ok_act or inspected_act is None:
                                    return
                                query += (
                                    "\n[Target form inspected by host for cross-tab prefill]\n"
                                    "Use `workbench_propose_fill_plan` with `target_tab_id="
                                    + json.dumps(inspected_act.tab_id, ensure_ascii=False)
                                    + "` and exact `field_id` values from the schema below (never click submit):\n"
                                    + json.dumps(inspected_act.to_llm_payload(), ensure_ascii=False)
                                )
                            if intent.route != "data" and not non_data_nav_handled:
                                stage_tracker.finish("done", summarize_intent_for_progress(intent))
                        collector.evidence.intent = intent
                        collector.requested_full_scope = (
                            bool(contract)
                            or intent.full_scope
                            or any(p.full_scope for p in intent.tab_plans)
                        )
                        collector.requested_reconciliation = bool(intent.comparisons)
                        if intent.route == "data":
                            # Populate generic human-readable field labels from prior turn, recipe, host tableAlignment & staged hints.
                            resolved_labels: dict[str, str] = dict(collector.field_labels or {})
                            if isinstance(entry.last_data_summary, dict):
                                prior_labels = entry.last_data_summary.get("field_labels")
                                if isinstance(prior_labels, dict):
                                    for k, v in prior_labels.items():
                                        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                                            resolved_labels.setdefault(k.strip(), v.strip())
                                if (
                                    intent.sources
                                    and isinstance(intent.sources[0], ReuseRead)
                                    and not collector.enum_dictionaries
                                    and isinstance(entry.last_data_summary.get("enum_dictionaries"), list)
                                ):
                                    collector.enum_dictionaries = [
                                        d for d in entry.last_data_summary["enum_dictionaries"][:12]
                                        if isinstance(d, dict) and isinstance(d.get("map"), dict)
                                    ]
                            for api_entry in api_choices:
                                align = api_entry.get("tableAlignment") if isinstance(api_entry, dict) else None
                                for col in (align.get("columns") or []) if isinstance(align, dict) else []:
                                    if isinstance(col, dict) and col.get("field") and col.get("header"):
                                        resolved_labels.setdefault(str(col["field"]), str(col["header"]))
                            if staged_intent is not None:
                                staged_grouped = [
                                    g for g in staged_intent.deferred_goals
                                    if g.kind == "metric" and g.group_hint
                                ]
                                bound_grouped = [m for m in intent.metrics if m.group_column]
                                if len(staged_grouped) == len(bound_grouped):
                                    for dg, bm in zip(staged_grouped, bound_grouped):
                                        if bm.group_column and dg.group_hint:
                                            resolved_labels.setdefault(bm.group_column, dg.group_hint.strip())
                                staged_valued = [
                                    g for g in staged_intent.deferred_goals
                                    if g.kind == "metric" and g.value_hint
                                ]
                                bound_valued = [m for m in intent.metrics if m.value_column]
                                if len(staged_valued) == len(bound_valued):
                                    for dg, bm in zip(staged_valued, bound_valued):
                                        if bm.value_column and dg.value_hint:
                                            resolved_labels.setdefault(bm.value_column, dg.value_hint.strip())
                            collector.field_labels = resolved_labels
                            collector.evidence.field_labels = dict(resolved_labels)
                            try:
                                source = intent.sources[0] if intent.sources else None
                                adapter = readers.get((source.server, source.tool)) if isinstance(source, McpRead) else None
                                validate_sources(intent, collector, list(entry.mcp_servers), api_choices, adapter)
                                if any(getattr(source, "retry_dataset_id", None) and source.retry_dataset_id not in user_prompt
                                       for source in intent.sources):
                                    raise ValueError("Unrequested dataset")
                            except ValueError as exc:
                                source_reason = (
                                    map_source_error_to_plan_reason(exc.code)
                                    if isinstance(exc, SourceContractError)
                                    else "source"
                                )
                                rec_action = (
                                    "switch_guided_mode"
                                    if source_reason == "sourcePermission" and exec_mode != "guided_auto"
                                    else "continue_on_current_page"
                                )
                                stop_plan(
                                    source_reason,
                                    stage="binding" if used_staged_binding else "source",
                                    exc=exc,
                                    recovery={
                                        "action": rec_action,
                                        "original_prompt": user_prompt,
                                        "blocked_url": str(page_snapshot.get("url") or ""),
                                    },
                                )
                                return
                            stage_tracker.finish("done", summarize_intent_for_progress(intent))
                            if trial and not isinstance(source, McpRead):
                                next_plan = TaskPlan.issue(
                                    user_prompt, intent, binding, trial_contract, draft_id=trial.draft_id,
                                    trial_version=trial_version, sample=sample, activation_id=trial.activation_id, pin=pin,
                                )
                                stop_plan("reviewDraft")
                                return
                            if not isinstance(intent.sources[0], McpRead) or token:
                                provider = digest([prior_plan.provider_digest, prior_plan.tool_digest]) if (
                                    token and isinstance(source, McpRead)
                                ) else None
                                ticket = None
                                if token and prior_plan.draft_id:
                                    ticket = {"draft_id": prior_plan.draft_id, "sample": prior_plan.sample,
                                              "provider": provider or digest({
                                                  item.app_id: sorted(read_targets[item.app_id])
                                                  for item in definition.sources
                                              }), "verifier": VERIFIER, "pin": prior_plan.pin}
                                requirements = RunRequirements.data(user_prompt, intent, binding, contract, provider, ticket)
                                if ticket:
                                    try:
                                        data_run = await asyncio.to_thread(
                                            Lifecycle(store, self.execution).reserve, runtime_session,
                                            payload.get("turn_request_id"), turn_id, requirements, prior_plan.trial_version,
                                            payload["_request_path"], token,
                                        )
                                    except WorkbenchError as exc:
                                        stop_plan("revisionChanged" if exc.code == "WORKBENCH_ACTIVATION_CHANGED"
                                                  else "draftInvalid")
                                        return
                                else:
                                    data_run = await asyncio.to_thread(
                                        self.execution.admit_data, runtime_session, payload.get("turn_request_id"), turn_id,
                                        requirements,
                                    )
                                    request_path = payload["_request_path"]
                                    request_record = json.loads(request_path.read_text(encoding="utf-8"))
                                    request_record["run_id"] = data_run["run_id"]
                                    atomic_write(request_path, json.dumps(request_record).encode())
                                _emit("ui.run", {"run_id": data_run["run_id"], "kind": "data"})
                            if isinstance(intent.sources[0], McpRead):
                                try:
                                    selected = replace(agent, mcps=[intent.sources[0].server])
                                    configs = await self._build_expert_mcp_configs(
                                        selected, wb_session_id=wb_session_id, preflight=False,
                                    )
                                    config, = [cfg for cfg in configs if cfg.server_name == intent.sources[0].server]
                                    provider = digest(config.model_dump(mode="json", exclude={"server_id"}))
                                    if adapter and adapter.provider_digest != provider:
                                        stop_plan("expired")
                                        return
                                    if adapter:
                                        base_check = collector.check_runtime_access

                                        async def check_provider() -> None:
                                            await base_check()
                                            current = await self._build_expert_mcp_configs(
                                                selected, wb_session_id=wb_session_id, preflight=False,
                                            )
                                            if (len(current) != 1 or digest(current[0].model_dump(
                                                    mode="json", exclude={"server_id"})) != provider):
                                                raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "MCP provider changed")

                                        collector.check_runtime_access = check_provider
                                    if not token:
                                        signature = await inspect_mcp(source, collector, config, registered=bool(adapter))
                                        if adapter and signature != adapter.tool_digest:
                                            stop_plan("expired")
                                            return
                                        next_plan = TaskPlan.issue(
                                            user_prompt, intent, binding,
                                            adapter.contract(intent, context_tab_id) if adapter else None,
                                            provider_digest=provider, tool_digest=signature,
                                            draft_id=trial.draft_id if trial else None, trial_version=trial_version,
                                            sample=sample if trial else None,
                                            activation_id=trial.activation_id if trial else None, pin=pin,
                                        )
                                        stop_plan("reviewSnapshot" if adapter else "review")
                                        return
                                    if prior_plan.provider_digest != provider or not prior_plan.tool_digest:
                                        stop_plan("expired")
                                        return
                                    async with read_budget(read_timeout):
                                        await execute_mcp(intent, collector, config, prior_plan.tool_digest, adapter)
                                except TimeoutError as exc:
                                    stop_plan("readTimeout", stage="mcp", exc=exc)
                                    return
                                except WorkbenchError as exc:
                                    if exc.code == "PLAN_SOURCE_CHANGED":
                                        stop_plan("expired", stage="mcp", exc=exc)
                                    elif exc.status == 413 or exc.code == "MCP_SNAPSHOT_INVALID" and exc.message == "limit":
                                        stop_plan("mcpLimit", stage="mcp", exc=exc)
                                    elif adapter:
                                        stop_plan("mcpInconsistent", stage="mcp", exc=exc)
                                    else:
                                        stop_plan("mcpUnavailable", stage="mcp", exc=exc)
                                    return
                                except Exception as exc:
                                    stop_plan("mcpUnavailable", stage="mcp", exc=exc)
                                    return
                                if not adapter:
                                    stop_plan("mcpObserved")
                                    return
                        elif intent.route != "answer":
                            query += "\n[Reviewed task; keep all exclusions]\n" + intent.model_dump_json(exclude_none=True)
                    inputs = {"query": query, "conversation_id": f"workbench-{wb_session_id}"}
                    received_answer = False
                    hit_iteration_limit = False
                    has_answer = False
                    final_text = ""
                    async for chunk in planned_stream(inputs):
                        chunk_type = str(getattr(chunk, "type", "") or (chunk.get("type") if isinstance(chunk, dict) else ""))
                        chunk_type_lower = chunk_type.lower()
                        payload_obj = getattr(chunk, "payload", None) if not isinstance(chunk, dict) else chunk.get("payload", chunk)
                        if isinstance(payload_obj, dict):
                            delta = payload_obj.get("content") or payload_obj.get("delta") or payload_obj.get("output")
                            if chunk_type == "answer":
                                active_reasoning_span_id = None
                                hit_iteration_limit = (
                                    payload_obj.get("termination_reason") == "max_iterations"
                                    or payload_obj.get("truncated_by_max_iterations") is True
                                )
                                if not hit_iteration_limit and payload_obj.get("result_type") in {"error", "interrupt", "interrupted", "aborted"}:
                                    raise RuntimeError("工作台执行未正常结束")
                                received_answer = True
                                has_answer = isinstance(delta, str) and bool(delta.strip())
                                if hit_iteration_limit or (isinstance(delta, str) and delta):
                                    final_text = delta if isinstance(delta, str) else ""
                                    if hit_iteration_limit and payload_obj.get("finalization_succeeded") is not True:
                                        final_text = ""
                                    if ((collector.full_scope_unverified and not collector.can_deliver_observed_review)
                                            or collector.unverified_page_reads or unverified_tools
                                            or collector.evidence.pending_operations
                                            or collector.pending_effects or collector.report_failures
                                            or (collector.calculation_pending and not collector.can_deliver_observed_review)
                                            or collector.replay_failures):
                                        final_text = ""
                                    _emit("text.final", {"text": final_text})
                            elif chunk_type_lower in {"llm_reasoning", "reasoning"}:
                                if runtime_session is not None:
                                    continue
                                if isinstance(delta, str) and delta:
                                    if active_reasoning_span_id is None:
                                        reasoning_span_seq += 1
                                        active_reasoning_span_id = f"reason_{reasoning_span_seq}"
                                    _emit(
                                        "reasoning.delta",
                                        {"span_id": active_reasoning_span_id, "delta": delta},
                                    )
                            elif (
                                chunk_type_lower not in {"llm_usage", "context.usage"}
                                and "tool" not in chunk_type_lower
                                and isinstance(delta, str)
                                and delta
                            ):
                                active_reasoning_span_id = None
                                if runtime_session is None and not collector.full_scope_unverified and not collector.calculation_pending:
                                    _emit("text.delta", {"delta": delta})
                        elif isinstance(payload_obj, str) and payload_obj:
                            active_reasoning_span_id = None
                            if runtime_session is None and not collector.full_scope_unverified and not collector.calculation_pending:
                                _emit("text.delta", {"delta": payload_obj})
                    if not received_answer:
                        raise RuntimeError("工作台执行流缺少最终结果")
                    verified_final_origins = None
                    if collector.check_runtime_access is not None:
                        verified_final_origins = await collector.check_runtime_access()
                    if collector.dataset_access_denied:
                        raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "数据集来源的应用权限已变化")
                    if runtime_session is not None and consumed_dataset_ids:
                        await asyncio.to_thread(
                            _authorize_dataset_sources,
                            entry.session_dir,
                            app_id,
                            agent,
                            sorted(consumed_dataset_ids),
                            known_app_origins=verified_final_origins if isinstance(verified_final_origins, list) else None,
                        )

                    if collector.pending_effects:
                        _emit("turn.error", {
                            "code": "WORKBENCH_OUTCOME_UNVERIFIED",
                            "discard_summary": True,
                            "message": "业务操作已发起，需先核对实际结果，再决定是否继续。",
                            "operations": collector.pending_effects,
                            "recoverable": True,
                        })
                        return
                    if collector.full_scope_unverified and not collector.can_deliver_any_observed_review:
                        raw_reason = str(getattr(collector, "collection_failure_reason", "") or "").strip()
                        detail_reason = (
                            raw_reason if raw_reason in _SURFACED_COLLECTION_REASON_KEYS else "FULL_SCOPE_UNVERIFIED"
                        )
                        _emit("turn.incomplete", {
                            "code": "WORKBENCH_FULL_SCOPE_UNVERIFIED",
                            "discard_summary": True,
                            "detail_key": f"workbenchCollection.reason.{detail_reason}",
                            **({"reason_code": detail_reason} if detail_reason != "FULL_SCOPE_UNVERIFIED" else {}),
                            "recoverable": True,
                        })
                        return
                    if (collector.unverified_page_reads or unverified_tools or collector.evidence.pending_operations
                            or active_tool_spans or tool_span_stack):
                        _emit("turn.incomplete", {
                            "code": "WORKBENCH_PAGE_READ_UNVERIFIED",
                            "pending_operations": [
                                {"operation_id": key, "tool": tool, "tab_id": tab}
                                for key, (tool, tab) in collector.evidence.pending_operations.items()
                            ],
                            "discard_summary": True,
                            "detail_key": "workbenchRuntime.outcomeUnverified",
                            "recoverable": True,
                        })
                        return
                    if collector.report_failures:
                        pending = sorted({file_format for _, file_format in collector.report_failures})
                        _emit("turn.error", {
                            "code": "REPORT_OUTPUTS_PENDING",
                            "discard_summary": True,
                            "message": f"待生成文件格式：{', '.join(pending)}。可以用同一核对结果重试。",
                            "recoverable": True,
                        })
                        return
                    checked = [item for item in collector.delivered_artifacts if item.get("delivery_sha256")]
                    if len(snapshot_artifact_evidence(entry.session_dir, checked)) != len(checked):
                        _emit("turn.error", {
                            "code": "WORKBENCH_ARTIFACT_CHANGED", "discard_summary": True,
                            "detail_key": "workbenchCollection.reason.CALCULATION_UNVERIFIED", "recoverable": True,
                        })
                        return
                    if collector.calculation_pending and not collector.can_deliver_any_observed_review:
                        codes = set(collector.calculation_issues.values())
                        reason = "CALCULATION_CONFLICT" if "CALCULATION_CONFLICT" in codes else "CALCULATION_UNVERIFIED"
                        _emit("turn.incomplete", {
                            "code": reason, "discard_summary": True,
                            "detail_key": f"workbenchCollection.reason.{reason}", "recoverable": True,
                        })
                        return
                    if collector.replay_failures:
                        _emit("turn.error", {
                            "code": "WORKBENCH_SKILL_REPLAY_FAILED",
                            "discard_summary": True,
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
                    verification = None
                    if runtime_session is not None:
                        verification = await asyncio.to_thread(
                            collector.evidence.evaluate, entry.session_dir, user_prompt, has_answer,
                        )
                        intent = collector.evidence.intent
                        if intent and intent.route not in {"answer", "data"}:
                            verification["candidate"] = None
                            if not (tool_span_seq or collector.step_counter or collector.delivered_artifacts):
                                verification.update(status="incomplete", missing=["execution"])
                        if verification["status"] == "reply" and completed_direct_nav_reply is None and (
                            claims_execution(final_text) or hints and not hints.advice
                            and not (collector.step_counter or tool_span_seq or collector.delivered_artifacts)
                            and (any(c.isdigit() for c in final_text) or re.search("一致|成功", final_text))
                        ):
                            verification.update(status="incomplete", missing=["execution"])
                        if verification["status"] == "reply" and (tool_span_seq or collector.step_counter or collector.delivered_artifacts):
                            explanation = (
                                (intent.route == "general" if intent else hints and hints.advice) and not collector.delivered_artifacts
                                and used_tools.issubset({"browser_snapshot", "workbench_inspect_page",
                                                        "workbench_list_page_links",
                                                        "search_workbench_knowledge", "workbench_ocr_image_attachment"})
                                and not collector.fill_plan and not collector.requires_human_submit
                            )
                            if explanation:
                                verification["advice_only"] = True
                            else:
                                verification["status"] = "observed"
                        if contract and len(checked) != len(collector.delivered_artifacts):
                            verification.update(status="incomplete", missing=["execution"])
                        if intent:
                            verification["intent_digest"] = digest([user_prompt, intent.model_dump(exclude_none=True)])
                            if verification.get("candidate") and intent.route == "data":
                                next_plan = TaskPlan.issue(
                                    user_prompt, intent, binding, TaskContract.parse(verification["candidate"]),
                                )
                        if completed_direct_nav_reply is not None and verification["status"] == "observed":
                            verification["host_summary"] = completed_direct_nav_reply
                        elif (
                            intent is not None
                            and intent.route == "multi_source"
                            and intent.fill_target is not None
                            and verification["status"] == "observed"
                            and not verification.get("sql_summaries")
                            and collector.fill_plan
                        ):
                            target_label = collector.fill_plan_target_app_name or intent.fill_target.app_hint
                            verification["host_summary"] = (
                                f"已基于采集数据生成「{target_label}」表单预填建议（共 {len(collector.fill_plan)} 项），"
                                "请复核后点击切页高亮预填。"
                            )
                        verification["request_id"] = payload.get("turn_request_id")
                        await collector.check_runtime_access()
                        if verification["status"] == "incomplete":
                            missing_tags = ",".join(str(m) for m in (verification.get("missing") or [])[:6]) or "unknown"
                            _log_workbench_diag(
                                level=logging.WARNING,
                                session_id=wb_session_id,
                                turn_id=turn_id,
                                req_id=safe_req_id,
                                stage="verify",
                                reason=f"WORKBENCH_REQUIREMENTS_UNMET missing={missing_tags}",
                                duration_ms=int((time.monotonic() - turn_t0) * 1000),
                            )
                            _emit("turn.incomplete", {
                                "code": "WORKBENCH_REQUIREMENTS_UNMET", "discard_summary": True,
                                "verification": verification, "detail_key": "workbenchVerification.unmet",
                                "recoverable": True,
                            })
                            return
                    if requirements is not None:
                        if requirements.trial:
                            verification["flow_pin_digest"] = digest(requirements.trial["pin"])
                        requirements.validate_receipt(verification, turn_id, collector.evidence.intent)
                    stage_tracker.finish("done")
                    done_intent = collector.evidence.intent
                    recipe_candidate: dict[str, Any] | None = None
                    if done_intent and done_intent.route == "data" and collector.evidence.sources:
                        first_ds_id, first_src = next(iter(collector.evidence.sources.items()))
                        same_prev_ds = (
                            isinstance(entry.last_data_summary, dict)
                            and entry.last_data_summary.get("source_dataset_id") == first_ds_id
                            and "empty_columns" in entry.last_data_summary
                        )
                        prev_cols = list(entry.last_data_summary.get("available_columns") or []) if same_prev_ds else []
                        prev_empty_cols = list(entry.last_data_summary.get("empty_columns") or []) if same_prev_ds else []
                        if not prev_cols:
                            try:
                                _, sample_rows = await asyncio.to_thread(load_dataset, entry.session_dir, first_ds_id)
                                prev_cols, prev_empty_cols = _extract_reusable_column_profile(sample_rows, limit=120)
                            except WorkbenchError:
                                prev_cols, prev_empty_cols = [], []
                        persisted_summary = {
                            "app_id": app_id,
                            "turn_id": turn_id,
                            "completed_at": utc_now_iso(),
                            "page_url": str(page_snapshot.get("url") or ""),
                            "source_kind": str(first_src.get("source_kind") or ""),
                            "source_url": str(first_src.get("source_url") or ""),
                            "source_dataset_id": first_ds_id,
                            "result_dataset_ids": list(collector.evidence.results.keys())[:12],
                            "rows": int(first_src.get("total_records") or 0),
                            "pages": int(first_src.get("pages_fetched") or 1),
                            "metrics": [m.model_dump(exclude_none=True) for m in done_intent.metrics[:10]],
                            **({"metric_profiles": list(collector.metric_profiles[:10])} if collector.metric_profiles else {}),
                            "deliverables": sorted(done_intent.kinds & {"chart", "docx", "xlsx", "pptx"}),
                            "full_scope": bool(done_intent.full_scope),
                            "field_labels": dict(collector.field_labels),
                            "enum_dictionaries": list(collector.enum_dictionaries[:12]),
                            "available_columns": prev_cols,
                            "empty_columns": prev_empty_cols,
                        }
                        entry.last_data_summary = persisted_summary
                        await asyncio.to_thread(_save_last_data_context, entry.session_dir, persisted_summary)
                        if active_recipe is not None:
                            try:
                                await asyncio.to_thread(
                                    ObservedRecipeStore(
                                        get_workspace_root_dir(), owner_key=owner_key, app_id=app_id,
                                    ).mark_run,
                                    active_recipe.recipe_id,
                                )
                            except Exception:
                                pass
                        if (
                            (verification or {}).get("status") == "observed"
                            and collector.can_deliver_observed_review
                            and (active_recipe is None or recipe_drifted)
                        ):
                            recipe_candidate = build_observed_recipe_candidate(
                                app_id=app_id,
                                app_name=app_name,
                                original_prompt=active_recipe.original_prompt if active_recipe else user_prompt,
                                intent=done_intent,
                                source_meta=first_src,
                                page_url=str(page_snapshot.get("url") or ""),
                                menu_path=active_menu_path,
                                nav_fingerprint=active_nav_fingerprint,
                                field_labels=collector.field_labels,
                                replaces_recipe_id=active_recipe.recipe_id if (active_recipe and recipe_drifted) else None,
                                replaces_recipe_name=active_recipe.name if (active_recipe and recipe_drifted) else None,
                            )
                    if (verification or {}).get("status") in {"verified", "observed"} or (
                        non_data_nav_handled and (verification or {}).get("status") == "reply"
                    ):
                        for mem_app_id, mem_pending in pending_nav_memories:
                            target_mem = _open_nav_memory_for_app(mem_app_id)
                            if target_mem is not None:
                                try:
                                    await asyncio.to_thread(
                                        target_mem.record_user_confirmed,
                                        origin=mem_pending.origin,
                                        requested_path=mem_pending.requested_path,
                                        resolved_path=mem_pending.resolved_path,
                                        fingerprint=mem_pending.fingerprint,
                                        confirmed_by="user",
                                    )
                                except Exception:
                                    pass
                        confirmed_keys = {
                            (mem_app_id, mem_pending.origin, tuple(mem_pending.requested_path))
                            for mem_app_id, mem_pending in pending_nav_memories
                        }
                        for hit_app_id, hit_origin, hit_path in memory_hit_turns:
                            if (hit_app_id, hit_origin, tuple(hit_path)) in confirmed_keys:
                                continue
                            target_mem = _open_nav_memory_for_app(hit_app_id)
                            if target_mem is not None:
                                try:
                                    await asyncio.to_thread(
                                        target_mem.record_hit_success,
                                        hit_origin,
                                        hit_path,
                                    )
                                except Exception:
                                    pass
                    _log_workbench_diag(
                        level=logging.INFO,
                        session_id=wb_session_id,
                        turn_id=turn_id,
                        req_id=safe_req_id,
                        stage="complete",
                        reason=(
                            f"status={(verification or {}).get('status', 'done')} "
                            f"artifacts={len(collector.delivered_artifacts)} "
                            f"results={len(collector.evidence.results)}"
                        ),
                        duration_ms=int((time.monotonic() - turn_t0) * 1000),
                    )
                    _emit(
                        "turn.done",
                        {
                            "turn_id": turn_id,
                            "wb_session_id": wb_session_id,
                            "agent_name": agent.name,
                            "mode": exec_mode,
                            "can_compile_skill": data_run is None and exec_mode == "guided_auto"
                            and not collector.evidence.navigation_via_spa_click
                            and replayable_steps > 0 and not replay_incomplete,
                            "receipt_digest": sha256(json.dumps(
                                verification, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                            ).encode()).hexdigest() if verification else None,
                            "artifact_count": len(collector.delivered_artifacts),
                            "verification": verification,
                            **({"recipe_candidate": recipe_candidate} if recipe_candidate else {}),
                        },
                    )
                except WorkbenchError as exc:
                    stage_tracker.finish("error")
                    if exc.code.startswith("PLAN_"):
                        stop_plan({
                            "PLAN_SOURCE_CHANGED": "expired",
                            "PLAN_READ_TIMEOUT": "readTimeout",
                            "PLAN_SCOPE_CONFLICT": "scopeConflict",
                            "PLAN_IDENTITY_CHANGED": "identityChanged",
                        }.get(exc.code, "stepFailed"), stage="execute", exc=exc, phase="execution")
                        return
                    _log_workbench_diag(
                        session_id=wb_session_id,
                        turn_id=turn_id,
                        req_id=safe_req_id,
                        stage="execute",
                        reason=exc.code,
                        exc=exc,
                        duration_ms=int((time.monotonic() - turn_t0) * 1000),
                    )
                    _emit("turn.error", {
                        "code": exc.code, "discard_summary": True, "recoverable": True,
                        "detail_key": "workbenchVerification.unmet" if exc.code in {
                            "WORKBENCH_EVIDENCE_CHANGED", "WORKBENCH_ARTIFACT_CHANGED", "CALCULATION_CHECK_FAILED",
                        } else "workbenchRuntime.bindingUnavailable",
                    })
                except asyncio.CancelledError:
                    stage_tracker.finish("error")
                    _log_workbench_diag(
                        level=logging.INFO,
                        session_id=wb_session_id,
                        turn_id=turn_id,
                        req_id=safe_req_id,
                        stage="execute",
                        reason="TURN_CANCELLED",
                        duration_ms=int((time.monotonic() - turn_t0) * 1000),
                    )
                    _emit("turn.error", {
                        "code": "TURN_CANCELLED",
                        "message": "已停止派发后续步骤。已有业务操作结果待核实，请检查后再继续。"
                        if collector.pending_effects else "已取消本次协同执行",
                        "operations": collector.pending_effects,
                        "recoverable": True,
                    })
                    raise
                except Exception as exc:
                    stage_tracker.finish("error")
                    _log_workbench_diag(
                        session_id=wb_session_id,
                        turn_id=turn_id,
                        req_id=safe_req_id,
                        stage="execute",
                        reason="WORKBENCH_EXECUTION_ERROR",
                        exc=exc,
                        duration_ms=int((time.monotonic() - turn_t0) * 1000),
                    )
                    _emit(
                        "turn.error",
                        {
                            "code": "WORKBENCH_EXECUTION_ERROR",
                            "message": "工作台协同执行失败，请检查当前页面和浏览器连接后重试。",
                            "recoverable": True,
                        },
                    )
            terminal_event = "turn.disconnected"
            checked_answer: dict[str, Any] | None = None
            try:
                await asyncio.to_thread(_append_turn_event, entry.session_dir, turn_id, "turn.started", exec_mode)
                entry.active_turn_id = turn_id
                entry.active_cancel_event = Event()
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
                            await self._release_browser_turn(entry)
                            terminal_event = "turn.cancelled"
                            await asyncio.to_thread(_append_turn_event, entry.session_dir, turn_id, terminal_event, exec_mode)
                            yield _sse_frame("turn.error", {
                                "code": "TURN_CANCELLED", "message": "已取消本次协同执行", **_frame_diag_meta(),
                            })
                        break
                    ev_type, ev_data = item
                    if ev_type == "text.final":
                        checked_answer = ev_data
                        continue
                    if ev_type in {"turn.done", "turn.incomplete", "turn.error"}:
                        await asyncio.gather(task, return_exceptions=True)
                        await self._release_browser_turn(entry)
                        recorded_event = (
                            "turn.cancelled" if ev_data.get("code") == "TURN_CANCELLED"
                            else "turn.blocked" if ev_type == "turn.incomplete" and ev_data.get("phase") == "preflight"
                            else ev_type
                        )
                        journal_offset = await asyncio.to_thread(
                            _append_turn_event, entry.session_dir, turn_id, recorded_event, exec_mode,
                            list(collector.delivered_artifacts) if ev_type == "turn.done" else [
                                item for item in collector.delivered_artifacts if item.get("checked_output")
                            ] if ev_data.get("code") in {"CALCULATION_UNVERIFIED", "CALCULATION_CONFLICT", "REPORT_OUTPUTS_PENDING"}
                            else None, ev_data.get("receipt_digest"),
                        )
                        if data_run is not None:
                            if recorded_event == "turn.done":
                                await collector.check_runtime_access()
                            evidence = collector.evidence
                            await asyncio.to_thread(
                                self.execution.finish_data, runtime_session, data_run, recorded_event,
                                ev_data.get("verification"),
                                evidence.checked_datasets, journal_offset,
                            )
                        terminal_event = recorded_event
                        if next_plan and (ev_type == "turn.done" or ev_data.get("detail_key") in (
                            "workbenchPlan.review", "workbenchPlan.reviewSnapshot", "workbenchPlan.reviewDraft",
                        )):
                            entry.pending_plan = next_plan
                            yield _sse_frame("ui.task_plan", next_plan.preview())
                        allow_text = (
                            runtime_session is None
                            or (ev_data.get("verification") or {}).get("status") == "reply"
                            or completed_direct_nav_reply is not None
                        )
                        if allow_text and checked_answer is not None and (
                            ev_type == "turn.done" or ev_data.get("code") == "WORKBENCH_ITERATION_LIMIT"
                        ):
                            yield _sse_frame("text.final", checked_answer)
                        if ev_type in {"turn.incomplete", "turn.error"}:
                            ev_data = {**_frame_diag_meta(), **ev_data}
                            if ev_type == "turn.incomplete" and ev_data.get("code") != "WORKBENCH_PLAN_UNRESOLVED":
                                _log_workbench_diag(
                                    level=logging.INFO,
                                    session_id=wb_session_id,
                                    turn_id=turn_id,
                                    req_id=safe_req_id,
                                    stage="verify",
                                    reason=str(ev_data.get("detail_key") or ev_data.get("code") or "turn.incomplete"),
                                    duration_ms=int((time.monotonic() - turn_t0) * 1000),
                                )
                    yield _sse_frame(ev_type, ev_data)
            finally:
                task = entry.active_task
                entry.active_task = None
                entry.active_turn_id = None
                if entry.active_cancel_event is not None:
                    entry.active_cancel_event.set()
                    entry.active_cancel_event = None
                entry.last_used = time.monotonic()
                with CancelScope(shield=True):
                    if task is not None:
                        if not task.done():
                            task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    if terminal_event == "turn.disconnected":
                        await self._release_browser_turn(entry)
                    if data_run is not None and terminal_event in {"turn.disconnected", "turn.cancelled"}:
                        try:
                            await asyncio.to_thread(
                                self.execution.finish_data, runtime_session, data_run, terminal_event, None, {},
                            )
                        except (OSError, WorkbenchError) as exc:
                            # A concurrent terminal commit must not prevent clearing the turn's authority.
                            logger.warning("[workbench] Could not close interrupted run (%s)", type(exc).__name__)
                    collector.emit = None
                    collector.request_approval = None
                    collector.open_tab = None
                    collector.check_runtime_access = None
                    collector.authorize_dataset_sources = None
                    collector.execute_runtime_skill = None
                    collector.temporary_tab_origins.clear()
                    collector.captured_pages.clear()
                    collector.image_attachments.clear()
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
            raw_body = json.loads((await request.body()).decode("utf-8"), object_pairs_hook=_unique)
        except Exception:
            raw_body = {}
        payload = dict(raw_body) if isinstance(raw_body, dict) else {}
        payload["channel_id"] = WORKBENCH_CHANNEL_ID
        payload["_require_runtime_instance"] = True
        return StreamingResponse(
            bridge.stream_turn(payload),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def _request_object(request: Request) -> dict[str, Any]:
        try:
            body = await request.body()
            if len(body) > 64 * 1024:
                raise WorkbenchError(413, "WORKBENCH_REQUEST_TOO_LARGE", "运行请求超出大小限制")
            data = parse_json(body) if "/task-drafts" in request.url.path else json.loads(body, object_pairs_hook=_unique)
        except (ValueError, RecursionError) as exc:
            raise WorkbenchError(400, "INVALID_JSON", "请求数据格式无效") from exc
        if not isinstance(data, dict):
            raise WorkbenchError(400, "INVALID_JSON", "请求数据格式无效")
        return data

    def _runtime_error(exc: WorkbenchError) -> JSONResponse:
        body = exc.to_dict()
        if exc.code in _RUNTIME_DETAIL_KEYS:
            body["error"]["detail_key"] = _RUNTIME_DETAIL_KEYS[exc.code]
        return JSONResponse(body, status_code=exc.status, headers={"Cache-Control": "no-store"})

    @router.post("/sessions", dependencies=[Depends(_require_same_origin)])
    async def workbench_create_session(request: Request) -> JSONResponse:
        try:
            payload = await _request_object(request)
            result = await asyncio.to_thread(bridge.execution.create_session, payload)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)

    @router.get("/run-definition")
    async def workbench_run_definition(wb_session_id: str, session_instance_id: str, task_id: str) -> JSONResponse:
        try:
            session = await asyncio.to_thread(bridge.execution.authorize, wb_session_id, session_instance_id)
            revision = await asyncio.to_thread(bridge.execution.definition_revision, session, task_id)
            return JSONResponse({"revision": revision}, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)

    _INLINE_PREVIEW_MIME_OVERRIDES = {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xlsm": "application/vnd.ms-excel.sheet.macroenabled.12",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".pptm": "application/vnd.ms-powerpoint.presentation.macroenabled.12",
        ".md": "text/markdown",
        ".markdown": "text/markdown",
        ".json": "application/json",
        ".jsonl": "application/x-ndjson",
        ".csv": "text/csv",
        ".html": "text/html",
        ".htm": "text/html",
        ".svg": "image/svg+xml",
        ".webp": "image/webp",
    }
    _SANDBOXED_INLINE_MIMES = frozenset({"text/html", "application/xhtml+xml", "image/svg+xml"})

    @router.get("/history-artifact")
    async def workbench_history_artifact(
        wb_session_id: str,
        turn_id: str,
        artifact_ref: str,
        inline: bool = False,
    ) -> Response:
        try:
            owner = await asyncio.to_thread(_active_owner_key)
            session = await asyncio.to_thread(bridge.execution.authorize_history, wb_session_id, owner)

            def validate_sources(sources: dict[str, list[str]]) -> None:
                agent = resolve_workbench_agent(session.binding["agent_id"])
                refs = [{"app_id": app_id} for app_id in sources]
                current = _resolve_read_targets(session.binding["app_id"], refs, agent, True)
                if any(not set(origins).issubset(current.get(app, [])) for app, origins in sources.items()):
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "关联应用权限已变化")

            content, filename = await asyncio.to_thread(
                read_verified_history_artifact, wb_session_id, owner, turn_id, artifact_ref,
                validate_sources=validate_sources,
            )
            if owner != await asyncio.to_thread(_active_owner_key):
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "当前登录身份已变化")
            if inline:
                suffix = Path(filename).suffix.lower()
                media_type = (
                    _INLINE_PREVIEW_MIME_OVERRIDES.get(suffix)
                    or mimetypes.guess_type(filename)[0]
                    or "application/octet-stream"
                )
                headers = {
                    "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}",
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                }
                if media_type in _SANDBOXED_INLINE_MIMES:
                    headers["Content-Security-Policy"] = (
                        "sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads"
                    )
                return Response(content, media_type=media_type, headers=headers)
            return Response(content, media_type="application/octet-stream", headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            })
        except WorkbenchError as exc:
            return _runtime_error(exc)

    @router.post("/task-drafts", dependencies=[Depends(_require_same_origin)])
    async def save_task_draft(request: Request) -> JSONResponse:
        try:
            payload = await _request_object(request)
            spec = SaveDraft.model_validate(payload)
            session = await asyncio.to_thread(bridge.execution.match_context, payload)
            store = DraftStore(get_workspace_root_dir(), session.binding)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            result = await asyncio.to_thread(store.save, bridge.execution, session, spec)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (TypeError, ValueError, OSError, RecursionError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid draft"))

    @router.post("/task-drafts/revisions", dependencies=[Depends(_require_same_origin)])
    async def revise_task(request: Request) -> JSONResponse:
        try:
            spec = RevisionRequest.model_validate(await _request_object(request))
            args = spec.app_id, spec.agent_id, spec.mode
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            store = DraftStore(get_workspace_root_dir(), scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            view = await asyncio.to_thread(store.revise, spec)
            if scope != await asyncio.to_thread(bridge.execution.draft_binding, *args):
                raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Scope changed")
            return JSONResponse(view, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except FlowError as exc:
            detail = {"stage": exc.stage, "reason": exc.reason, "location": exc.location, "recovery": "review"}
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Review the definition", detail))
        except (TypeError, KeyError, AttributeError, ValueError, OSError, RecursionError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid draft"))

    @router.post("/task-drafts/teaching", dependencies=[Depends(_require_same_origin)])
    async def save_teaching(request: Request) -> JSONResponse:
        try:
            spec = SaveTeaching.model_validate(await _request_object(request))
            args = (spec.app_id, spec.agent_id, spec.mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            store = DraftStore(get_workspace_root_dir(), scope)
            if spec.base_id:
                await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            view = await asyncio.to_thread(store.save_teaching, spec)
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse(view, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (TypeError, ValueError, OSError, RecursionError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid teaching"))

    @router.delete("/task-drafts/teaching/{draft_id}", dependencies=[Depends(_require_same_origin)])
    async def delete_teaching(
        draft_id: str, app_id: str, agent_id: str, mode: str,
    ) -> JSONResponse:
        try:
            args = (app_id, agent_id, mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            store = DraftStore(get_workspace_root_dir(), scope)
            result = await asyncio.to_thread(store.delete_teaching_note, draft_id)
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (TypeError, ValueError, OSError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid teaching delete"))

    @router.post("/task-drafts/teaching/{draft_id}/compile", dependencies=[Depends(_require_same_origin)])
    async def compile_teaching(draft_id: str, request: Request) -> JSONResponse:
        try:
            spec = CompileTeachingRequest.model_validate(await _request_object(request))
            args = (spec.app_id, spec.agent_id, spec.mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            store = DraftStore(get_workspace_root_dir(), scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            view = await asyncio.to_thread(
                store.compile_teaching_note,
                draft_id,
                app_id=spec.app_id,
                name=spec.name,
                compile_mode=spec.compile_mode,
            )
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse(view, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except FlowError as exc:
            detail = {"stage": exc.stage, "reason": exc.reason, "location": exc.location, "recovery": "review"}
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Review the definition", detail))
        except (TypeError, ValueError, OSError, RecursionError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid teaching compile"))

    @router.post("/task-drafts/automation/{draft_id}/revise", dependencies=[Depends(_require_same_origin)])
    async def revise_automation_draft(draft_id: str, request: Request) -> JSONResponse:
        try:
            spec = AutomationRevisionRequest.model_validate(await _request_object(request))
            args = (spec.app_id, spec.agent_id, spec.mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            store = DraftStore(get_workspace_root_dir(), scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            view = await asyncio.to_thread(store.revise_automation_draft, draft_id, spec)
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse(view, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except FlowError as exc:
            detail = {"stage": exc.stage, "reason": exc.reason, "location": exc.location, "recovery": "review"}
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Review the definition", detail))
        except (TypeError, ValueError, OSError, RecursionError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid automation revision"))

    @router.post("/task-drafts/automation/{draft_id}/preflight", dependencies=[Depends(_require_same_origin)])
    async def preflight_automation_draft(draft_id: str, request: Request) -> JSONResponse:
        try:
            spec = AutomationPreflightRequest.model_validate(await _request_object(request))
            args = (spec.app_id, spec.agent_id, spec.mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            workspace = get_workspace_root_dir()
            store = DraftStore(workspace, scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            doc, ref, _ = await asyncio.to_thread(store.load_automation_document, draft_id)
            body = doc["revision"]["definition"]
            policy = body.get("policy") or {}
            risk_tier = str(policy.get("risk_tier") or "readonly")
            evidence_store = TrialEvidenceStore(workspace, store.namespace)
            token_store = ConfirmationTokenStore(workspace, store.namespace)
            issued = await asyncio.to_thread(
                token_store.issue,
                definition_digest=ref["definition_digest"],
                inputs=spec.inputs,
                tab_id=spec.tab_id,
                expected_origin=spec.expected_origin,
                risk_tier=risk_tier,
                require_trial_evidence=True,
                evidence_store=evidence_store,
            )
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse(
                {
                    "draft_id": draft_id,
                    "name": doc.get("name"),
                    "revision": ref["revision"],
                    "definition_digest": ref["definition_digest"],
                    "risk_tier": risk_tier,
                    "max_pages": int(policy.get("max_pages") or 500),
                    "max_rows": int(policy.get("max_rows") or 5000),
                    "expected_origin": spec.expected_origin,
                    "confirmation_token": issued["confirmation_token"],
                    "expires_in_seconds": issued["expires_in_seconds"],
                    "trial_evidence": issued["evidence"],
                },
                headers={"Cache-Control": "no-store"},
            )
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except FlowError as exc:
            detail = {"stage": exc.stage, "reason": exc.reason, "location": exc.location, "recovery": "review"}
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Review the definition", detail))
        except (TypeError, ValueError, OSError, RecursionError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid automation preflight"))

    @router.post("/task-drafts/automation/{draft_id}/run", dependencies=[Depends(_require_same_origin)])
    async def run_automation_draft(draft_id: str, request: Request) -> JSONResponse:
        try:
            spec = AutomationRunRequest.model_validate(await _request_object(request))
            args = (spec.app_id, spec.agent_id, spec.mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            workspace = get_workspace_root_dir()
            store = DraftStore(workspace, scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            doc, ref, _ = await asyncio.to_thread(store.load_automation_document, draft_id)
            risk_tier = ((doc.get("revision") or {}).get("definition") or {}).get("policy", {}).get("risk_tier")
            evidence_store = TrialEvidenceStore(workspace, store.namespace)
            dataset_store = AutomationDatasetStore(workspace, store.namespace)
            runner = UnifiedAutomationRunner()
            if runner.evidence_store is None:
                runner.evidence_store = evidence_store
            if runner.dataset_store is None:
                runner.dataset_store = dataset_store

            if spec.single_step_id:
                result = await asyncio.to_thread(
                    runner.execute_single_step,
                    document=doc,
                    namespace=store.namespace,
                    tab_id=spec.tab_id,
                    step_id=spec.single_step_id,
                    inputs=spec.inputs,
                    expected_origin=spec.expected_origin,
                )
                if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
                return JSONResponse(result, headers={"Cache-Control": "no-store"})

            run_id_override: str | None = None
            if spec.resume_run_id:
                existing_state = await asyncio.to_thread(runner.run_store.get_state, spec.resume_run_id)
                if existing_state.get("namespace") != store.namespace:
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无法跨账号或应用续跑")
                if existing_state.get("definition_digest") and existing_state.get("definition_digest") != ref["definition_digest"]:
                    raise WorkbenchError(409, "WORKBENCH_RESUME_MISMATCH", "流程版本已变更，无法沿用旧运行续跑")
                if risk_tier == "write_batch" and spec.execution_mode == "execute" and existing_state.get("execution_mode") != "execute":
                    raise WorkbenchError(
                        403,
                        "WORKBENCH_WRITE_CONFIRMATION_REQUIRED",
                        "无法使用预演或试跑记录跳过放量确认，请先完成放量预检确认",
                    )
            elif risk_tier == "write_batch" and spec.execution_mode == "execute":
                if not spec.confirmation_token:
                    raise WorkbenchError(
                        403,
                        "WORKBENCH_WRITE_CONFIRMATION_REQUIRED",
                        "受控批量写操作正式放量前必须先完成预演/试跑并获取一次性确认令牌",
                    )
                req_id = spec.request_id or f"req_{uuid.uuid4().hex[:16]}"
                planned_run_id = f"run_{uuid.uuid4().hex[:12]}"
                token_store = ConfirmationTokenStore(workspace, store.namespace)
                replayed, effective_run_id = await asyncio.to_thread(
                    token_store.consume,
                    spec.confirmation_token,
                    definition_digest=ref["definition_digest"],
                    inputs=spec.inputs,
                    tab_id=spec.tab_id,
                    expected_origin=spec.expected_origin,
                    request_id=req_id,
                    run_id=planned_run_id,
                )
                if replayed:
                    result = await asyncio.to_thread(runner.snapshot_result, effective_run_id, store.namespace)
                    return JSONResponse({**result, "replayed": True}, headers={"Cache-Control": "no-store"})
                run_id_override = effective_run_id

            result = await asyncio.to_thread(
                runner.execute,
                document=doc,
                namespace=store.namespace,
                tab_id=spec.tab_id,
                execution_mode=spec.execution_mode,
                sample_limit=spec.sample_limit,
                inputs=spec.inputs,
                expected_origin=spec.expected_origin,
                resume_run_id=spec.resume_run_id,
                run_id_override=run_id_override,
                resume_from_human=spec.resume_from_human,
                dataset_id=spec.dataset_id,
            )
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except FlowError as exc:
            detail = {"stage": exc.stage, "reason": exc.reason, "location": exc.location, "recovery": "review"}
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Review the definition", detail))
        except (TypeError, ValueError, OSError, RecursionError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid automation run"))

    @router.post("/task-drafts/automation/runs/{run_id}/resolve-row", dependencies=[Depends(_require_same_origin)])
    async def resolve_automation_unknown_row(run_id: str, request: Request) -> JSONResponse:
        try:
            spec = ResolveUnknownRowRequest.model_validate(await _request_object(request))
            args = (spec.app_id, spec.agent_id, spec.mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            store = DraftStore(get_workspace_root_dir(), scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            runner = UnifiedAutomationRunner()
            out = await asyncio.to_thread(
                runner.resolve_unknown_row,
                run_id=run_id,
                namespace=store.namespace,
                row_key_hash=spec.row_key_hash,
                resolution=spec.resolution,
            )
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse(out, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (TypeError, ValueError, OSError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid row resolution"))

    @router.get("/task-drafts/automation/runs/{run_id}/ledger/export")
    async def export_automation_run_ledger(
        run_id: str, app_id: str, agent_id: str, mode: str,
    ) -> Response:
        try:
            args = (app_id, agent_id, mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            store = DraftStore(get_workspace_root_dir(), scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            runner = UnifiedAutomationRunner()

            def build_xlsx() -> bytes:
                state = runner.run_store.get_state(run_id)
                if state.get("namespace") != store.namespace:
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权导出其他账号或应用的账本")
                ledger = RowLedger(runner.run_store._resolve_run_dir(run_id) / "ledger.jsonl", recover_dangling=False)
                final_rows = [r for r in ledger.entries if r.get("phase") == "final"]
                return export_ledger_xlsx(run_id=run_id, state=state, ledger_rows=final_rows)

            content = await asyncio.to_thread(build_xlsx)
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return Response(
                content=content,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={
                    "Content-Disposition": f'attachment; filename="workpal-ledger-{run_id}.xlsx"',
                    "Cache-Control": "no-store",
                },
            )
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (TypeError, ValueError, OSError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid ledger export"))

    @router.post("/task-drafts/automation/datasets/upload", dependencies=[Depends(_require_same_origin)])
    async def upload_automation_dataset(request: Request) -> JSONResponse:
        try:
            raw_body = await request.body()
            if len(raw_body) > 16 * 1024 * 1024:
                raise WorkbenchError(413, "WORKBENCH_DATASET_TOO_LARGE", "上传数据体超过 16 MB 限制")
            try:
                parsed = json.loads(raw_body, object_pairs_hook=_unique)
            except (ValueError, RecursionError) as exc:
                raise WorkbenchError(400, "INVALID_JSON", "上传请求格式无效") from exc
            if not isinstance(parsed, dict):
                raise WorkbenchError(400, "INVALID_JSON", "上传请求必须是 JSON 对象")
            spec = UploadDatasetRequest.model_validate(parsed)
            args = (spec.app_id, spec.agent_id, spec.mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            workspace = get_workspace_root_dir()
            store = DraftStore(workspace, scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            ds_store = AutomationDatasetStore(workspace, store.namespace)
            meta = await asyncio.to_thread(
                ds_store.save_uploaded,
                filename=spec.filename,
                content_base64=spec.content_base64,
                max_rows=spec.max_rows,
            )
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse(meta, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (TypeError, ValueError, OSError):
            return _runtime_error(WorkbenchError(400, "WORKBENCH_DATASET_INVALID", "Invalid dataset upload"))

    @router.post("/task-drafts/automation/runs/{run_id}/heal", dependencies=[Depends(_require_same_origin)])
    async def confirm_automation_heal(run_id: str, request: Request) -> JSONResponse:
        try:
            spec = ConfirmHealRequest.model_validate(await _request_object(request))
            args = (spec.app_id, spec.agent_id, spec.mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            workspace = get_workspace_root_dir()
            store = DraftStore(workspace, scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            runner = UnifiedAutomationRunner()
            if (
                spec.action == "confirm_heal"
                and spec.save_patch_as_draft
                and spec.draft_id
            ):
                run_state_before = await asyncio.to_thread(runner.run_store.get_state, run_id)
                if run_state_before.get("namespace") != store.namespace:
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权操作其他账号或应用的自愈建议")
                _, target_ref_doc, _ = await asyncio.to_thread(store.load_automation_document, spec.draft_id)
                if (
                    run_state_before.get("definition_digest")
                    and target_ref_doc.get("definition_digest") != run_state_before.get("definition_digest")
                ):
                    raise WorkbenchError(
                        409,
                        "WORKBENCH_RESUME_MISMATCH",
                        "自愈目标草稿版本与当前运行不一致，已拒绝写回",
                    )
            out = await asyncio.to_thread(
                runner.resolve_heal,
                run_id=run_id,
                namespace=store.namespace,
                action=spec.action,
                candidate_index=spec.candidate_index,
            )
            saved_draft = None
            if (
                spec.action == "confirm_heal"
                and spec.save_patch_as_draft
                and spec.draft_id
                and spec.expected_edit_version
                and out.get("target_ref")
                and out.get("strategies")
            ):
                rev_req = AutomationRevisionRequest(
                    app_id=spec.app_id,
                    agent_id=spec.agent_id,
                    mode=spec.mode,
                    expected_edit_version=spec.expected_edit_version,
                    action="update_target",
                    payload={
                        "target_id": out["target_ref"],
                        "strategies": out["strategies"],
                    },
                )
                saved_draft = await asyncio.to_thread(store.revise_automation_draft, spec.draft_id, rev_req)
                # Keep definition_digest in run state aligned with the server-verified heal patch so resume works seamlessly
                new_digest = (saved_draft.get("flow_ref") or {}).get("definition_digest")
                if new_digest:
                    def sync_run_digest() -> None:
                        with runner.run_store.claim_workbench_execution(run_id):
                            st = runner.run_store.get_state(run_id)
                            if st.get("namespace") == store.namespace:
                                st["definition_digest"] = new_digest
                                runner.run_store.save_state(run_id, st)
                    await asyncio.to_thread(sync_run_digest)
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse({**out, "saved_draft": saved_draft}, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except FlowError as exc:
            detail = {"stage": exc.stage, "reason": exc.reason, "location": exc.location, "recovery": "review"}
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Review the definition", detail))
        except (TypeError, ValueError, OSError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid heal confirmation"))

    @router.get("/task-drafts/automation/runs/{run_id}/extracted/export")
    async def export_automation_run_extracted(
        run_id: str, app_id: str, agent_id: str, mode: str,
    ) -> Response:
        try:
            args = (app_id, agent_id, mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            store = DraftStore(get_workspace_root_dir(), scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            runner = UnifiedAutomationRunner()

            def build_extracted() -> bytes:
                state = runner.run_store.get_state(run_id)
                if state.get("namespace") != store.namespace:
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "无权导出其他账号或应用的抽取结果")
                ext_path = runner.run_store._resolve_run_dir(run_id) / "extracted.jsonl"
                records: list[dict[str, Any]] = []
                if ext_path.is_file():
                    for line in ext_path.read_text(encoding="utf-8").splitlines():
                        cleaned = line.strip()
                        if cleaned:
                            records.append(json.loads(cleaned))
                return export_extracted_xlsx(run_id=run_id, records=records)

            content = await asyncio.to_thread(build_extracted)
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return Response(
                content=content,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={
                    "Content-Disposition": f'attachment; filename="workpal-extracted-{run_id}.xlsx"',
                    "Cache-Control": "no-store",
                },
            )
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (TypeError, ValueError, OSError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid extracted export"))

    @router.delete("/task-drafts/automation/{draft_id}", dependencies=[Depends(_require_same_origin)])
    async def delete_automation_draft(
        draft_id: str, app_id: str, agent_id: str, mode: str,
    ) -> JSONResponse:
        try:
            args = (app_id, agent_id, mode)
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            store = DraftStore(get_workspace_root_dir(), scope)
            await asyncio.to_thread(Lifecycle(store, bridge.execution).require, "design")
            result = await asyncio.to_thread(store.delete_automation_draft, draft_id)
            if await asyncio.to_thread(bridge.execution.draft_binding, *args) != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (TypeError, ValueError, OSError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid automation draft delete"))

    @router.post("/task-drafts/activation", dependencies=[Depends(_require_same_origin)])
    async def switch_task_revision(request: Request) -> JSONResponse:
        try:
            spec = ActivationRequest.model_validate(await _request_object(request))
            scope = await asyncio.to_thread(bridge.execution.draft_binding, spec.app_id, spec.agent_id, spec.mode)
            lifecycle = Lifecycle(DraftStore(get_workspace_root_dir(), scope), bridge.execution)
            status = await asyncio.to_thread(lifecycle.switch, spec)
            return JSONResponse(status, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (ValueError, TypeError, OSError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Invalid activation"))

    @router.post("/task-drafts/favorites", dependencies=[Depends(_require_same_origin)])
    async def favorite_task(request: Request) -> JSONResponse:
        try:
            spec = FavoriteRequest.model_validate(await _request_object(request))
            args = spec.app_id, spec.agent_id, spec.mode
            scope = await asyncio.to_thread(bridge.execution.draft_binding, *args)
            lifecycle = Lifecycle(DraftStore(get_workspace_root_dir(), scope), bridge.execution)
            view = await asyncio.to_thread(set_favorite, lifecycle, spec)
            if scope != await asyncio.to_thread(bridge.execution.draft_binding, *args):
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            return JSONResponse(view, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (TypeError, ValueError, OSError):
            return _runtime_error(WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid shortcut"))

    def configured_repair() -> dict | None:
        # A broken optional integration must never block the task directory.
        try:
            return repair_advice.model_entry(get_config())
        except Exception:
            return None

    @router.post("/task-drafts/repair", dependencies=[Depends(_require_same_origin)])
    async def suggest_repair(request: Request) -> JSONResponse:
        try:
            spec = repair_advice.RepairRequest.model_validate(await _request_object(request))
            if not spec.approved:
                raise ValueError("No consent")

            def authorize() -> dict:
                scope = bridge.execution.draft_binding(spec.app_id, spec.agent_id, spec.mode)
                store = DraftStore(get_workspace_root_dir(), scope)
                Lifecycle(store, bridge.execution).require("design")
                agent = bridge.execution.agent_for(spec.agent_id)
                entry = configured_repair()
                if (store.namespace != spec.scope or "inspect_page" not in agent.tool_allowlist or not entry
                        or repair_advice.destination(entry)["revision"] != spec.provider_revision):
                    raise ValueError("Advice unavailable")
                return entry

            entry = await asyncio.to_thread(authorize)
            try:
                index = await repair_advice.recommend(entry, spec.candidates)
            except Exception:
                return _runtime_error(WorkbenchError(409, "WORKBENCH_REPAIR_UNAVAILABLE", "Suggestion unavailable"))
            if entry != await asyncio.to_thread(authorize):
                raise ValueError("Model policy changed")
            return JSONResponse({"index": index, "advisory": True}, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except Exception:
            # Never echo provider errors, model output or configuration to the UI.
            return _runtime_error(WorkbenchError(409, "WORKBENCH_REPAIR_UNAVAILABLE", "Suggestion unavailable"))

    @router.get("/task-drafts")
    async def list_task_drafts(
        app_id: str, agent_id: str, mode: str, refresh: bool = False,
    ) -> JSONResponse:
        try:
            allow_cached = not refresh
            scope = await asyncio.to_thread(
                lambda: bridge.execution.draft_binding(
                    app_id, agent_id, mode, allow_cached_catalog=allow_cached,
                ),
            )
            store = DraftStore(get_workspace_root_dir(), scope)
            directory = await asyncio.to_thread(Lifecycle(store, bridge.execution).directory)
            agent = await asyncio.to_thread(bridge.execution.agent_for, scope["agent_id"])
            revisions = await asyncio.to_thread(
                _resolve_methods, agent.skills, bridge._resolve_skills_dir(), bridge.execution.skills_dir,
            )
            methods = [{"slug": slug, "revision": revision, "action": "assistant", "runnable": False}
                       for slug, revision in revisions.items()]
            recheck_scope = await asyncio.to_thread(
                lambda: bridge.execution.draft_binding(
                    app_id, agent_id, mode, allow_cached_catalog=True,
                ),
            )
            if recheck_scope != scope:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Account changed")
            advice = None
            if directory["access"]["design"] and "inspect_page" in agent.tool_allowlist:
                entry = await asyncio.to_thread(configured_repair)
                if entry:
                    advice = repair_advice.destination(entry)
            return JSONResponse({**directory, "methods": methods, "repair": advice},
                                headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)

    @router.get("/observed-recipes")
    async def list_observed_recipes(app_id: str) -> JSONResponse:
        try:
            owner_key = await asyncio.to_thread(_active_owner_key)
            store = ObservedRecipeStore(get_workspace_root_dir(), owner_key=owner_key, app_id=app_id)
            recipes = await asyncio.to_thread(store.list_recipes)
            return JSONResponse(
                {"recipes": [r.to_summary_dict() for r in recipes]},
                headers={"Cache-Control": "no-store"},
            )
        except WorkbenchError as exc:
            return _runtime_error(exc)

    @router.post("/observed-recipes", dependencies=[Depends(_require_same_origin)])
    async def save_observed_recipe(request: Request) -> JSONResponse:
        try:
            payload = await _request_object(request)
            spec = SaveObservedRecipeRequest.model_validate(payload)
            owner_key = await asyncio.to_thread(_active_owner_key)
            store = ObservedRecipeStore(get_workspace_root_dir(), owner_key=owner_key, app_id=spec.app_id)
            saved = await asyncio.to_thread(store.save, spec)
            return JSONResponse(saved.to_summary_dict(), headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            _log_workbench_diag(
                level=logging.WARNING,
                session_id="-",
                turn_id="-",
                req_id="-",
                stage="observed_recipe",
                reason=f"save_rejected:{exc.code}",
                exc=exc,
            )
            return _runtime_error(exc)
        except (ValueError, TypeError) as exc:
            _log_workbench_diag(
                level=logging.WARNING,
                session_id="-",
                turn_id="-",
                req_id="-",
                stage="observed_recipe",
                reason="save_rejected:INVALID_RECIPE_PAYLOAD",
                exc=exc,
            )
            return _runtime_error(WorkbenchError(400, "INVALID_RECIPE_PAYLOAD", "常用任务配置格式无效"))

    @router.patch("/observed-recipes/{recipe_id}/callable", dependencies=[Depends(_require_same_origin)])
    async def toggle_observed_recipe_callable(recipe_id: str, request: Request) -> JSONResponse:
        try:
            payload = await _request_object(request)
            app_id_val = str(payload.get("app_id") or "").strip()
            ai_callable_val = bool(payload.get("ai_callable", True))
            ai_desc_val = payload.get("ai_description") if "ai_description" in payload else None
            owner_key = await asyncio.to_thread(_active_owner_key)
            store = ObservedRecipeStore(get_workspace_root_dir(), owner_key=owner_key, app_id=app_id_val)
            updated = await asyncio.to_thread(
                store.set_ai_callable,
                recipe_id,
                ai_callable=ai_callable_val,
                ai_description=str(ai_desc_val) if ai_desc_val is not None else None,
            )
            return JSONResponse(updated.to_summary_dict(), headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)

    @router.post("/callable-flows/execute-proposal", dependencies=[Depends(_require_same_origin)])
    async def execute_callable_flow_proposal(request: Request) -> JSONResponse:
        try:
            payload = await _request_object(request)
            wb_session_id = validate_session_id(str(payload.get("wb_session_id") or ""))
            proposal_id = str(payload.get("proposal_id") or "").strip()
            agent_id = str(payload.get("agent_id") or "default-general").strip()
            mode = str(payload.get("mode") or "guided_auto").strip()
            execution_mode = str(payload.get("execution_mode") or "sample_trial").strip()
            if execution_mode not in {"sample_trial", "execute"}:
                raise WorkbenchError(400, "INVALID_EXECUTION_MODE", "不支持的执行模式")
            if mode != "guided_auto":
                raise WorkbenchError(403, "READ_ONLY_POLICY_BLOCKED", "执行流程提案需在协同模式下运行")
            sample_limit = max(1, min(10, int(payload.get("sample_limit") or 3)))
            expected_origin = str(payload.get("expected_origin") or "").strip() or None

            owner_key = await asyncio.to_thread(_active_owner_key)
            workspace = get_workspace_root_dir()
            session_dir = workspace / "workbench_sessions" / wb_session_id
            if not session_dir.is_dir():
                raise WorkbenchError(404, "WORKBENCH_SESSION_NOT_FOUND", "工作台会话不存在")
            proposal = await asyncio.to_thread(
                CallableFlowProposalStore(session_dir).load, proposal_id, owner_key=owner_key,
            )
            target_app_id = str(proposal["app_id"])
            target_tab_id = str(proposal.get("tab_id") or payload.get("tab_id") or "").strip()
            if not target_tab_id:
                raise WorkbenchError(400, "WORKBENCH_TAB_REQUIRED", "缺少目标页面标签页")
            agent_opt = await asyncio.to_thread(resolve_workbench_agent, agent_id)
            allowed_origins = (
                await asyncio.to_thread(_resolve_read_targets, target_app_id, [], agent_opt)
            ).get(target_app_id) or []
            allowed_origin_set = {o.lower() for o in allowed_origins if isinstance(o, str) and o}
            proposal_origin = str(proposal.get("expected_origin") or "").strip()
            if expected_origin and allowed_origin_set and expected_origin.lower() not in allowed_origin_set:
                raise WorkbenchError(403, "WORKBENCH_ORIGIN_MISMATCH", "目标页面来源不在该应用授权范围内")
            if expected_origin:
                effective_origin: str | None = expected_origin
            elif proposal_origin and (not allowed_origin_set or proposal_origin.lower() in allowed_origin_set):
                effective_origin = proposal_origin
            elif allowed_origins:
                effective_origin = allowed_origins[0]
            else:
                effective_origin = None
            scope = await asyncio.to_thread(bridge.execution.draft_binding, target_app_id, agent_id, mode)
            store = DraftStore(workspace, scope)
            doc, _, _ = await asyncio.to_thread(store.load_automation_document, str(proposal["draft_id"]))
            runner = UnifiedAutomationRunner()
            runner.evidence_store = TrialEvidenceStore(workspace, store.namespace)
            runner.dataset_store = AutomationDatasetStore(workspace, store.namespace)

            if proposal["mode"] == "single":
                res = await asyncio.to_thread(
                    runner.execute,
                    document=doc,
                    namespace=store.namespace,
                    tab_id=target_tab_id,
                    execution_mode=execution_mode,
                    sample_limit=1,
                    inputs=dict(proposal.get("inputs") or {}),
                    expected_origin=effective_origin,
                )
                return JSONResponse(
                    {
                        "ok": res.get("status") in {"completed", "waiting_human"},
                        "proposal_id": proposal_id,
                        "mode": "single",
                        "status": res.get("status"),
                        "total_rows": 1,
                        "processed_rows": 1,
                        "succeeded_rows": 1 if res.get("status") == "completed" else 0,
                        "failed_rows": 0 if res.get("status") in {"completed", "waiting_human"} else 1,
                        "waiting_human": res.get("status") == "waiting_human",
                        "stop_reason": res.get("stop_reason"),
                        "human_instruction": res.get("human_instruction"),
                    },
                    headers={"Cache-Control": "no-store"},
                )

            # mode == "batch_from_dataset"
            if proposal.get("has_batch_loop"):
                raise WorkbenchError(
                    409,
                    "WORKBENCH_BATCH_FLOW_REQUIRES_STUDIO",
                    "该流程已内置循环结构，请在流程工作台直接运行",
                )
            policy = ((doc.get("revision") or {}).get("definition") or {}).get("policy") or {}
            max_rows = max(1, min(int(policy.get("max_rows") or 5000), 5000))
            row_cap = sample_limit if execution_mode == "sample_trial" else max_rows
            mapped_rows = await asyncio.to_thread(
                extract_mapped_rows_from_dataset,
                session_dir,
                str(proposal["source_dataset_id"]),
                dict(proposal.get("field_mapping") or {}),
                limit=row_cap,
            )
            if not mapped_rows:
                raise WorkbenchError(409, "WORKBENCH_DATASET_EMPTY", "源数据集中没有可执行的记录")

            succeeded_rows = 0
            failed_rows = 0
            last_status = "completed"
            last_stop_reason: str | None = None
            last_human_instruction: str | None = None
            for row_inputs in mapped_rows:
                res = await asyncio.to_thread(
                    runner.execute,
                    document=doc,
                    namespace=store.namespace,
                    tab_id=target_tab_id,
                    execution_mode=execution_mode,
                    sample_limit=1,
                    inputs=row_inputs,
                    expected_origin=effective_origin,
                )
                row_status = str(res.get("status") or "failed")
                last_status = row_status
                last_stop_reason = res.get("stop_reason")
                last_human_instruction = res.get("human_instruction")
                if row_status == "completed":
                    succeeded_rows += 1
                elif row_status in {"waiting_human", "waiting_heal"}:
                    break
                else:
                    failed_rows += 1
                    if failed_rows >= 3:
                        break
            processed_rows = succeeded_rows + failed_rows + (1 if last_status in {"waiting_human", "waiting_heal"} else 0)
            return JSONResponse(
                {
                    "ok": failed_rows == 0 and last_status in {"completed", "waiting_human"},
                    "proposal_id": proposal_id,
                    "mode": "batch_from_dataset",
                    "execution_mode": execution_mode,
                    "status": last_status,
                    "total_rows": int(proposal.get("source_row_count") or len(mapped_rows)),
                    "processed_rows": processed_rows,
                    "succeeded_rows": succeeded_rows,
                    "failed_rows": failed_rows,
                    "waiting_human": last_status == "waiting_human",
                    "stop_reason": last_stop_reason,
                    "human_instruction": last_human_instruction,
                },
                headers={"Cache-Control": "no-store"},
            )
        except WorkbenchError as exc:
            return _runtime_error(exc)
        except (TypeError, ValueError, OSError, RecursionError):
            return _runtime_error(WorkbenchError(400, "INVALID_PROPOSAL_REQUEST", "执行确认单请求参数无效"))

    @router.delete("/observed-recipes/{recipe_id}", dependencies=[Depends(_require_same_origin)])
    async def delete_observed_recipe(recipe_id: str, app_id: str) -> JSONResponse:
        try:
            owner_key = await asyncio.to_thread(_active_owner_key)
            store = ObservedRecipeStore(get_workspace_root_dir(), owner_key=owner_key, app_id=app_id)
            deleted = await asyncio.to_thread(store.delete, recipe_id)
            if not deleted:
                raise WorkbenchError(404, "WORKBENCH_RECIPE_NOT_FOUND", "未找到该常用任务")
            return JSONResponse({"ok": True, "recipe_id": recipe_id}, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)

    @router.post("/runs", dependencies=[Depends(_require_same_origin)])
    async def workbench_start_run(request: Request) -> JSONResponse:
        try:
            payload = await _request_object(request)
            session = await asyncio.to_thread(bridge.execution.match_context, payload)
            result = await bridge.execution.start(session, payload)
            return JSONResponse(result, status_code=202, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)

    @router.get("/runs/{run_id}")
    async def workbench_run_snapshot(run_id: str, wb_session_id: str, session_instance_id: str) -> JSONResponse:
        try:
            session = await asyncio.to_thread(bridge.execution.authorize, wb_session_id, session_instance_id)
            result = await asyncio.to_thread(bridge.execution.snapshot, session, run_id)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)

    @router.get("/runs/by-request/{request_id}")
    async def workbench_request_snapshot(request_id: str, wb_session_id: str, session_instance_id: str) -> JSONResponse:
        try:
            session = await asyncio.to_thread(bridge.execution.authorize, wb_session_id, session_instance_id)
            result = await asyncio.to_thread(bridge.execution.request_snapshot, session, request_id)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)

    @router.post("/runs/{run_id}/{action}", dependencies=[Depends(_require_same_origin)])
    async def workbench_run_action(run_id: str, action: str, request: Request) -> JSONResponse:
        try:
            payload = await _request_object(request)
            session = await asyncio.to_thread(bridge.execution.match_context, payload)
            if action == "cancel" and type(payload.get("expected_state_version")) is int:
                result = await asyncio.to_thread(bridge.execution.cancel, session, run_id, payload["expected_state_version"])
            elif action == "resume" and type(payload.get("expected_state_version")) is int:
                result = await bridge.execution.resume(session, run_id, payload["expected_state_version"])
            else:
                raise WorkbenchError(400, "WORKBENCH_RUN_ACTION_INVALID", "运行操作或版本无效")
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)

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

    @router.post("/form-inspected", dependencies=[Depends(_require_same_origin)])
    async def complete_workbench_form_inspect(receipt: FormInspectReceipt) -> JSONResponse:
        try:
            accepted = await bridge.complete_form_inspect(receipt)
        except WorkbenchError as exc:
            return JSONResponse({"ok": False, "error": exc.code}, status_code=exc.status)
        return JSONResponse(
            {"ok": True} if accepted else {"ok": False, "error": "FORM_INSPECT_NOT_PENDING"},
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

    # P6.3 / P6.4 isolated extension & read-only delegation endpoints
    # Exposed to frontend via app_web.py proxy at /api/genesis/workbench/runtime/extensions/*
    async def _run_extension_route(
        request: Request,
        method: str,
        rest: str,
        *,
        body: dict[str, Any] | None = None,
    ) -> JSONResponse:
        from urllib.parse import urlparse

        captured: list[tuple[int, dict[str, Any]]] = []
        ext_svc: ExtensionRuntimeService = getattr(bridge, "extension_service", None) or get_extension_runtime_service()
        owner_key = await asyncio.to_thread(_active_owner_key)
        try:
            handled = await asyncio.to_thread(
                dispatch_extension_request,
                method=method,
                rest=rest,
                parsed=urlparse(str(request.url)),
                read_json_body=lambda: body if isinstance(body, dict) else {},
                write_json=lambda st, pl: captured.append((st, pl)),
                owner_key=owner_key,
                extension_service=ext_svc,
            )
            if not handled or not captured:
                raise WorkbenchError(404, "EXTENSION_ROUTE_NOT_FOUND", "未找到对应的扩展运行路由")
            status_code, payload = captured[0]
            return JSONResponse(payload, status_code=status_code, headers={"Cache-Control": "no-store"})
        except WorkbenchError as exc:
            return _runtime_error(exc)

    @router.get("/extensions/contracts")
    async def workbench_extension_contracts(request: Request) -> JSONResponse:
        return await _run_extension_route(request, "GET", "extensions/contracts")

    @router.get("/extensions/delegate-config")
    async def workbench_extension_delegate_config_get(request: Request) -> JSONResponse:
        return await _run_extension_route(request, "GET", "extensions/delegate-config")

    @router.put("/extensions/delegate-config", dependencies=[Depends(_require_same_origin)])
    async def workbench_extension_delegate_config_put(request: Request) -> JSONResponse:
        try:
            body = await _request_object(request)
        except WorkbenchError as exc:
            return _runtime_error(exc)
        return await _run_extension_route(request, "PUT", "extensions/delegate-config", body=body)

    @router.post("/extensions/preview", dependencies=[Depends(_require_same_origin)])
    async def workbench_extension_preview(request: Request) -> JSONResponse:
        try:
            body = await _request_object(request)
        except WorkbenchError as exc:
            return _runtime_error(exc)
        return await _run_extension_route(request, "POST", "extensions/preview", body=body)

    @router.post("/extensions/runs", dependencies=[Depends(_require_same_origin)])
    async def workbench_extension_confirm_run(request: Request) -> JSONResponse:
        try:
            body = await _request_object(request)
        except WorkbenchError as exc:
            return _runtime_error(exc)
        return await _run_extension_route(request, "POST", "extensions/runs", body=body)

    @router.get("/extensions/runs")
    async def workbench_extension_list_runs(request: Request) -> JSONResponse:
        return await _run_extension_route(request, "GET", "extensions/runs")

    @router.get("/extensions/runs/{run_id}")
    async def workbench_extension_get_run(run_id: str, request: Request) -> JSONResponse:
        return await _run_extension_route(request, "GET", f"extensions/runs/{run_id}")

    @router.post("/extensions/runs/{run_id}/cancel", dependencies=[Depends(_require_same_origin)])
    async def workbench_extension_cancel_run(run_id: str, request: Request) -> JSONResponse:
        try:
            raw_body = await request.body()
            body = await _request_object(request) if raw_body.strip() else {}
        except WorkbenchError as exc:
            return _runtime_error(exc)
        return await _run_extension_route(request, "POST", f"extensions/runs/{run_id}/cancel", body=body)

    app.include_router(router)
