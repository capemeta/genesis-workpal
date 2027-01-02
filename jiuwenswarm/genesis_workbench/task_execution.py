"""Run typed plans through the same Workbench tools and evidence collector as interactive work."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import partial
import json
import logging
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from jsonschema import Draft202012Validator
from referencing import Registry

from jiuwenswarm.genesis_workbench.analysis import analyze_dataset
from jiuwenswarm.genesis_workbench.source_binding import match_catalog
from jiuwenswarm.genesis_workbench.batch_store import budget
from jiuwenswarm.genesis_workbench.datasets import (
    FieldBindings,
    inspect_dataset_column_population,
    load_dataset,
    save_dataset,
    sensitive_field,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.live_source_hydration import is_page_tap_only_entry
from jiuwenswarm.genesis_workbench.read_sources import PAGE_ROWS, SnapshotAdapter, collect_snapshot, native_number, parse_response
from jiuwenswarm.genesis_workbench.task_planning import (
    BrowserRead,
    McpRead,
    ReuseRead,
    SourceContractError,
    TaskIntent,
    digest,
    rebind_empty_group_dimensions,
    validate_data_source_contract,
)
from jiuwenswarm.genesis_workbench.verification import group_preview
from .collection_state import ReadTask
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

logger = logging.getLogger(__name__)
_SAFE_STEP_CODE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_schema_label(raw: Any, *, max_len: int = 80) -> str:
    text = str(raw or "").strip()
    if not text or sensitive_field(text):
        return "-"
    return re.sub(r"\s+", "_", text)[:max_len]


def validate_sources(
    intent: TaskIntent, collector: WorkbenchTurnEventCollector, servers: list[str], catalog: list[dict],
    adapter: SnapshotAdapter | None = None,
) -> None:
    validate_data_source_contract(intent, require_sources=True)
    sources = intent.sources
    required = {"export_excel"} if "xlsx" in intent.kinds else set()
    needs_host_capture = False
    seen = set()
    for source in sources:
        if isinstance(source, ReuseRead):
            try:
                meta, _ = load_dataset(collector.session_dir, source.dataset_id)
            except WorkbenchError as exc:
                raise SourceContractError("SOURCE_MISSING", "Reusable session dataset not found") from exc
            if meta.get("source_app_id") and meta.get("source_app_id") != collector.app_id:
                raise SourceContractError("SOURCE_PERMISSION_DENIED", "Dataset belongs to a different application")
            src_url = str(meta.get("source_url") or "").strip()
            if src_url and collector.allowed_origins:
                parsed = urlsplit(src_url)
                origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
                if origin and origin not in collector.allowed_origins:
                    raise SourceContractError("SOURCE_PERMISSION_DENIED", "Dataset source origin is no longer authorized")
            continue
        if isinstance(source, McpRead):
            if (collector.exec_mode != "guided_auto" or source.server not in servers or intent.comparisons
                    or not intent.metrics or (adapter is None and intent.kinds != {"metric"})):
                raise SourceContractError("SOURCE_SCOPE_UNAVAILABLE", "MCP source unavailable")
            if adapter is not None:
                required.update({"read_api_data", "fetch_paginated"})
                adapter.contract(intent, collector.context_tab_id)
        else:
            required.add("read_api_data" if source.kind == "api" else "inspect_page")
            if source.all_pages or source.observed_page_ids:
                required.add("fetch_paginated")
            if source.kind == "api":
                proof = getattr(collector, "source_observations", {}).get(source.tab_id)
                requests = [source.req_id] if proof else [source.req_id, *source.observed_page_ids]
                for request in requests:
                    matches = [item for item in catalog if item["tab_id"] == source.tab_id and item["reqId"] == request]
                    if len(matches) != 1:
                        raise SourceContractError("SOURCE_MISSING", "Selected API source not found in observed catalog")
                    match = matches[0]
                    if proof and not is_page_tap_only_entry(match):
                        try:
                            match_catalog(proof, source, match)
                        except WorkbenchError as exc:
                            raise SourceContractError("SOURCE_MISSING", "Selected source changed") from exc
                        if source.observed_page_ids and (not intent.full_scope or collector.exec_mode != "guided_auto"):
                            raise SourceContractError("SOURCE_SCOPE_UNAVAILABLE", "Observation sequence unavailable")
                    if (source.all_pages or source.observed_page_ids) and is_page_tap_only_entry(match):
                        needs_host_capture = True
                    if source.items_path and match["itemsPath"] and match["itemsPath"] != source.items_path:
                        raise SourceContractError("SOURCE_MISSING", "Unknown API field path")
            if source.all_pages and collector.exec_mode != "guided_auto":
                raise SourceContractError("SOURCE_PERMISSION_DENIED", "Paginated full-scope collection requires guided mode")
            if (source.tab_id not in collector.read_target_tabs or source.tab_id in seen
                    or intent.comparisons and not isinstance(source.record_key, str)
                    or intent.full_scope and not source.all_pages and not source.observed_page_ids):
                raise SourceContractError("SOURCE_SCOPE_UNAVAILABLE", "Source scope unavailable")
            seen.add(source.tab_id)
    if not required.issubset(collector.runtime_permissions):
        raise SourceContractError("SOURCE_PERMISSION_DENIED", "Missing source or delivery permission")
    if needs_host_capture:
        raise SourceContractError("SOURCE_HOST_CAPTURE_REQUIRED", "Paginated reads need a live host capture")


@asynccontextmanager
async def read_budget(seconds: float | None) -> AsyncIterator[None]:
    """Reject late results even if an adapter masked cancellation or blocked the event loop."""
    if seconds is None:
        yield
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    async with asyncio.timeout_at(deadline) as timer:
        yield
    if timer.expired() or loop.time() >= deadline:
        raise TimeoutError("Read budget exceeded")


_DATA_TOOL_LABELS: dict[str, str] = {
    "workbench_capture_api_dataset": "采集接口数据",
    "workbench_capture_visible_table": "提取页面表格数据",
    "workbench_reconcile_datasets": "执行双源逐项对账",
    "workbench_analyze_dataset": "宿主统计计算",
    "workbench_render_chart": "渲染统计图表",
    "workbench_generate_word_report": "生成 Word 报告",
    "workbench_generate_ppt_report": "生成 PPT 汇报",
    "workbench_generate_reconciliation_reports": "生成对账报告",
    "workbench_export_excel": "导出 Excel 文件",
}


def _human_metric_name(metric: Any, field_labels: dict[str, str], index: int) -> str:
    metric_cn = {"count": "计数", "sum": "求和", "avg": "平均值", "min": "最小值", "max": "最大值", "ratio": "比率"}
    m_kind = str(getattr(metric, "metric", "count") or "count")
    m_label = metric_cn.get(m_kind, m_kind)
    grp = getattr(metric, "group_column", None)
    val = getattr(metric, "value_column", None)
    grp_label = field_labels.get(grp, grp) if isinstance(grp, str) and grp else ""
    val_label = field_labels.get(val, val) if isinstance(val, str) and val else ""
    if grp_label and val_label:
        return f"按「{grp_label}」统计「{val_label}」（{m_label}）"
    if grp_label:
        return f"按「{grp_label}」分组统计"
    if val_label:
        return f"「{val_label}」{m_label}统计"
    if m_kind == "count":
        return "全部记录数统计"
    return f"统计分析 {index}"


def _resolve_enum_labels_for_column(
    session_dir: Path,
    dataset_id: str,
    column: str,
    display_label: str,
    dictionaries: list[dict[str, Any]],
) -> dict[str, str] | None:
    """Deterministically match a coded group column's observed distinct values against discovered page dictionaries."""
    if not column or not dictionaries:
        return None
    try:
        _, records = load_dataset(session_dir, dataset_id)
    except Exception:
        return None
    if not records:
        return None
    observed_codes: set[str] = set()
    bindings = FieldBindings()
    for row in records:
        if not isinstance(row, dict):
            continue
        present, val = bindings.read(row, column)
        if not present or val is None or isinstance(val, (dict, list, bool)):
            continue
        text = str(val).strip()
        if not text:
            continue
        observed_codes.add(text)
        if len(observed_codes) > 40:
            return None
    if not observed_codes:
        return None
    # Only translate coded values (short ASCII / digits / enum tokens), never already-readable Chinese prose.
    if not all(len(c) <= 20 and all(ord(ch) < 128 for ch in c) for c in observed_codes):
        return None

    col_leaf = column.rsplit(".", 1)[-1].casefold()
    norm_label = display_label.strip().casefold() if display_label else ""
    scored: list[tuple[int, float, dict[str, str]]] = []
    for entry in dictionaries:
        if not isinstance(entry, dict) or not isinstance(entry.get("map"), dict):
            continue
        raw_map = entry["map"]
        clean_map = {
            str(k).strip(): str(v).strip()
            for k, v in raw_map.items()
            if str(k).strip() and isinstance(v, str) and str(v).strip()
            and not sensitive_field(str(k)) and len(str(v).strip()) <= 40
        }
        if len(clean_map) < 2:
            continue
        hits = observed_codes & set(clean_map.keys())
        if not hits:
            continue
        coverage = len(hits) / len(observed_codes)
        # Require 100% coverage for small code sets, or >= 80% with at least 2 matched codes.
        if coverage < 1.0 and not (len(hits) >= 2 and coverage >= 0.8):
            continue
        dict_name = str(entry.get("name") or "").strip().casefold()
        name_score = 0
        if norm_label and dict_name and (dict_name == norm_label or norm_label in dict_name or dict_name in norm_label):
            name_score = 3
        elif col_leaf and dict_name and (col_leaf == dict_name or col_leaf in dict_name or dict_name in col_leaf):
            name_score = 2
        elif entry.get("source") == "dom_select" and norm_label and norm_label in dict_name:
            name_score = 3
        scored.append((name_score, coverage, clean_map))

    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1], -len(item[2])), reverse=True)
    top_name_score, top_cov, top_map = scored[0]
    # Require either a unique name-matched winner OR a single unambiguous full-coverage dictionary.
    if len(scored) > 1:
        second_name_score, second_cov, _ = scored[1]
        if top_name_score == second_name_score and abs(top_cov - second_cov) < 0.01:
            return None
    if top_name_score == 0 and (len(observed_codes) < 2 or top_cov < 1.0):
        return None
    labels: dict[str, str] = {}
    used_display: set[str] = set()
    for code in sorted(observed_codes):
        if code not in top_map:
            continue
        text = top_map[code]
        formatted = f"{text}（{code}）"
        if len(formatted) > 80 or formatted in used_display:
            continue
        labels[code] = formatted
        used_display.add(formatted)
    return labels or None


def _sanitize_endpoint_path(raw_method: Any, raw_path: Any) -> str | None:
    path_str = str(raw_path or "").strip()
    if not path_str:
        return None
    parsed = urlsplit(path_str)
    clean_path = (parsed.path or path_str.split("?", 1)[0]).strip()
    if not clean_path or not clean_path.startswith("/"):
        return None
    clean_path = re.sub(r"[\x00-\x1f\s]+", "", clean_path)[:120]
    method = str(raw_method or "GET").strip().upper()
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        method = "GET"
    return f"{method} {clean_path}"


_EMPTY_GROUP_SENTINELS = frozenset({"（缺少字段）", "（空值）", "（空字符串）", "（仅空白）"})
_ABORT_COLLECTION_REASONS = frozenset({
    "COLLECTION_TIMEOUT",
    "COLLECTION_INTERRUPTED",
    "COLLECTION_AUTH_EXPIRED",
    "COLLECTION_SOURCE_REJECTED",
    "COLLECTION_TOTAL_CONFLICT",
    "COLLECTION_DATA_CHANGED",
    "COLLECTION_PAGE_GAP",
    "WORKBENCH_PAGE_CHANGED",
    "API_CAPTURE_LIMIT",
    "PAGE_LIMIT_REACHED",
    "ROW_LIMIT_REACHED",
})


def _has_aborted_partial_capture(collector: WorkbenchTurnEventCollector, ids: list[str]) -> bool:
    selected = collector.selection()
    if selected is None or not selected.accepts(ids):
        return True
    if not collector.fatal_full_capture or collector.can_deliver_observed_review:
        return False
    reason = str(getattr(collector, "collection_failure_reason", "") or "").strip()
    if reason in _ABORT_COLLECTION_REASONS:
        return True
    for ds_id in ids:
        cov = (collector.evidence.sources.get(ds_id) or {}).get("coverage") or {}
        if cov.get("status") == "partial" or cov.get("traversal") == "interrupted":
            return True
    return False


def _inspect_group_profile(session_dir: Path, dataset_id: str) -> dict[str, Any]:
    """Return desensitized group distribution counts (never exposes group labels or business values)."""
    try:
        _, rows = load_dataset(session_dir, dataset_id)
    except WorkbenchError:
        return {}
    total_rows = 0
    empty_rows = 0
    non_empty_groups = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        cnt = int(row.get("count") or 0)
        total_rows += cnt
        grp = row.get("group")
        if grp is None or (isinstance(grp, str) and (not grp.strip() or grp in _EMPTY_GROUP_SENTINELS)):
            empty_rows += cnt
        else:
            non_empty_groups += 1
    return {
        "total_rows": total_rows,
        "distinct_groups": len(rows),
        "empty_rows": empty_rows,
        "all_empty": total_rows > 0 and non_empty_groups == 0 and empty_rows == total_rows,
    }


def _build_collection_provenance(
    *,
    intent: TaskIntent,
    catalog: list[dict],
    field_labels: dict[str, str],
    dict_translated_cols: set[str],
    source_meta: dict[str, Any] | None = None,
    all_empty_cols: set[str] | None = None,
) -> dict[str, Any] | None:
    if not intent.sources:
        return None
    primary = intent.sources[0]
    align_by_field: dict[str, tuple[str, str]] = {}
    endpoint: str | None = None
    source_kind: str
    if isinstance(primary, ReuseRead):
        source_kind = "reuse"
    elif isinstance(primary, McpRead):
        source_kind = "mcp"
        endpoint = f"MCP {primary.server}/{primary.tool}"[:120]
    elif primary.kind == "api":
        source_kind = "api"
        entry = next(
            (item for item in catalog if item.get("tab_id") == primary.tab_id and item.get("reqId") == primary.req_id),
            None,
        )
        if isinstance(entry, dict):
            endpoint = _sanitize_endpoint_path(
                entry.get("method"),
                entry.get("urlPath") or entry.get("path") or entry.get("url"),
            )
            align = entry.get("tableAlignment")
            align_cols = align.get("columns") if isinstance(align, dict) and isinstance(align.get("columns"), list) else []
            for col in align_cols:
                if isinstance(col, dict) and isinstance(col.get("field"), str):
                    mtype = "exact" if col.get("match") == "exact_value" else "partition"
                    align_by_field[col["field"]] = (str(col.get("header") or "").strip(), mtype)
        if not endpoint and isinstance(source_meta, dict):
            endpoint = _sanitize_endpoint_path("GET", source_meta.get("source_url"))
    else:
        source_kind = "dom"

    dimensions: list[dict[str, Any]] = []
    seen_dims: set[tuple[str, str]] = set()
    for metric in intent.metrics:
        for role, col in (
            ("group", metric.group_column),
            ("value", metric.value_column),
            ("date", metric.date_column),
        ):
            if not col or not isinstance(col, str) or sensitive_field(col):
                continue
            key = (role, col)
            if key in seen_dims:
                continue
            seen_dims.add(key)
            aligned_header, aligned_kind = align_by_field.get(col, ("", ""))
            label = (field_labels.get(col) or aligned_header or col).strip()[:64]
            if source_kind == "dom":
                alignment = "dom"
            elif source_kind == "reuse":
                alignment = "reuse"
            elif aligned_kind:
                alignment = aligned_kind
            else:
                alignment = "semantic"
            safe_field = _safe_schema_label(col, max_len=96)
            dim_entry: dict[str, Any] = {
                "label": label,
                "field": safe_field,
                "role": role,
                "alignment": alignment,
                "dict_translated": col in dict_translated_cols,
            }
            if all_empty_cols and col in all_empty_cols:
                dim_entry["all_empty"] = True
            dimensions.append(dim_entry)
            if len(dimensions) >= 8:
                break
        if len(dimensions) >= 8:
            break

    if not endpoint and not dimensions:
        return None
    return {
        "source_kind": source_kind,
        **({"endpoint": endpoint} if endpoint else {}),
        "dimensions": dimensions,
    }


async def collect_browser_source(
    source: BrowserRead,
    collector: WorkbenchTurnEventCollector,
    api_choices: list[dict],
    *,
    dataset_name: str = "",
    source_app_name: str = "",
    source_menu_path: list[str] | None = None,
    count_only: bool = False,
    timeout: float | None = None,
    run_tool: Callable[..., Any] | None = None,
    slot: ReadTask | None = None,
) -> dict[str, Any]:
    """Pure single-tab browser collection primitive shared by ``execute_data`` and ``multi_source``.

    Captures an API or DOM table into an immutable ``ds_*`` dataset without running
    single-table metrics, charts, or document delivery.
    """
    if slot is None and run_tool is None:
        slot = collector.collections.plan(source.tab_id, collector.read_target_tabs.get(source.tab_id) or "temporary")
    if slot:
        slot.source = source
    if run_tool is None:
        tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector, capture_slot=slot)}

        async def _default_run(name: str, **kwargs: Any) -> dict[str, Any]:
            args = {k: v for k, v in kwargs.items() if v is not None}
            span_id = f"plan_{uuid4().hex[:8]}"
            label = _DATA_TOOL_LABELS.get(name, name)
            started = time.monotonic()
            collector.emit_event(
                "tool.start",
                {
                    "span_id": span_id,
                    "tool_name": name,
                    "kind": "browser",
                    "label": label,
                    "page_activity": True,
                    **({"tab_id": source.tab_id} if source.tab_id else {}),
                },
            )
            succeeded = False
            result_preview = ""
            try:
                async with read_budget(timeout):
                    raw = await tools[name].invoke(args)
                result = json.loads(raw)
                if not isinstance(result, dict) or not result.get("ok"):
                    err_code = str(result.get("code") or result.get("error") or "UNKNOWN") if isinstance(result, dict) else "UNKNOWN"
                    result_preview = err_code[:80]
                    if isinstance(result, dict) and result.get("code") == "WORKBENCH_IDENTITY_CHANGED":
                        raise WorkbenchError(409, "PLAN_IDENTITY_CHANGED", "Browser context changed")
                    if isinstance(result, dict) and result.get("code") == "COLLECTION_SCOPE_MISMATCH":
                        raise WorkbenchError(409, "PLAN_SCOPE_CONFLICT", "Query scope conflict")
                    raise WorkbenchError(409, "PLAN_STEP_FAILED", f"无法完成任务步骤 ({name}: {err_code})")
                succeeded = True
                if isinstance(result.get("total_records"), int):
                    result_preview = f"已采集 {result['total_records']} 条记录"
                else:
                    result_preview = "已完成"
                return result
            finally:
                collector.emit_event(
                    "tool.end",
                    {
                        "span_id": span_id,
                        "tool_name": name,
                        "kind": "browser",
                        "label": label,
                        "status": "done" if succeeded else "error",
                        "duration_ms": max(0, int((time.monotonic() - started) * 1000)),
                        "result_preview": result_preview or ("已完成" if succeeded else "步骤未完成"),
                        **({"tab_id": source.tab_id} if source.tab_id else {}),
                    },
                )

        run_tool = _default_run

    eff_app_name = source_app_name or collector.evidence.app_names.get(
        collector.read_target_tabs.get(source.tab_id, ""), ""
    ) or collector.app_name
    if source.kind == "api":
        matches = [item for item in api_choices if item.get("tab_id") == source.tab_id and item.get("reqId") == source.req_id]
        if len(matches) != 1:
            raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "Selected API source not found in observed catalog")
        entry = matches[0]
        observation = getattr(collector, "source_observations", {}).get(source.tab_id)
        if observation and not is_page_tap_only_entry(entry):
            match_catalog(observation, source, entry)
        total = entry.get("totalCount")
        size = entry.get("itemCount")
        large = (
            source.all_pages
            and source.scope_filters is not None
            and not source.retry_dataset_id
            and (total is None or total > 10000 or (size and total > 50 * size))
        )
        source_label = dataset_name or (f"{eff_app_name}（列表数据）" if eff_app_name else "业务列表数据")
        result = await run_tool(
            "workbench_capture_api_dataset",
            dataset_name=source_label,
            req_id=source.req_id,
            tab_id=source.tab_id,
            items_path=source.items_path,
            fetch_all_pages=source.all_pages,
            page_param=source.page_param,
            record_key=source.record_key,
            scope_filters=source.scope_filters,
            max_records=budget().rows if large else None,
            max_pages=2000 if large else None,
            retry_dataset_id=source.retry_dataset_id,
            observed_page_ids=source.observed_page_ids or None,
            source_app_name=eff_app_name or None,
            source_menu_path=source_menu_path or None,
        )
    else:
        dom_label = dataset_name or (f"{eff_app_name}（页面表格）" if eff_app_name else "DOM")
        result = await run_tool(
            "workbench_capture_visible_table",
            dataset_name=dom_label,
            tab_id=source.tab_id,
            mode="count" if count_only else "detail",
            source_app_name=eff_app_name or None,
            source_menu_path=source_menu_path or None,
            **source.dom_plan().model_dump(exclude_none=True),
        )
        if count_only:
            return result

    key = result["dataset_id"]
    metadata = collector.evidence.sources[key]
    proof = metadata.get("collection")
    if proof and (
        source.scope_filters is not None and proof.get("scope_values") != source.scope_filters
        or source.items_path and proof.get("items_path") != source.items_path
        or source.record_key and proof.get("key_path") != source.record_key
    ):
        raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "来源已变化")
    expected_app_id = collector.read_target_tabs.get(source.tab_id)
    if expected_app_id == "":
        expected_app_id = "temporary"
    if (
        metadata.get("source_tab_id") != source.tab_id
        or metadata.get("source_app_id") != expected_app_id
    ):
        raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "来源已变化")
    return result


async def execute_data(
    intent: TaskIntent,
    collector: WorkbenchTurnEventCollector,
    catalog: list[dict],
    *,
    timeout: float | None = None,
    stage_callback: Callable[[str, str, str], None] | None = None,
    planner_model: Any = None,
    prompt: str = "",
) -> None:
    """No free-form tool name, model-supplied rows, SQL, path or execution loop."""
    tools = {item.card.name: item for item in build_workbench_host_tools(collector)}
    tool_seq = 0

    def _emit_stage(stage_id: str, label: str, detail: str = "") -> None:
        if stage_callback is not None:
            stage_callback(stage_id, label, detail)

    async def run(name: str, /, *, capture: ReadTask | None = None, **args: Any) -> dict:
        nonlocal tool_seq
        await collector.check_runtime_access()
        if (name not in tools or name == "workbench_export_excel" and "export_excel" not in collector.runtime_permissions
                or name == "workbench_generate_reconciliation_reports" and "xlsx" in args.get("formats", [])
                and "export_excel" not in collector.runtime_permissions):
            raise WorkbenchError(409, "PLAN_TOOL_UNAVAILABLE", "任务工具不可用")
        tool_seq += 1
        span_id = f"data_tool_{tool_seq}_{uuid4().hex[:6]}"
        label = _DATA_TOOL_LABELS.get(name, name)
        started = time.monotonic()
        collector.emit_event(
            "tool.start",
            {
                "span_id": span_id,
                "tool_name": name,
                "kind": "browser" if name in {"workbench_capture_api_dataset", "workbench_capture_visible_table"} else "tool",
                "label": label,
                "page_activity": name in {"workbench_capture_api_dataset", "workbench_capture_visible_table"},
            },
        )
        succeeded = False
        result_preview = ""
        try:
            try:
                async with read_budget(timeout if name == "workbench_capture_api_dataset" else None):
                    tool = tools[name]
                    if capture is not None:
                        tool = next(t for t in build_workbench_host_tools(collector, capture_slot=capture)
                                    if t.card.name == name)
                    result = json.loads(await tool.invoke({k: v for k, v in args.items() if v is not None}))
            except TimeoutError as exc:
                result_preview = "读取超时"
                session_label = getattr(collector, "session_dir", None)
                logger.warning(
                    "[workbench.diag] session=%s turn=%s stage=execute_step tool=%s code=PLAN_READ_TIMEOUT ms=%s",
                    session_label.name if isinstance(session_label, Path) else "-",
                    collector.turn_id or "-",
                    name,
                    int((time.monotonic() - started) * 1000),
                )
                raise WorkbenchError(409, "PLAN_READ_TIMEOUT", "Read budget exceeded") from exc
            if result.get("ok") is not True:
                if not capture or not capture.hard:
                    collector.evidence.failed_tools.add(name)
                err_code = _SAFE_STEP_CODE_RE.sub("", str(result.get("code") or "STEP_FAILED"))[:64] or "STEP_FAILED"
                result_preview = err_code
                session_label = getattr(collector, "session_dir", None)
                logger.warning(
                    "[workbench.diag] session=%s turn=%s stage=execute_step tool=%s code=%s metric=%s group_col=%s value_col=%s ms=%s",
                    session_label.name if isinstance(session_label, Path) else "-",
                    collector.turn_id or "-",
                    name,
                    err_code,
                    _safe_schema_label(args.get("metric"), max_len=24),
                    _safe_schema_label(args.get("group_column")),
                    _safe_schema_label(args.get("value_column")),
                    int((time.monotonic() - started) * 1000),
                )
                if result.get("code") == "WORKBENCH_IDENTITY_CHANGED":
                    raise WorkbenchError(409, "PLAN_IDENTITY_CHANGED", "Browser context changed")
                if result.get("code") == "COLLECTION_SCOPE_MISMATCH":
                    raise WorkbenchError(409, "PLAN_SCOPE_CONFLICT", "Query scope conflict")
                raise WorkbenchError(409, "PLAN_STEP_FAILED", f"无法完成任务步骤 ({name}: {err_code})")
            succeeded = True
            if name in {"workbench_capture_api_dataset", "workbench_capture_visible_table"} and isinstance(result.get("total_records"), int):
                result_preview = f"已采集 {result['total_records']} 条记录"
                session_label = getattr(collector, "session_dir", None)
                logger.info(
                    "[workbench.diag] session=%s turn=%s stage=collect tool=%s rows=%s pages=%s ms=%s",
                    session_label.name if isinstance(session_label, Path) else "-",
                    collector.turn_id or "-",
                    name,
                    result.get("total_records"),
                    result.get("pages_fetched", "-"),
                    int((time.monotonic() - started) * 1000),
                )
            elif name in {"workbench_analyze_dataset", "workbench_reconcile_datasets"} and isinstance(result.get("total_records"), int):
                result_preview = f"已生成 {result['total_records']} 项统计结果"
            elif isinstance(result.get("filename"), str):
                result_preview = result["filename"]
            else:
                result_preview = "已完成"
            return result
        finally:
            duration_ms = max(0, int((time.monotonic() - started) * 1000))
            collector.emit_event(
                "tool.end",
                {
                    "span_id": span_id,
                    "tool_name": name,
                    "kind": "browser" if name in {"workbench_capture_api_dataset", "workbench_capture_visible_table"} else "tool",
                    "label": label,
                    "status": "done" if succeeded else "error",
                    "duration_ms": duration_ms,
                    "result_preview": result_preview or ("已完成" if succeeded else "步骤未完成"),
                },
            )

    is_reuse_only = bool(intent.sources) and all(isinstance(s, ReuseRead) for s in intent.sources)
    if is_reuse_only:
        _emit_stage("collecting", "复用本会话已采集数据", "正在校验本会话已落盘数据集完整性与访问权限")
    else:
        _emit_stage("collecting", "采集目标数据", "正在从已授权数据源读取全量记录" if intent.full_scope else "正在从已授权数据源读取记录")
    ids = []
    collected_total = 0
    slots = [collector.collections.plan() for _ in intent.sources]
    for source, slot in zip(intent.sources, slots):
        if isinstance(source, ReuseRead):
            meta, _ = await asyncio.to_thread(load_dataset, collector.session_dir, source.dataset_id)
            meta_app = str(meta.get("source_app_id") or "").strip()
            meta_tab = str(meta.get("source_tab_id") or "").strip()
            src_url = str(meta.get("source_url") or "").strip()
            parsed = urlsplit(src_url) if src_url else None
            origin = (
                f"{parsed.scheme}://{parsed.netloc}".lower()
                if parsed and parsed.scheme and parsed.netloc
                else ""
            )
            if meta_app == "temporary":
                temp_origins = (
                    collector.temporary_tab_origins.get(meta_tab)
                    if meta_tab
                    else [o for origins in collector.temporary_tab_origins.values() for o in origins]
                )
                allowed_temp = {str(o).lower() for o in (temp_origins or []) if o}
                if not allowed_temp or (origin and origin not in allowed_temp):
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "数据集来源的应用权限已变化")
            elif meta_app and meta_app != collector.app_id:
                linked_origins = {str(o).lower() for o in (collector.read_targets.get(meta_app) or []) if o}
                if not linked_origins or (origin and origin not in linked_origins):
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "数据集来源的应用权限已变化")
            elif origin and collector.allowed_origins:
                primary_origins = {str(o).lower() for o in collector.allowed_origins if o}
                if origin not in primary_origins:
                    raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "数据集来源的应用权限已变化")
            await collector.require_dataset_sources([source.dataset_id])
            collector.evidence.sources[source.dataset_id] = meta
            collector.collections.bind(slot, [meta])
            if isinstance(meta.get("total_records"), int):
                collected_total += meta["total_records"]
            ids.append(source.dataset_id)
            continue
        if isinstance(source, McpRead):
            # Only the confirmed reader can publish this input into this turn's evidence.
            meta, = collector.evidence.sources.values()
            if not collector.evidence.contract or meta.get("source_kind") != "mcp_snapshot":
                raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "Missing authorized snapshot")
            collector.collections.bind(slot, [meta])
            ids.append(meta["dataset_id"])
            continue
        count_only = (
            source.kind == "dom"
            and source.all_pages
            and intent.kinds == {"metric"}
            and len(intent.metrics) == 1
            and intent.metrics[0].model_dump(exclude_none=True) == {"metric": "count"}
        )
        slot.tab = source.tab_id
        slot.app = collector.read_target_tabs.get(source.tab_id) or "temporary"
        result = await collect_browser_source(
            source,
            collector,
            catalog,
            dataset_name="DOM" if source.kind == "dom" else "",
            count_only=count_only,
            slot=slot,
            run_tool=partial(run, capture=slot),
        )
        if isinstance(result.get("total_records"), int):
            collected_total += result["total_records"]
        if count_only:
            return
        ids.append(result["dataset_id"])

    plan = collector.evidence.contract
    if plan and [collector.evidence._binding(collector.evidence.sources[key]) for key in ids] != [
        item.model_dump() for item in plan.sources
    ]:
        raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "来源已变化")
    if _has_aborted_partial_capture(collector, ids):
        if ids and hasattr(collector, "emit_collection_provenance"):
            provenance = _build_collection_provenance(
                intent=intent,
                catalog=catalog,
                field_labels=dict(getattr(collector, "field_labels", None) or {}),
                dict_translated_cols=set(),
                source_meta=collector.evidence.sources.get(ids[0]),
            )
            if provenance:
                collector.emit_collection_provenance(ids[0], provenance)
        logger.warning(
            "[workbench.diag] session=%s turn=%s stage=collect_abort reason=%s rows=%d",
            collector.session_dir.name,
            collector.turn_id or "-",
            _safe_schema_label(
                getattr(collector, "collection_failure_reason", "") or "FULL_SCOPE_UNVERIFIED",
                max_len=64,
            ),
            collected_total,
        )
        return
    formats = sorted(intent.kinds & {"xlsx", "docx", "pptx"})
    targets = []
    if intent.comparisons or intent.metrics:
        row_hint = f"基于已采集的 {collected_total} 条记录，" if collected_total > 0 else ""
        _emit_stage(
            "analyzing",
            "宿主统计与核对",
            f"{row_hint}正在执行 {len(intent.metrics) or len(intent.comparisons)} 项确定性计算",
        )
    if intent.comparisons:
        report = await run(
            "workbench_reconcile_datasets", left_id=ids[0], right_id=ids[1],
            left_key=intent.sources[0].record_key, right_key=intent.sources[1].record_key,
            value_fields=[c.model_dump(exclude_none=True) for c in intent.comparisons], cardinality="one_to_one",
        )
        targets.append(report["dataset_id"])
    field_labels = dict(getattr(collector, "field_labels", None) or {})
    enum_dicts = list(getattr(collector, "enum_dictionaries", None) or [])
    dict_translated_cols: set[str] = set()
    all_empty_cols: set[str] = set()
    metric_profiles: list[dict[str, Any]] = []
    for index, metric in enumerate(intent.metrics, 1):
        metric_args = metric.model_dump(exclude_none=True)
        grp_col = metric_args.get("group_column")
        if grp_col and enum_dicts and not collector.evidence.contract:
            resolved_labels = await asyncio.to_thread(
                _resolve_enum_labels_for_column,
                collector.session_dir,
                ids[0],
                grp_col,
                field_labels.get(grp_col, ""),
                enum_dicts,
            )
            if resolved_labels:
                metric_args["value_labels"] = resolved_labels
                dict_translated_cols.add(grp_col)
        result = await run(
            "workbench_analyze_dataset",
            dataset_id=ids[0],
            name=_human_metric_name(metric, field_labels, index),
            **metric_args,
        )
        targets.append(result["dataset_id"])
        if grp_col and not sensitive_field(grp_col):
            grp_profile = await asyncio.to_thread(
                _inspect_group_profile,
                collector.session_dir,
                result["dataset_id"],
            )
            if grp_profile:
                profile_entry: dict[str, Any] = {
                    "metric": metric.metric,
                    "group_column": _safe_schema_label(grp_col, max_len=96),
                    "group_label": (field_labels.get(grp_col) or grp_col)[:64],
                    **grp_profile,
                }
                metric_profiles.append(profile_entry)
                if grp_profile.get("all_empty"):
                    all_empty_cols.add(grp_col)
                    logger.warning(
                        "[workbench.diag] session=%s turn=%s stage=analyze_warn code=ALL_EMPTY_GROUP group_col=%s rows=%d",
                        collector.session_dir.name,
                        collector.turn_id or "-",
                        _safe_schema_label(grp_col, max_len=64),
                        int(grp_profile.get("total_rows") or 0),
                    )
    # P0-B: Bounded 1-shot L2 semantic self-heal when a grouped column is 100% empty on a non-empty dataset.
    if (
        all_empty_cols
        and ids
        and collected_total > 0
        and planner_model is not None
        and not collector.evidence.contract
        and not intent.comparisons
        and not (collector.fatal_full_capture and not collector.can_deliver_observed_review)
    ):
        populated_cols, empty_cols = await asyncio.to_thread(
            inspect_dataset_column_population,
            collector.session_dir,
            ids[0],
        )
        if populated_cols:
            failed_metrics_payload = [
                {
                    "group_column": m.group_column,
                    "label": field_labels.get(m.group_column, m.group_column),
                    "metric": m.metric,
                }
                for m in intent.metrics
                if m.group_column and m.group_column in all_empty_cols
            ]
            table_align_cols: list[dict[str, Any]] = []
            primary_src = intent.sources[0] if intent.sources else None
            if isinstance(primary_src, BrowserRead) and primary_src.kind == "api":
                matched_entry = next(
                    (
                        item for item in catalog
                        if item.get("tab_id") == primary_src.tab_id and item.get("reqId") == primary_src.req_id
                    ),
                    None,
                )
                if isinstance(matched_entry, dict) and isinstance(matched_entry.get("tableAlignment"), dict):
                    raw_cols = matched_entry["tableAlignment"].get("columns")
                    if isinstance(raw_cols, list):
                        table_align_cols = raw_cols
            replacements = await rebind_empty_group_dimensions(
                planner_model,
                prompt,
                failed_metrics_payload,
                populated_cols,
                empty_cols,
                table_alignment=table_align_cols,
                field_labels=field_labels,
                existing_group_columns={m.group_column for m in intent.metrics if m.group_column},
                diag_context={"session": collector.session_dir.name, "turn": collector.turn_id or "-", "req": "-"},
            )
            if replacements:
                old_metrics = list(intent.metrics)
                applied_replacements: dict[int, tuple[Any, Any]] = {}
                _emit_stage("analyzing", "自动修正空分组字段并重算", "检测到分组字段全为空，已从当前数据集中重新匹配并重算")
                for idx, old_metric in enumerate(old_metrics):
                    if old_metric.group_column not in replacements:
                        continue
                    old_col = old_metric.group_column
                    new_col = replacements[old_col]
                    candidate_labels = dict(field_labels)
                    if old_col in candidate_labels and new_col not in candidate_labels:
                        candidate_labels[new_col] = candidate_labels[old_col]
                    try:
                        new_metric = old_metric.model_copy(update={"group_column": new_col})
                        metric_args = new_metric.model_dump(exclude_none=True)
                        if new_col and enum_dicts:
                            resolved_labels = await asyncio.to_thread(
                                _resolve_enum_labels_for_column,
                                collector.session_dir,
                                ids[0],
                                new_col,
                                candidate_labels.get(new_col, ""),
                                enum_dicts,
                            )
                            if resolved_labels:
                                metric_args["value_labels"] = resolved_labels
                                dict_translated_cols.add(new_col)
                        new_result = await run(
                            "workbench_analyze_dataset",
                            dataset_id=ids[0],
                            name=_human_metric_name(new_metric, candidate_labels, idx + 1),
                            **metric_args,
                        )
                    except (WorkbenchError, ValueError) as heal_exc:
                        logger.warning(
                            "[workbench.diag] session=%s turn=%s stage=l2_heal_empty_group status=reanalyze_failed old=%s new=%s exc=%s",
                            collector.session_dir.name,
                            collector.turn_id or "-",
                            _safe_schema_label(old_col, max_len=64),
                            _safe_schema_label(new_col, max_len=64),
                            type(heal_exc).__name__,
                        )
                        continue
                    old_ds_id = targets[idx]
                    collector.evidence.results.pop(old_ds_id, None)
                    collector.calculation_issues.pop(old_ds_id, None)
                    targets[idx] = new_result["dataset_id"]
                    field_labels.update(candidate_labels)
                    applied_replacements[idx] = (old_metric, new_metric)
                    if new_col and not sensitive_field(new_col):
                        grp_profile = await asyncio.to_thread(
                            _inspect_group_profile,
                            collector.session_dir,
                            new_result["dataset_id"],
                        )
                        if grp_profile:
                            healed_profile: dict[str, Any] = {
                                "metric": new_metric.metric,
                                "group_column": _safe_schema_label(new_col, max_len=96),
                                "group_label": (field_labels.get(new_col) or new_col)[:64],
                                **grp_profile,
                            }
                            old_safe = _safe_schema_label(old_col, max_len=96)
                            replaced_profile = False
                            updated_profiles: list[dict[str, Any]] = []
                            for p in metric_profiles:
                                if (
                                    not replaced_profile
                                    and p.get("group_column") == old_safe
                                    and p.get("metric") == old_metric.metric
                                ):
                                    updated_profiles.append(healed_profile)
                                    replaced_profile = True
                                else:
                                    updated_profiles.append(p)
                            metric_profiles = updated_profiles
                            if grp_profile.get("all_empty"):
                                all_empty_cols.add(new_col)
                if applied_replacements:
                    healed_goals = []
                    metric_pos = 0
                    for goal in intent.goals:
                        if goal.kind == "metric" and goal.metric is not None:
                            if metric_pos in applied_replacements:
                                _, committed_metric = applied_replacements[metric_pos]
                                healed_goals.append(goal.model_copy(update={"metric": committed_metric}))
                            else:
                                healed_goals.append(goal)
                            metric_pos += 1
                        else:
                            healed_goals.append(goal)
                    try:
                        healed_intent = TaskIntent.model_validate(
                            intent.model_copy(update={"goals": healed_goals}).model_dump(exclude_none=True)
                        )
                    except Exception as val_exc:
                        logger.warning(
                            "[workbench.diag] session=%s turn=%s stage=l2_heal_empty_group status=intent_invalid exc=%s",
                            collector.session_dir.name,
                            collector.turn_id or "-",
                            type(val_exc).__name__,
                        )
                    else:
                        intent = healed_intent
                        collector.evidence.intent = healed_intent
                        if hasattr(collector, "field_labels"):
                            collector.field_labels.update(field_labels)
                        if hasattr(collector.evidence, "field_labels"):
                            collector.evidence.field_labels.update(field_labels)
                        still_empty_old = {
                            m.group_column for m in intent.metrics if m.group_column in all_empty_cols
                        }
                        for old_m, _ in applied_replacements.values():
                            if old_m.group_column and old_m.group_column not in still_empty_old:
                                all_empty_cols.discard(old_m.group_column)
    if metric_profiles and hasattr(collector, "metric_profiles"):
        collector.metric_profiles = metric_profiles[:10]
    if ids and hasattr(collector, "emit_collection_provenance"):
        provenance = _build_collection_provenance(
            intent=intent,
            catalog=catalog,
            field_labels=field_labels,
            dict_translated_cols=dict_translated_cols,
            source_meta=collector.evidence.sources.get(ids[0]),
            all_empty_cols=all_empty_cols,
        )
        if provenance:
            collector.emit_collection_provenance(ids[0], provenance)
    if (collector.full_scope_unverified or collector.calculation_pending) and not collector.can_deliver_observed_review:
        return
    if plan and not collector.evidence.required_results():
        raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "计算依据已变化")
    charts = "chart" in intent.kinds
    if formats or charts:
        delivery_names = []
        if charts:
            delivery_names.append("统计图表")
        if "docx" in formats:
            delivery_names.append("Word 报告")
        if "xlsx" in formats:
            delivery_names.append("Excel 表格")
        if "pptx" in formats:
            delivery_names.append("PPT 报告")
        delivery_hint = "正在生成 " + "、".join(delivery_names) if delivery_names else "正在基于已实算结果生成产物"
        _emit_stage("delivering", "生成图表与交付文档", delivery_hint)
    if intent.comparisons:
        if formats:
            await run("workbench_generate_reconciliation_reports", dataset_id=targets[0], formats=formats)
        return
    def _is_chartable_target(ds_id: str) -> bool:
        meta = collector.evidence.results.get(ds_id) or {}
        if meta.get("source_kind") == "aggregation":
            agg = meta.get("aggregation") or {}
            defn = (meta.get("derivation") or {}).get("definition") or {}
            return bool(
                agg.get("group_column")
                or agg.get("unit")
                or defn.get("group_column")
                or defn.get("time_bucket")
            )
        return True

    chart_targets = [key for key in targets if _is_chartable_target(key)]
    if charts and not ({"docx", "pptx"} & set(formats)):
        for key in chart_targets:
            await run("workbench_render_chart", dataset_id=key)
    report_title = f"{collector.app_name}数据统计分析报告" if collector.app_name else "数据统计分析报告"
    if "docx" in formats:
        await run("workbench_generate_word_report", title="WorkPal", sections=[
            {"dataset_id": key, "chart_type": "auto" if charts else "none"} for key in targets
        ], overview_dataset_id=ids[0] if ids else None)
    if "pptx" in formats:
        await run(
            "workbench_generate_ppt_report",
            title=report_title.replace("报告", "汇报"),
            sections=[{"dataset_id": key, "chart_type": "auto"} for key in targets],
            overview_dataset_id=ids[0] if ids else None,
            embed_charts=bool(charts or not collector.evidence.contract),
            record_embedded=charts,
        )
    if "xlsx" in formats:
        if targets:
            await run(
                "workbench_export_excel",
                title=report_title.replace("报告", "报表"),
                dataset_ids=targets,
                overview_dataset_id=ids[0] if ids else None,
                embed_charts=bool(charts),
                record_embedded=bool(charts),
            )
        else:
            for key in ids:
                await run("workbench_export_excel", dataset_id=key)


def _mcp_preview(raw: Any, source: McpRead, intent: TaskIntent, parent: Path) -> list[dict]:
    """MCP JSON is an observation, even when it asserts completeness or includes its own totals."""
    rows = parse_response(raw)
    success = {"ok", "success", "complete", "done"}
    failure = {"isError", "is_error", "truncated", "hasMore", "has_more", "partial"}
    empty = {"error", "errors", "next_cursor", "nextCursor", "next"}
    for key in source.path:
        if (not isinstance(rows, dict) or key not in rows
                or rows.keys() - {key, "total"} - success - failure - empty
                or any(rows.get(name, True) is not True for name in success)
                or any(rows.get(name, False) is not False for name in failure)
                or any(rows.get(name) not in (None, []) for name in empty)
                or "total" in rows and (type(rows["total"]) is not int or rows["total"] < 0)):
            raise ValueError("Invalid or partial MCP envelope")
        rows = rows[key]
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Expected records")
    if len(rows) > PAGE_ROWS:
        raise WorkbenchError(413, "MCP_RESPONSE_LIMIT", "MCP preview exceeds row limit")
    previews = []
    with TemporaryDirectory(prefix="mcp-", dir=parent) as directory:
        root = Path(directory)
        meta, _, _ = save_dataset(root, json.dumps(rows, ensure_ascii=False), name="MCP", source_app_id="mcp",
                                  source_url="", pages_fetched=1, source_kind="provided_records")
        for metric in intent.metrics:
            result = analyze_dataset(root, meta["dataset_id"], "MCP", **metric.model_dump(exclude_none=True))
            proof = result["derivation"]
            if (not all(value is True for key, value in proof["checks"].items() if key != "direct_snapshot")
                    or proof["status"] != "unverified"):
                raise ValueError("Unsafe preview")
            _, groups = load_dataset(root, result["dataset_id"])
            previews.append({"status": "unknown", "reason": "CALCULATION_UNVERIFIED", "recovery": "compare",
                             "preview": group_preview(groups), "unit": proof.get("measure_unit"),
                             "total": str(proof["total"]), "metric": metric.metric, "captured_rows": len(rows)})
    return previews


async def _describe(client: Any, source: McpRead, arguments: dict) -> str:
    from openjiuwen.core.foundation.tool.mcp.base import mcp_tool_annotations

    # The generic Jiuwen card drops outputSchema. Pin the SDK declaration when available.
    session = getattr(client, "_session", None)
    if session is not None:
        result = await asyncio.wait_for(session.list_tools(), timeout=10)
        if result.nextCursor is not None:
            raise ValueError("Incomplete tool directory")
        card, = [item for item in result.tools if item.name == source.tool]
        schema, output = card.inputSchema, card.outputSchema
    else:
        card, = [item for item in await client.list_tools(timeout=10) if item.name == source.tool]
        if card.server_name != source.server:
            raise ValueError("Unexpected MCP server")
        schema, output = card.input_params, None
    annotations = mcp_tool_annotations(card) or {}
    if annotations.get("readOnlyHint") is not True or annotations.get("destructiveHint", False) is not False:
        raise ValueError("Not declared read-only")
    if (not isinstance(schema, dict) or schema.get("type") != "object"
            or not isinstance(schema.get("properties", {}), dict)
            or arguments.keys() - schema.get("properties", {}).keys()):
        raise ValueError("Undeclared MCP argument")
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema, registry=Registry()).validate(arguments)
    return digest([source.server, card.name, card.description, schema, annotations, output])


async def _read_payload(client: Any, tool: str, arguments: dict, *, registered: bool) -> str:
    # Only accept one JSON text block. Conflicting structured data must not be hidden by rendering.
    session = getattr(client, "_session", None)
    if session is None:
        if registered:
            raise ValueError("Missing native MCP result envelope")
        return await client.call_tool(tool_name=tool, arguments=arguments)
    result = await session.call_tool(tool, arguments=arguments)
    if result.isError is not False or len(result.content) != 1 or result.content[0].type != "text":
        raise ValueError("Ambiguous MCP response")
    return await asyncio.to_thread(_validated_payload, result, registered)


def _validated_payload(result: Any, registered: bool) -> str:
    raw = result.content[0].text
    if result.structuredContent is not None:
        parsed = parse_response(raw, strict=registered, numeric=native_number)
        if digest(parsed) != digest(result.structuredContent):
            raise ValueError("Inconsistent MCP content")
    return raw


@asynccontextmanager
async def _mcp_client(
    source: McpRead, collector: WorkbenchTurnEventCollector, config: Any,
) -> AsyncIterator[Any]:
    from openjiuwen.core.common.clients.client_registry import get_client_registry

    if config.server_name != source.server:
        raise ValueError("Unexpected MCP server")
    await collector.check_runtime_access()
    client = get_client_registry().get_client(name=config.client_type, client_type="mcp", config=config)
    try:
        if not await client.connect(timeout=10):
            raise ValueError("Unavailable")
        yield client
    finally:
        await client.disconnect(timeout=5)


async def inspect_mcp(source: McpRead, collector: WorkbenchTurnEventCollector, config: Any, *, registered: bool = False) -> str:
    """Check the tool declaration without sending business arguments."""
    async with _mcp_client(source, collector, config) as client:
        if registered and getattr(client, "_session", None) is None:
            raise ValueError("Missing native MCP result envelope")
        signature = await _describe(client, source, source.arguments)
        await collector.check_runtime_access()
        return signature


async def execute_mcp(
    intent: TaskIntent, collector: WorkbenchTurnEventCollector, config: Any, expected_signature: str,
    adapter: SnapshotAdapter | None = None,
) -> None:
    """Keep exact arguments and transport errors intact across both read modes."""
    source = intent.sources[0]
    if not isinstance(source, McpRead):
        raise ValueError("Expected MCP")
    plan = collector.evidence.contract
    if adapter and (
        adapter.contract(intent, collector.context_tab_id) != plan
        or adapter.provider_digest != digest(config.model_dump(mode="json", exclude={"server_id"}))
        or adapter.tool_digest != expected_signature
    ):
        raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "Unapproved read adapter")
    if not adapter and plan:
        raise ValueError("Missing snapshot reader")
    async with _mcp_client(source, collector, config) as client:
        async def read(cursor: str | None) -> str:
            arguments = dict(source.arguments)
            if cursor is not None:
                arguments["cursor"] = cursor
            await collector.check_runtime_access()
            if await _describe(client, source, arguments) != expected_signature:
                raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "MCP tool declaration changed")
            await collector.check_runtime_access()
            raw = await asyncio.wait_for(
                _read_payload(client, source.tool, arguments, registered=adapter is not None), timeout=45,
            )
            await collector.check_runtime_access()
            if not isinstance(raw, str):
                raise ValueError("Expected plain MCP result")
            return raw

        if adapter:
            meta = await collect_snapshot(
                collector.session_dir, adapter, source, plan, read, collector.check_runtime_access,
            )
            await collector.check_runtime_access()
            collector.emit_collection(meta, required_full=True)
            return
        raw = await read(None)
    await collector.check_runtime_access()
    previews = await asyncio.to_thread(_mcp_preview, raw, source, intent, collector.session_dir)
    await collector.check_runtime_access()
    for preview, goal in zip(previews, intent.goals):
        collector.emit_event("ui.collection", {"name": f"MCP · {goal.quote[:80]}", "coverage": preview})
