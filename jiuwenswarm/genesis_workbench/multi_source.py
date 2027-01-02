# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Multi-tab preflight resolution and serial multi-source collection orchestrator (Phase 1).

Extracted from ``runtime_bridge.py`` so tab authorization, exact-first tab matching,
``AMBIGUOUS_TAB`` preflight disambiguation, single-tab probing, 3-tier source selection
(L0 ObservedRecipe -> 0-LLM deterministic -> 1-LLM ``select_tab_source``), and
desensitized SQL schema catalog preparation stay self-contained and extensible for
Phase 2 (cross-tab resume & prefill) and Phase 3 (specialist delegation).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import inspect
import logging
import re
from pathlib import Path
from typing import Any, Awaitable, Callable

from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.datasets import ReadResult, load_dataset, sensitive_field
from jiuwenswarm.genesis_workbench.egress_policy import (
    AppEgressParticipant,
    ModelEgressBinding,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.live_source_hydration import target_ready
from jiuwenswarm.genesis_workbench.page_observation import InvalidObservation, PageReader
from jiuwenswarm.genesis_workbench.observed_recipes import (
    ObservedRecipeStore,
    match_live_api_for_recipe,
)
from jiuwenswarm.genesis_workbench.reconciliation import (
    reconcile_purchase_payment_difference,
)
from jiuwenswarm.genesis_workbench.resume_ticket import (
    CompletedTabStep,
    CrossTabResumeStore,
    CrossTabResumeTicket,
    InspectedTargetForm,
    WaitingTabStep,
    build_oa_draft_prefill_plan,
)
from jiuwenswarm.genesis_workbench.tab_delegation import (
    TargetTabAssistantResolution,
    TabDelegateReceipt,
    decide_tab_execution_tier,
    raise_if_resolution_blocked,
    register_delegate_datasets_into_hub,
)
from jiuwenswarm.genesis_workbench.tab_opening import (
    TabChoiceOption,
    TabChoiceTokenStore,
    safe_tab_url_path,
)
from jiuwenswarm.genesis_workbench.task_execution import collect_browser_source
from jiuwenswarm.genesis_workbench.task_planning import (
    resolve_source_candidates,
    BrowserRead,
    NavigationTarget,
    SourceContractError,
    TabFillTarget,
    TabReadPlan,
    TaskIntent,
    api_catalog,
    enforce_tab_source_scope,
    select_tab_source,
    try_select_tab_source_deterministically,
)
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

logger = logging.getLogger(__name__)

FATAL_PROBE_ERROR_CODES = frozenset({
    "TAB_CLOSED",
    "TARGET_ORIGIN_CHANGED",
    "IDENTITY_CHANGED",
    "TARGET_NOT_AUTHORIZED",
    "WORKBENCH_BROWSER_UNAVAILABLE",
    "WORKBENCH_PAGE_OUTSIDE_SCOPE",
    "WORKBENCH_IDENTITY_CHANGED",
})


def authorize_open_tabs(
    app_id: str,
    raw_open_tabs: list[dict[str, str]],
    agent: WorkbenchAgentOption,
    *,
    resolve_read_targets: Callable[[str, list[Any], WorkbenchAgentOption, bool], dict[str, list[str]]],
    web_origin: Callable[[Any], str],
    context_tab_id: str | None = None,
    require_current_catalog: bool = True,
    known_app_origins: dict[str, list[str]] | None = None,
) -> tuple[list[dict[str, str]], dict[str, list[str]]]:
    """Zero-trust server-side authorization of client-reported open tabs."""
    if not raw_open_tabs:
        return [], {}
    distinct_other_apps: list[str] = []
    seen_apps: set[str] = {app_id}
    for item in raw_open_tabs:
        item_app = item.get("app_id") or ""
        if item_app and item_app not in seen_apps:
            seen_apps.add(item_app)
            distinct_other_apps.append(item_app)
    authorized_origins: dict[str, list[str]] = {}
    if not distinct_other_apps:
        if isinstance(known_app_origins, dict) and known_app_origins.get(app_id):
            authorized_origins[app_id] = list(known_app_origins[app_id])
        else:
            authorized_origins.update(resolve_read_targets(app_id, [], agent, require_current_catalog))
    else:
        for start in range(0, len(distinct_other_apps), 4):
            chunk = [{"app_id": aid} for aid in distinct_other_apps[start:start + 4]]
            authorized_origins.update(resolve_read_targets(app_id, chunk, agent, require_current_catalog))
        if isinstance(known_app_origins, dict) and known_app_origins.get(app_id):
            authorized_origins[app_id] = list(known_app_origins[app_id])
    authorized: list[dict[str, str]] = []
    for item in raw_open_tabs:
        item_app = item["app_id"]
        origins = authorized_origins.get(item_app, [])
        if not origins:
            continue
        url = item.get("url") or ""
        if url:
            origin = web_origin(url)
            if not origin or origin.lower() not in {o.lower() for o in origins}:
                continue
        elif item.get("tab_id") != context_tab_id:
            # Never trust a secondary tab with an empty URL that cannot prove its live origin.
            continue
        authorized.append(item)
    return authorized, authorized_origins


def extract_column_labels(
    tab_api_choices: list[dict[str, Any]],
    *,
    selected_req_id: str | None = None,
    limit: int = 32,
) -> dict[str, str]:
    """Extract desensitized ``{api_field: ui_header}`` labels from host ``tableAlignment``."""
    labels: dict[str, str] = {}
    candidates = (
        [item for item in tab_api_choices if isinstance(item, dict) and item.get("reqId") == selected_req_id]
        if selected_req_id
        else [item for item in tab_api_choices if isinstance(item, dict)]
    )
    for item in candidates:
        align = item.get("tableAlignment")
        cols = align.get("columns") if isinstance(align, dict) else None
        if not isinstance(cols, list):
            continue
        for col in cols:
            if len(labels) >= limit:
                return labels
            if not isinstance(col, dict):
                continue
            fld = str(col.get("field") or "").strip()[:120]
            hdr = str(col.get("header") or "").strip()[:64]
            if not fld or not hdr or sensitive_field(fld) or sensitive_field(hdr):
                continue
            labels.setdefault(fld, hdr)
    return labels


@dataclass
class MultiSourceContext:
    """Explicit dependency bundle for multi-tab resolution and collection."""

    wb_session_id: str
    turn_id: str
    owner_key: str
    app_id: str
    app_name: str
    context_tab_id: str | None
    exec_mode: str
    user_prompt: str
    page_snapshot: dict[str, Any]
    authorized_open_tabs: list[dict[str, str]]
    authorized_open_origins: dict[str, list[str]]
    read_targets: dict[str, list[str]]
    open_app_targets: dict[str, list[str]]
    catalog_titles: dict[str, str]
    collector: WorkbenchTurnEventCollector
    tab_tokens: TabChoiceTokenStore
    planner_model: Any
    diag_ctx: dict[str, str]
    stage_tracker: Any
    chosen_nav_choice: Any
    stop_plan: Callable[..., None]
    execute_guided_nav_stage: Callable[..., Awaitable[tuple[bool, dict[str, Any], str]]]
    open_tab: Callable[..., Awaitable[dict[str, Any]]] | None
    parse_browser_json: Callable[[str], dict[str, Any]]
    merge_profile_api_alignments: Callable[[list[Any], list[Any]], list[Any]]
    workspace_root: Path
    settle_max_retries: int = 3
    settle_interval_s: float = 0.7
    resume_store: CrossTabResumeStore | None = None
    resumed_ticket: CrossTabResumeTicket | None = None
    resume_on_current_page: bool = False
    intent_dump: dict[str, Any] | None = None
    inspect_target_form: Callable[[str], Awaitable[InspectedTargetForm]] | None = None
    resolve_tab_assistant: Callable[[str, str, str, str], TargetTabAssistantResolution] | None = None
    validate_turn_egress: Callable[[list[AppEgressParticipant]], ModelEgressBinding] | None = None
    execute_tab_delegation: Callable[
        [TabReadPlan, str, TargetTabAssistantResolution, ModelEgressBinding | None],
        Awaitable[tuple[TabDelegateReceipt, list[tuple[str, dict[str, Any]]]]],
    ] | None = None
    has_own_embedded_flow: Callable[[TargetTabAssistantResolution, TabReadPlan], bool] | None = None
    guard_page: Callable[[str], None] | None = None


async def resolve_tab_for_plan(
    ctx: MultiSourceContext,
    plan_item: TabReadPlan,
) -> tuple[str | None, str | None, str | None]:
    """Deterministically resolve a target ``(tab_id, app_id, app_name)`` for a ``TabReadPlan``."""
    collector = ctx.collector
    live_tab_ids = {item["tab_id"] for item in ctx.authorized_open_tabs}
    if ctx.context_tab_id:
        live_tab_ids.add(ctx.context_tab_id)
    hint_norm = plan_item.app_hint.strip().casefold()

    def _app_display(aid: str) -> str:
        return (
            collector.evidence.app_names.get(aid)
            or ctx.catalog_titles.get(aid)
            or (ctx.app_name if aid == ctx.app_id else aid)
        )[:80]

    def _register_tab(tid: str, aid: str, display: str) -> tuple[str, str, str]:
        origins_for_app = (
            ctx.authorized_open_origins.get(aid)
            or ctx.read_targets.get(aid)
            or ctx.open_app_targets.get(aid)
            or []
        )
        collector.read_target_tabs[tid] = aid
        if origins_for_app:
            collector.read_targets[aid] = list(origins_for_app)
            ctx.read_targets[aid] = list(origins_for_app)
        if display:
            collector.evidence.app_names[aid] = display[:80]
        return tid, aid, display

    # Priority 1: explicit plan.tab_id if authorized
    if plan_item.tab_id:
        if plan_item.tab_id in collector.read_target_tabs:
            aid = collector.read_target_tabs[plan_item.tab_id]
            if collector.origins_for_tab(aid, plan_item.tab_id):
                return _register_tab(plan_item.tab_id, aid, _app_display(aid))
        for item in ctx.authorized_open_tabs:
            if item["tab_id"] == plan_item.tab_id:
                aid = item["app_id"]
                return _register_tab(item["tab_id"], aid, _app_display(aid))

    # Collect candidate authorized open tabs matching app_hint (exact match strictly precedes substring).
    exact_open: list[dict[str, str]] = []
    exact_app_ids: set[str] = set()
    fuzzy_open: list[dict[str, str]] = []
    fuzzy_app_ids: set[str] = set()
    if ctx.context_tab_id:
        if hint_norm == ctx.app_id.casefold() or hint_norm == ctx.app_name.casefold():
            exact_app_ids.add(ctx.app_id)
        elif hint_norm and (hint_norm in ctx.app_name.casefold() or ctx.app_name.casefold() in hint_norm):
            fuzzy_app_ids.add(ctx.app_id)
    for item in ctx.authorized_open_tabs:
        aid = item["app_id"]
        disp = _app_display(aid)
        title_cf = (item.get("title") or "").casefold()
        if hint_norm == aid.casefold() or hint_norm == disp.casefold() or hint_norm == title_cf:
            exact_open.append(item)
            exact_app_ids.add(aid)
        elif hint_norm and (
            hint_norm in disp.casefold()
            or disp.casefold() in hint_norm
            or hint_norm in title_cf
        ):
            fuzzy_open.append(item)
            fuzzy_app_ids.add(aid)
    if exact_open or exact_app_ids:
        matched_open = exact_open
        matched_app_ids = exact_app_ids
    else:
        matched_open = fuzzy_open
        matched_app_ids = fuzzy_app_ids

    if (
        ctx.app_id in matched_app_ids
        and ctx.context_tab_id
        and not any(it["tab_id"] == ctx.context_tab_id for it in matched_open)
    ):
        matched_open.insert(0, {
            "tab_id": ctx.context_tab_id,
            "app_id": ctx.app_id,
            "title": str(ctx.page_snapshot.get("title") or ctx.app_name),
            "url": str(ctx.page_snapshot.get("url") or ""),
        })

    # Check session pins across matched apps before issuing AMBIGUOUS_TAB.
    pinned_hits = [
        (aid, tid)
        for aid in sorted(matched_app_ids)
        for tid in (ctx.tab_tokens.lookup_pinned_tab(aid, live_tab_ids),)
        if tid is not None
    ]
    if len(pinned_hits) == 1:
        pinned_aid, pinned_tid = pinned_hits[0]
        return _register_tab(pinned_tid, pinned_aid, _app_display(pinned_aid))

    # Priority 2: unique authorized open tab match
    if len(matched_open) == 1:
        sole = matched_open[0]
        return _register_tab(sole["tab_id"], sole["app_id"], _app_display(sole["app_id"]))

    # Priority 3: >= 2 open tabs -> AMBIGUOUS_TAB disambiguation card
    if len(matched_open) >= 2:
        target_aid = matched_open[0]["app_id"]
        target_aname = _app_display(target_aid)
        cands = [
            TabChoiceOption(
                id="",
                tab_id=item["tab_id"],
                app_id=item["app_id"],
                app_name=_app_display(item["app_id"]),
                title=item.get("title") or _app_display(item["app_id"]),
                url_path=safe_tab_url_path(item.get("url")),
            )
            for item in matched_open
        ]
        issued_tab_recovery = ctx.tab_tokens.issue(
            session_id=ctx.wb_session_id,
            turn_id=ctx.turn_id,
            app_id=target_aid,
            app_name=target_aname,
            original_prompt=ctx.user_prompt,
            candidates=cands,
        )
        if issued_tab_recovery is not None:
            ctx.stop_plan(
                "ambiguousTab",
                target_aname,
                stage="preflight",
                recovery=issued_tab_recovery,
            )
            return None, None, None

    # Priority 4: background open authorized catalog app in guided_auto
    if ctx.exec_mode == "guided_auto" and ctx.open_app_targets and ctx.open_tab is not None:
        exact_cat = [
            aid for aid in ctx.open_app_targets
            if hint_norm == aid.casefold() or hint_norm == (ctx.catalog_titles.get(aid) or "").casefold()
        ]
        fuzzy_cat = [
            aid for aid in ctx.open_app_targets
            if hint_norm and (
                hint_norm in (ctx.catalog_titles.get(aid) or "").casefold()
                or (ctx.catalog_titles.get(aid) or "").casefold() in hint_norm
            )
        ]
        catalog_matches = exact_cat or fuzzy_cat
        if len(catalog_matches) == 1:
            target_aid = catalog_matches[0]
            target_aname = _app_display(target_aid)
            try:
                opened = await ctx.open_tab(
                    {"kind": "app", "app_id": target_aid},
                    new_tab=False,
                    activate=False,
                )
                new_tid = str(opened.get("tab_id") or "")
                if new_tid:
                    return _register_tab(new_tid, target_aid, target_aname)
            except WorkbenchError as open_exc:
                if open_exc.code == "AMBIGUOUS_TAB":
                    ctx.stop_plan(
                        "ambiguousTab",
                        target_aname,
                        stage="preflight",
                        recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
                    )
                    return None, None, None
                ctx.stop_plan(
                    "tabUnavailable",
                    target_aname,
                    stage="preflight",
                    exc=open_exc,
                    recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
                )
                return None, None, None

    ctx.stop_plan(
        "tabUnavailable",
        plan_item.app_hint,
        stage="preflight",
        recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
    )
    return None, None, None


async def probe_single_tab(
    ctx: MultiSourceContext,
    target_tid: str,
    since_seq: int = 0,
    *,
    reader: PageReader | None = None,
    nav_meta: dict | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Probe page profile + list APIs on primary or secondary tab; fast-fail on fatal slot errors."""
    collector = ctx.collector

    reader = reader or PageReader(collector, target_tid)

    def guard() -> None:
        if ctx.guard_page:
            ctx.guard_page(target_tid)

    def _raise_if_fatal_probe(ok_flag: bool, raw_text: str) -> dict[str, Any]:
        parsed = ctx.parse_browser_json(raw_text)
        err_code = str(parsed.get("error") or parsed.get("code") or "").strip().upper()
        if not ok_flag and err_code in FATAL_PROBE_ERROR_CODES:
            raise WorkbenchError(
                409,
                err_code,
                str(parsed.get("message") or err_code),
            )
        return parsed if ok_flag else {}

    is_sec = bool(target_tid and target_tid != ctx.context_tab_id)
    prof: dict[str, Any] = {}
    apis_raw: list[dict[str, Any]] = []
    ok_a = False
    since_args = {"since_seq": since_seq} if since_seq > 0 else {}
    async with collector.browser_read_lock:
        guard()
        try:
            pair = await reader.pair(nav_meta or {"nav_start_seq": since_seq}, guard)
        except (InvalidObservation, TimeoutError):
            return {}, [], []
        guard()
        if pair is not None:
            _, prof, apis_raw = pair
            ok_a = True
        elif is_sec:
            if collector.read_secondary_browser is None:
                raise WorkbenchError(409, "WORKBENCH_BROWSER_UNAVAILABLE", "次标签浏览器连接不可用")
            p_res = await asyncio.wait_for(
                collector.read_secondary_browser(target_tid, "workbench_page_profile", since_args),
                timeout=12.0,
            )
            if p_res is None:
                raise WorkbenchError(409, "WORKBENCH_BROWSER_UNAVAILABLE", "次标签浏览器连接不可用")
            prof = _raise_if_fatal_probe(p_res[0], p_res[1])
            guard()
            a_res = await asyncio.wait_for(
                collector.read_secondary_browser(
                    target_tid,
                    "workbench_list_apis",
                    since_args,
                ),
                timeout=12.0,
            )
            if a_res is not None:
                ok_a = bool(a_res[0])
                a_obj = _raise_if_fatal_probe(a_res[0], a_res[1])
                if isinstance(a_obj.get("apis"), list):
                    apis_raw = a_obj["apis"]
        elif collector.read_registered_browser is not None:
            ok_p, p_txt = await asyncio.wait_for(
                collector.read_registered_browser("workbench_page_profile", since_args),
                timeout=12.0,
            )
            prof = _raise_if_fatal_probe(ok_p, p_txt)
            guard()
            ok_a, a_txt = await asyncio.wait_for(
                collector.read_registered_browser(
                    "workbench_list_apis",
                    since_args,
                ),
                timeout=12.0,
            )
            a_obj = _raise_if_fatal_probe(ok_a, a_txt)
            if isinstance(a_obj.get("apis"), list):
                apis_raw = a_obj["apis"]
    tbls = prof.get("tables") if isinstance(prof.get("tables"), list) else []
    prof_apis = prof.get("apis") if isinstance(prof.get("apis"), list) else []
    effective_apis = apis_raw if (pair is not None or since_seq > 0 or ok_a) else prof_apis
    merged = ctx.merge_profile_api_alignments(effective_apis, prof_apis)
    tab_api_choices = api_catalog(target_tid, merged, [], trial=False)
    return prof, tbls, tab_api_choices


async def _call_nav_stage(
    ctx: MultiSourceContext,
    nav_target: NavigationTarget,
    *,
    target_tab_id: str,
    target_app_id: str,
    allow_nav_override: bool,
    on_pause_recovery: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[bool, dict[str, Any], str]:
    sig_params = inspect.signature(ctx.execute_guided_nav_stage).parameters
    kwargs: dict[str, Any] = {
        "target_tab_id": target_tab_id,
        "target_app_id": target_app_id,
    }
    if "allow_nav_override" in sig_params:
        kwargs["allow_nav_override"] = allow_nav_override
    if "on_pause_recovery" in sig_params and on_pause_recovery is not None:
        kwargs["on_pause_recovery"] = on_pause_recovery
    return await ctx.execute_guided_nav_stage(nav_target, **kwargs)


async def prepare_fill_target(
    ctx: MultiSourceContext,
    fill_target: TabFillTarget,
    *,
    resolved_fill: tuple[str, str, str] | None = None,
    completed_steps: list[CompletedTabStep] | None = None,
    resolved_tabs: list[tuple[str, str, str]] | None = None,
) -> tuple[bool, InspectedTargetForm | None]:
    """Resolve, optionally navigate, and Electron-inspect a cross-tab form fill target."""
    if resolved_fill is not None:
        fill_tid, fill_aid, fill_aname = resolved_fill
    else:
        pseudo_plan = TabReadPlan(
            alias="_fill_target",
            app_hint=fill_target.app_hint,
            tab_id=fill_target.tab_id,
            menu_path=list(fill_target.menu_path),
            **({"target_hint": fill_target.target_hint} if fill_target.target_hint else {}),
            goal_hint=fill_target.goal_hint or "表单预填",
        )
        res_tid, res_aid, res_aname = await resolve_tab_for_plan(ctx, pseudo_plan)
        if not res_tid or not res_aid:
            return False, None
        fill_tid, fill_aid, fill_aname = res_tid, res_aid, res_aname or fill_target.app_hint

    chosen_nav = ctx.chosen_nav_choice
    manual_fill_confirmed = bool(
        ctx.resume_on_current_page
        and ctx.resumed_ticket is not None
        and ctx.resumed_ticket.waiting_step.pause_kind == "fill_target_nav"
        and ctx.resumed_ticket.waiting_step.tab_id == fill_tid
    )
    nav_already_confirmed = bool(
        manual_fill_confirmed
        or (
            chosen_nav is not None
            and chosen_nav.already_open
            and (chosen_nav.target_tab_id or ctx.context_tab_id) == fill_tid
        )
    )
    if fill_target.menu_path and not nav_already_confirmed:
        def _attach_fill_resume_ticket(rec: dict[str, Any]) -> None:
            if (
                completed_steps
                and ctx.resume_store is not None
                and ctx.intent_dump is not None
                and rec.get("action") in {"choose_menu", "confirm_menu", "continue_on_current_page"}
            ):
                ticket_id = ctx.resume_store.issue(
                    session_id=ctx.wb_session_id,
                    owner_key=ctx.owner_key,
                    exec_mode=ctx.exec_mode,
                    original_prompt=ctx.user_prompt,
                    intent_dump=ctx.intent_dump,
                    resolved_tabs=list(resolved_tabs or []),
                    completed_steps=list(completed_steps),
                    waiting_step=WaitingTabStep(
                        step_index=None,
                        alias="_fill_target",
                        tab_id=fill_tid,
                        app_id=fill_aid,
                        app_name=fill_aname,
                        pause_kind="fill_target_nav",
                        nav_token=str(rec.get("nav_token") or "") or None,
                    ),
                )
                rec["resume_ticket_id"] = ticket_id

        nav_ok, _nav_meta, _ = await _call_nav_stage(
            ctx,
            NavigationTarget(
                menu_path=list(fill_target.menu_path),
                target_hint=fill_target.target_hint or fill_target.menu_path[-1],
                tab_id=fill_tid,
                app_hint=fill_target.app_hint,
            ),
            target_tab_id=fill_tid,
            target_app_id=fill_aid,
            allow_nav_override=True,
            on_pause_recovery=_attach_fill_resume_ticket,
        )
        if not nav_ok:
            return False, None

    if ctx.exec_mode != "guided_auto" or "fill" not in ctx.collector.runtime_permissions:
        ctx.stop_plan(
            "clarify",
            f"跨系统预填「{fill_aname}」需要切换到「自动操作」模式并具备填表权限。",
            stage="collecting",
            recovery={"action": "switch_guided_mode", "original_prompt": ctx.user_prompt},
        )
        return False, None

    if ctx.inspect_target_form is None:
        ctx.stop_plan(
            "clarify",
            f"读取「{fill_aname}」目标表单需要在桌面客户端工作台中运行。",
            stage="collecting",
            recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
        )
        return False, None

    ctx.stage_tracker.start("collecting", f"读取目标表单：{fill_aname}", "正在采集目标表单字段并签发防漂移护栏")
    try:
        inspected = await ctx.inspect_target_form(fill_tid)
    except WorkbenchError as exc:
        ctx.stop_plan(
            "sourceMissing",
            f"无法读取「{fill_aname}」目标表单（{exc.code}）：{exc.message}",
            stage="collecting",
            exc=exc,
            recovery={"action": "retry", "original_prompt": ctx.user_prompt},
        )
        return False, None
    ctx.stage_tracker.finish("done", f"已读取「{fill_aname}」{len(inspected.forms_for_prompt)} 个可填字段")
    return True, inspected


async def prepare_reconciled_oa_draft(
    ctx: MultiSourceContext,
    fill_target: TabFillTarget,
    *,
    orders: list[dict[str, Any]],
    payments: list[dict[str, Any]],
    orders_meta: dict[str, Any],
    payments_meta: dict[str, Any],
    source_app_ids: list[str],
    allowed_source_app_ids: set[str],
    resolved_fill: tuple[str, str, str] | None = None,
    completed_steps: list[CompletedTabStep] | None = None,
    resolved_tabs: list[tuple[str, str, str]] | None = None,
    doc_generation: int = 1,
    user_action_cap: str = "draft_only",
    submit_authorized: bool = False,
    allow_org_to_local: bool = False,
    extra_fields: list[dict[str, Any]] | None = None,
    currency: str = "CNY",
    order_key_field: str = "order_no",
    order_amount_field: str = "payable_yuan",
    order_unit: str = "yuan",
    payment_id_field: str = "payment_id",
    payment_join_field: str = "source_order_no",
    payment_amount_field: str = "net_paid_fen",
    payment_unit: str = "fen",
    order_key_rule: dict[str, Any] | None = None,
    payment_key_rule: dict[str, Any] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Run E-1 PO/payment reconciliation and build a verified E-2 OA draft prefill plan.

    Blocks before ``prepare_fill_target`` whenever reconciliation cannot certify full coverage
    or yields no eligible discrepancy rows, and keeps ``submit_authorized=False`` by default.
    """
    recon = reconcile_purchase_payment_difference(
        orders=orders,
        payments=payments,
        orders_meta=orders_meta,
        payments_meta=payments_meta,
        currency=currency,
        order_key_field=order_key_field,
        order_amount_field=order_amount_field,
        order_unit=order_unit,
        payment_id_field=payment_id_field,
        payment_join_field=payment_join_field,
        payment_amount_field=payment_amount_field,
        payment_unit=payment_unit,
        order_key_rule=order_key_rule,
        payment_key_rule=payment_key_rule,
    )
    if not recon.get("can_certify_full"):
        reason = str(recon.get("blocking_reason") or "RECONCILIATION_NOT_CERTIFIED")
        ctx.stop_plan(
            "clarify",
            f"核对未满足全量口径或需先澄清缺失条件（{reason}），已停止进入 OA 预填。",
            stage="collecting",
            recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
        )
        return False, {"reconciliation": recon, "inspected_form": None, "prefill_plan": None}

    eligible_rows = list(recon.get("prefill_eligible_rows") or [])
    if not eligible_rows:
        ctx.stop_plan(
            "clarify",
            "未发现符合预填资格的差异行（异常项已隔离在复核列表），未进入 OA 预填。",
            stage="collecting",
            recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
        )
        return False, {"reconciliation": recon, "inspected_form": None, "prefill_plan": None}

    if len(eligible_rows) != 1:
        ctx.stop_plan("clarify", "请先选定一笔已核实的差额订单。", stage="collecting")
        return False, {"reconciliation": recon, "inspected_form": None, "prefill_plan": None}
    ok, inspected = await prepare_fill_target(
        ctx, fill_target, resolved_fill=resolved_fill, completed_steps=completed_steps, resolved_tabs=resolved_tabs,
    )
    if not ok or inspected is None:
        return False, {"reconciliation": recon, "inspected_form": inspected, "prefill_plan": None}

    try:
        plan = build_oa_draft_prefill_plan(
            reconciliation=recon,
            target_form=inspected,
            source_app_ids=list(source_app_ids),
            allowed_source_app_ids=set(allowed_source_app_ids),
            doc_generation=doc_generation,
            user_action_cap="authorized_submit" if user_action_cap == "authorized_submit" else "draft_only",
            submit_authorized=submit_authorized,
            allow_org_to_local=allow_org_to_local,
            egress_envelope=getattr(ctx.collector, "active_egress_envelope", None),
            extra_fields=extra_fields,
        )
    except WorkbenchError as exc:
        ctx.stop_plan(
            "clarify",
            f"生成 OA 草稿预填计划受限（{exc.code}）：{exc.message}",
            stage="collecting",
            exc=exc,
            recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
        )
        return False, {"reconciliation": recon, "inspected_form": inspected, "prefill_plan": None, "error_code": exc.code}

    return True, {
        "reconciliation": recon,
        "inspected_form": inspected,
        "prefill_plan": plan,
    }


def _purchase_reconciliation(prompt: str) -> bool:
    return all(re.search(term, prompt, re.I) for term in (
        r"采购|应付|验收订单|purchase|payable",
        r"实付|支付|付款|已入账|payment|paid",
        r"核对|差异|差额|对账|reconcil|difference",
    ))


def _oa_review_fields(plan: dict[str, Any], form: InspectedTargetForm) -> list[dict[str, Any]]:
    """Bind a single reviewed discrepancy to unique, blank controls in the inspected document."""
    aliases = {
        "f_order_no": {"订单编号", "订单号", "采购订单号", "order_no", "order number"},
        "f_diff_yuan": {"差额(元)", "差额（元）", "difference_yuan", "diff_yuan", "difference (cny)"},
    }
    if not form.fill_guard or len(plan["drafts"]) != 1 or plan["allow_submit"]:
        return []
    fields = []
    for item in plan["drafts"][0]["fields"]:
        names = aliases[item["field_id"]]
        matches = [f for f in form.forms_for_prompt if any(
            str(f.get(key) or "").strip().lower() in names for key in ("label", "name")
        )]
        if len(matches) != 1:
            return []
        target = matches[0]
        fid = target["field_id"]
        allowed = {"text", "textarea"} if item["kind"] == "text" else {"text", "number"}
        if (fid not in form.valid_field_ids or target.get("disabled") or target.get("current_value")
                or target.get("input_type") not in allowed or not item["proposed_value"]):
            return []
        fields.append({**item, "field_id": fid, "label": target["label"], "original_value": ""})
    return fields if len({field["field_id"] for field in fields}) == 2 else []


async def _prepare_purchase_review(
    ctx: MultiSourceContext,
    target: TabFillTarget,
    steps: list[CompletedTabStep],
    resolved_tabs: list[tuple[str, str, str]],
    resolved_fill: tuple[str, str, str],
) -> bool:
    collector = ctx.collector

    def clarify() -> bool:
        ctx.stop_plan(
            "clarify", "请确认两份全量来源的日期范围、订单号、币种、金额单位及 OA 空白字段后重试。",
            stage="collecting", recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
        )
        return False

    if len(steps) != 2 or len({s.dataset_id for s in steps}) != 2:
        return clarify()
    # Capture timestamps cannot prove a business accounting period.
    if re.search(r"本月|上月|本周|今年|去年|季度|\d{4}[-年/]|(?:this|last) (?:month|year|quarter)", ctx.user_prompt, re.I):
        return clarify()
    await collector.require_dataset_sources([step.dataset_id for step in steps])
    schemas = {
        "orders": {"order_no", "payable_yuan", "acceptance_status", "currency"},
        "payments": {"payment_id", "source_order_no", "net_paid_fen", "posting_status", "currency"},
    }
    sources = {}
    for step in steps:
        meta, rows = await asyncio.to_thread(load_dataset, collector.session_dir, step.dataset_id)
        if (collector.read_target_tabs.get(step.tab_id) != step.app_id or meta["source_app_id"] != step.app_id
                or meta.get("records_sha256") != step.records_sha256 or ReadResult.from_dataset(meta).scope != "snapshot"):
            return clarify()
        roles = [role for role, keys in schemas.items() if keys.issubset(meta["columns"])]
        if len(roles) != 1 or roles[0] in sources or any(row.get("currency") != "CNY" for row in rows):
            return clarify()
        sources[roles[0]] = ({**meta, "captured_at": meta.get("created_at")}, rows)

    ok, result = await prepare_reconciled_oa_draft(
        ctx, target, orders=sources["orders"][1], payments=sources["payments"][1],
        orders_meta=sources["orders"][0], payments_meta=sources["payments"][0],
        source_app_ids=[step.app_id for step in steps], allowed_source_app_ids=set(collector.read_target_tabs.values()),
        resolved_fill=resolved_fill, completed_steps=steps, resolved_tabs=resolved_tabs,
    )
    if not ok:
        return False
    form = result["inspected_form"]
    fields = _oa_review_fields(result["prefill_plan"], form)
    if not fields or (form.tab_id, form.app_id) != resolved_fill[:2]:
        return clarify()
    await collector.require_dataset_sources([step.dataset_id for step in steps])
    for field in fields:
        field["source_dataset_ref"] = " + ".join(step.dataset_id for step in steps)
    collector.fill_plan = [
        {"field_id": field["field_id"], "label": field["label"], "value": field["proposed_value"],
         "source_reason": field["source_dataset_ref"]} for field in fields
    ]
    collector.fill_plan_target_tab_id = form.tab_id
    collector.fill_plan_target_app_name = form.app_name
    collector.requires_human_submit = True
    collector.evidence.fill_plan_target_tab = form.tab_id
    collector.evidence.fill_plan_count = len(fields)
    collector.evidence.reconciled_sources = {step.dataset_id: step.records_sha256 for step in steps}
    collector.emit_step(tool_op="workbench_query_datasets", label="采购付款差额核对")
    collector.oa_draft_review = {
        "fields": fields, "excluded_review_count": result["prefill_plan"]["excluded_review_count"],
        "allow_submit": False, "submit_dispatched": 0,
    }
    return True


async def run_multi_source_collection(
    ctx: MultiSourceContext,
    ms_intent: TaskIntent,
) -> tuple[bool, list[dict[str, Any]]]:
    """Stage 2 host-owned serial multi-tab collection for ``route='multi_source'``."""
    collector = ctx.collector

    # Phase 2A: Preflight-resolve ALL target tabs (plus optional fill_target) before any navigation
    # or collection so multi-app AMBIGUOUS_TAB cards pause cleanly with zero wasted work.
    resolved_plans: list[tuple[TabReadPlan, str, str, str]] = []
    for plan_item in ms_intent.tab_plans:
        tid, tab_aid, tab_aname = await resolve_tab_for_plan(ctx, plan_item)
        if not tid or not tab_aid:
            return False, []
        resolved_plans.append((plan_item, tid, tab_aid, tab_aname or plan_item.app_hint))

    resolved_fill: tuple[str, str, str] | None = None
    if ms_intent.fill_target is not None:
        ft = ms_intent.fill_target
        pseudo_fill = TabReadPlan(
            alias="_fill_target",
            app_hint=ft.app_hint,
            tab_id=ft.tab_id,
            menu_path=list(ft.menu_path),
            **({"target_hint": ft.target_hint} if ft.target_hint else {}),
            goal_hint=ft.goal_hint or "表单预填",
        )
        f_tid, f_aid, f_aname = await resolve_tab_for_plan(ctx, pseudo_fill)
        if not f_tid or not f_aid:
            return False, []
        resolved_fill = (f_tid, f_aid, f_aname or ft.app_hint)

    resolved_tab_tuples = [(tid, aid, aname) for _, tid, aid, aname in resolved_plans]

    # Phase 2A-2 (Phase 3): Resolve target assistants, enforce governance blockers (Fail-Closed),
    # and validate full cross-system egress intersection BEFORE any probe/nav/collect/resume.
    # Running this before Phase 2B-0 also prevents TOCTOU drift on resumed tickets!
    tab_resolutions: dict[str, TargetTabAssistantResolution] = {}
    turn_model_binding: ModelEgressBinding | None = None
    if ctx.resolve_tab_assistant is not None or ctx.validate_turn_egress is not None:
        tab_urls: dict[str, str] = {}
        if ctx.context_tab_id and ctx.page_snapshot.get("url"):
            tab_urls[ctx.context_tab_id] = str(ctx.page_snapshot.get("url") or "")
        for item in ctx.authorized_open_tabs:
            if item.get("tab_id") and item.get("url"):
                tab_urls[item["tab_id"]] = item["url"]

        egress_participants: list[AppEgressParticipant] = []
        participating_tabs: list[tuple[str, str, str]] = []
        if ctx.context_tab_id:
            participating_tabs.append((ctx.context_tab_id, ctx.app_id, ctx.app_name))
        participating_tabs.extend(resolved_tab_tuples)
        if resolved_fill is not None:
            participating_tabs.append(resolved_fill)

        seen_ptabs: set[tuple[str, str]] = set()
        for p_tid, p_aid, p_aname in participating_tabs:
            if (p_tid, p_aid) in seen_ptabs:
                continue
            seen_ptabs.add((p_tid, p_aid))
            if ctx.resolve_tab_assistant is not None:
                try:
                    res = ctx.resolve_tab_assistant(p_aid, p_aname, p_tid, tab_urls.get(p_tid, ""))
                    raise_if_resolution_blocked(res, app_name=p_aname)
                except WorkbenchError as blk_exc:
                    ctx.stop_plan(
                        "policyBlocked",
                        blk_exc.message,
                        stage="preflight",
                        exc=blk_exc,
                        recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
                    )
                    return False, []
                tab_resolutions[p_tid] = res
                egress_participants.append(res.egress_participant)

        if ctx.validate_turn_egress is not None and egress_participants:
            try:
                turn_model_binding = ctx.validate_turn_egress(egress_participants)
            except WorkbenchError as eg_exc:
                ctx.stop_plan(
                    "policyBlocked",
                    eg_exc.message,
                    stage="preflight",
                    exc=eg_exc,
                    recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
                )
                return False, []
            collector.active_egress_envelope = turn_model_binding.envelope
            collector.vision_egress_allowed = turn_model_binding.vision_allowed
            diag_eg = turn_model_binding.envelope.to_diag_fields()
            logger.info(
                "[workbench.diag] session=%s turn=%s stage=egress participants=%s allow_external=%s "
                "max_zone=%s model_zone=%s vision_allowed=%s restricting=%s",
                ctx.wb_session_id,
                ctx.turn_id,
                diag_eg["participants"],
                diag_eg["allow_external"],
                diag_eg["max_zone"],
                turn_model_binding.model_zone,
                str(turn_model_binding.vision_allowed).lower(),
                diag_eg["restricting"],
            )

    # Phase 2B-0: Re-verify & hydrate completed steps from a valid CrossTabResumeTicket (if any).
    collected_catalog: list[dict[str, Any]] = []
    slots = [
        collector.collections.plan(tid, aid or "temporary", item.alias)
        for item, tid, aid, _ in resolved_plans
    ]
    collector.evidence.planned_inputs = slots
    completed_steps: list[CompletedTabStep] = []
    reused_step_indices: set[int] = set()
    resumed_ticket = ctx.resumed_ticket
    if resumed_ticket is not None and resumed_ticket.completed_steps:
        verified_reused: list[tuple[CompletedTabStep, dict[str, Any]]] = []
        resume_valid = True
        for step in resumed_ticket.completed_steps:
            if not (0 <= step.step_index < len(resolved_plans)):
                resume_valid = False
                break
            expected_plan, _exp_tid, exp_aid, _exp_name = resolved_plans[step.step_index]
            if expected_plan.alias != step.alias or exp_aid != step.app_id:
                resume_valid = False
                break
            # Re-verify live authorization for the reused source app.
            live_origins = (
                ctx.authorized_open_origins.get(step.app_id)
                or ctx.read_targets.get(step.app_id)
                or ctx.open_app_targets.get(step.app_id)
                or []
            )
            if not live_origins:
                ctx.stop_plan(
                    "tabUnavailable",
                    step.app_name or step.app_id,
                    stage="preflight",
                    recovery={"action": "edit_prompt", "original_prompt": ctx.user_prompt},
                )
                return False, []
            try:
                stored_meta, _ = await asyncio.to_thread(
                    load_dataset, collector.session_dir, step.dataset_id,
                )
            except WorkbenchError:
                resume_valid = False
                break
            if (
                stored_meta.get("records_sha256") != step.records_sha256
                or stored_meta.get("source_app_id") != step.app_id
            ):
                resume_valid = False
                break
            verified_reused.append((step, stored_meta))
        if resume_valid and verified_reused:
            for step, stored_meta in verified_reused:
                reused_step_indices.add(step.step_index)
                completed_steps.append(step)
                collector.evidence.sources[step.dataset_id] = stored_meta
                collector.collections.bind(slots[step.step_index], [stored_meta])
                collector.evidence.app_names[step.app_id] = step.app_name[:80]
                if step.column_labels:
                    collector.field_labels.update({
                        k: v for k, v in step.column_labels.items() if k not in collector.field_labels
                    })
                    collector.evidence.field_labels.update({
                        k: v for k, v in step.column_labels.items() if k not in collector.evidence.field_labels
                    })
                collected_catalog.append({
                    "alias": step.alias,
                    "dataset_id": step.dataset_id,
                    "app_id": step.app_id,
                    "app_name": step.app_name,
                    **({"menu_path": list(step.menu_path)} if step.menu_path else {}),
                    "source_kind": step.source_kind,
                    "total_records": step.total_records,
                    "columns": list(step.columns)[:40],
                    **({"column_labels": dict(step.column_labels)} if step.column_labels else {}),
                    "coverage_status": step.coverage_status,
                    "captured_at": step.captured_at,
                })

    # Phase 2B: Execute serial navigation, 3-tier source selection, and pure collection.
    total_plans = len(resolved_plans)
    chosen_nav = ctx.chosen_nav_choice
    chosen_nav_plan_idx: int | None = None
    if chosen_nav is not None:
        nav_target_tid = chosen_nav.target_tab_id or ctx.context_tab_id
        same_tab_indices = [
            i for i, (_p, t_id, _a, _n) in enumerate(resolved_plans, 1)
            if t_id == nav_target_tid and (i - 1) not in reused_step_indices
        ]
        if len(same_tab_indices) == 1:
            chosen_nav_plan_idx = same_tab_indices[0]
        elif same_tab_indices:
            req_path = tuple(getattr(chosen_nav, "requested_menu_path", ()) or ())
            exact_idx = next(
                (i for i in same_tab_indices if tuple(resolved_plans[i - 1][0].menu_path) == req_path),
                None,
            )
            chosen_nav_plan_idx = exact_idx if exact_idx is not None else same_tab_indices[0]

    for idx, (plan_item, tid, tab_aid, display_name) in enumerate(resolved_plans, 1):
        step_idx = idx - 1
        if step_idx in reused_step_indices:
            ctx.stage_tracker.finish(
                "done",
                f"复用已采集「{display_name}」（{plan_item.alias}）",
            )
            continue
        step_resolution = tab_resolutions.get(tid)
        # Phase 3: Check 3-tier execution ladder (Forced Check -> L0 -> L1 -> L2) before generic L1.
        if step_resolution is not None and ctx.execute_tab_delegation is not None:
            has_own_flow = bool(
                ctx.has_own_embedded_flow(step_resolution, plan_item)
                if ctx.has_own_embedded_flow is not None
                else False
            )
            has_saved_recipe = False
            if step_resolution.selection != "forced":
                try:
                    pre_recipe_store = ObservedRecipeStore(
                        ctx.workspace_root, owner_key=ctx.owner_key, app_id=tab_aid,
                    )
                    for rec in await asyncio.to_thread(pre_recipe_store.list_recipes):
                        if not plan_item.menu_path or not rec.menu_path or rec.menu_path[-1] == plan_item.menu_path[-1]:
                            has_saved_recipe = True
                            break
                except Exception:
                    has_saved_recipe = False
            # Forced official specialists never bypass to external recipes; non-forced prefer L0 recipes when available.
            tier_probe = decide_tab_execution_tier(
                step_resolution,
                has_matching_own_embedded_flow=has_own_flow,
                has_matching_observed_recipe=has_saved_recipe,
                requires_domain_interaction=False,
            )
            if tier_probe == "L2":
                ctx.stage_tracker.start(
                    "collecting",
                    f"委派「{display_name}」专用助理：{step_resolution.assistant_name}",
                    plan_item.goal_hint[:100],
                )
                try:
                    dlg_receipt, dlg_datasets = await ctx.execute_tab_delegation(
                        plan_item,
                        tid,
                        step_resolution,
                        turn_model_binding,
                    )
                except WorkbenchError as dlg_exc:
                    ctx.stop_plan(
                        "sourceMissing",
                        f"「{display_name}」专用助理执行失败（{dlg_exc.code}）：{dlg_exc.message}",
                        stage="collecting",
                        exc=dlg_exc,
                        recovery={"action": "retry", "original_prompt": ctx.user_prompt},
                    )
                    return False, collected_catalog
                if dlg_receipt.status == "paused_for_user" and dlg_receipt.pause_context is not None:
                    pctx = dlg_receipt.pause_context
                    if isinstance(pctx.recovery_payload, dict) and pctx.recovery_payload:
                        pause_rec: dict[str, Any] = dict(pctx.recovery_payload)
                        pause_rec.setdefault("original_prompt", ctx.user_prompt)
                        pause_rec.setdefault("target_tab_id", tid)
                        pause_rec.setdefault("target_app_name", display_name)
                    else:
                        pause_rec = {
                            "action": (
                                "choose_menu"
                                if pctx.pause_kind == "nav_choice"
                                else "continue_on_current_page"
                            ),
                            "original_prompt": ctx.user_prompt,
                            "target_tab_id": tid,
                            "target_app_name": display_name,
                            **({"nav_token": pctx.nav_token} if pctx.nav_token else {}),
                            **(
                                {"target_menu": list(pctx.suggested_menu_path)}
                                if pctx.suggested_menu_path
                                else {}
                            ),
                        }
                    if completed_steps and ctx.resume_store is not None and ctx.intent_dump is not None:
                        ticket_id = ctx.resume_store.issue(
                            session_id=ctx.wb_session_id,
                            owner_key=ctx.owner_key,
                            exec_mode=ctx.exec_mode,
                            original_prompt=ctx.user_prompt,
                            intent_dump=ctx.intent_dump,
                            resolved_tabs=resolved_tab_tuples,
                            completed_steps=list(completed_steps),
                            waiting_step=WaitingTabStep(
                                step_index=step_idx,
                                alias=plan_item.alias,
                                tab_id=tid,
                                app_id=tab_aid,
                                app_name=display_name,
                                pause_kind=pctx.pause_kind,
                                nav_token=str(pause_rec.get("nav_token") or pctx.nav_token or "") or None,
                                delegate_binding_id=step_resolution.binding_id,
                                delegate_source=step_resolution.selected_source,
                                delegate_selection=step_resolution.selection,
                                policy_digest=step_resolution.policy_digest,
                            ),
                        )
                        pause_rec["resume_ticket_id"] = ticket_id
                    pause_stop_key = (
                        "confirmMenu"
                        if pause_rec.get("action") == "confirm_menu"
                        else ("chooseMenu" if pause_rec.get("action") == "choose_menu" else "navigationRequired")
                    )
                    ctx.stop_plan(
                        pause_stop_key,
                        pctx.reason or f"请在「{display_name}」完成页面确认后继续",
                        stage="navigating",
                        recovery=pause_rec,
                    )
                    return False, collected_catalog
                if dlg_datasets:
                    dlg_cat, dlg_done = register_delegate_datasets_into_hub(
                        receipt=dlg_receipt,
                        verified_datasets=dlg_datasets,
                        collector=collector,
                        step_index=step_idx,
                        alias=plan_item.alias,
                        menu_path=tuple(plan_item.menu_path),
                    )
                    collector.collections.bind(
                        slots[step_idx], [collector.evidence.sources[item["dataset_id"]] for item in dlg_cat],
                    )
                    collected_catalog.extend(dlg_cat)
                    completed_steps.extend(dlg_done)
                    total_dlg_rows = sum(int(item.get("total_records") or 0) for item in dlg_cat)
                    ctx.stage_tracker.finish(
                        "done",
                        f"专用助理「{step_resolution.assistant_name}」已采集「{display_name}」{total_dlg_rows} 条（{plan_item.alias}）",
                    )
                    continue
                if step_resolution.selection == "forced":
                    # Forced official specialist NEVER falls back to Hub generic L1!
                    ctx.stop_plan(
                        "sourceMissing",
                        f"「{display_name}」的强制专用助理「{step_resolution.assistant_name}」未采集到目标数据集。",
                        stage="collecting",
                        recovery={"action": "retry", "original_prompt": ctx.user_prompt},
                    )
                    return False, collected_catalog
                # Non-forced specialist completed without datasets: fall through to L1 only if allowed.
        ctx.stage_tracker.start(
            "collecting",
            f"采集第 {idx}/{total_plans} 个系统：{display_name}",
            plan_item.goal_hint[:100],
        )
        nav_start_seq = 0
        nav_meta_ms: dict[str, Any] = {}
        resolved_menu = list(plan_item.menu_path)
        manual_step_confirmed = bool(
            ctx.resume_on_current_page
            and resumed_ticket is not None
            and resumed_ticket.waiting_step.pause_kind == "manual_continue"
            and resumed_ticket.waiting_step.step_index == step_idx
            and resumed_ticket.waiting_step.tab_id == tid
        )
        nav_already_confirmed_on_tab = bool(
            manual_step_confirmed
            or (
                chosen_nav is not None
                and chosen_nav.already_open
                and chosen_nav_plan_idx == idx
            )
        )
        if nav_already_confirmed_on_tab:
            # User explicitly confirmed this tab is already on the target page: skip re-navigation.
            if chosen_nav is not None and not manual_step_confirmed:
                resolved_menu = list(chosen_nav.selected.full_menu_path) or resolved_menu
        elif plan_item.menu_path:
            def _attach_step_resume_ticket(rec: dict[str, Any], _sidx: int = step_idx, _alias: str = plan_item.alias, _tid: str = tid, _aid: str = tab_aid, _disp: str = display_name) -> None:
                if (
                    completed_steps
                    and ctx.resume_store is not None
                    and ctx.intent_dump is not None
                    and rec.get("action") in {"choose_menu", "confirm_menu", "continue_on_current_page"}
                ):
                    p_kind = "nav_choice" if rec.get("action") in {"choose_menu", "confirm_menu"} else "manual_continue"
                    ticket_id = ctx.resume_store.issue(
                        session_id=ctx.wb_session_id,
                        owner_key=ctx.owner_key,
                        exec_mode=ctx.exec_mode,
                        original_prompt=ctx.user_prompt,
                        intent_dump=ctx.intent_dump,
                        resolved_tabs=resolved_tab_tuples,
                        completed_steps=list(completed_steps),
                        waiting_step=WaitingTabStep(
                            step_index=_sidx,
                            alias=_alias,
                            tab_id=_tid,
                            app_id=_aid,
                            app_name=_disp,
                            pause_kind=p_kind,
                            nav_token=str(rec.get("nav_token") or "") or None,
                            delegate_binding_id=step_resolution.binding_id if step_resolution is not None else None,
                            delegate_source=step_resolution.selected_source if step_resolution is not None else None,
                            delegate_selection=step_resolution.selection if step_resolution is not None else None,
                            policy_digest=step_resolution.policy_digest if step_resolution is not None else None,
                        ),
                    )
                    rec["resume_ticket_id"] = ticket_id

            nav_ok_ms, nav_meta_ms, _ = await _call_nav_stage(
                ctx,
                NavigationTarget(
                    menu_path=list(plan_item.menu_path),
                    target_hint=plan_item.target_hint or plan_item.menu_path[-1],
                    tab_id=tid,
                    app_hint=plan_item.app_hint,
                ),
                target_tab_id=tid,
                target_app_id=tab_aid,
                allow_nav_override=(chosen_nav_plan_idx == idx),
                on_pause_recovery=_attach_step_resume_ticket,
            )
            if not nav_ok_ms:
                return False, collected_catalog
            nav_start_seq = int(nav_meta_ms.get("nav_start_seq") or 0)
            if isinstance(nav_meta_ms.get("resolved_menu_path"), list) and nav_meta_ms["resolved_menu_path"]:
                resolved_menu = [str(s) for s in nav_meta_ms["resolved_menu_path"] if s]
            ctx.stage_tracker.start(
                "collecting",
                f"采集第 {idx}/{total_plans} 个系统：{display_name}",
                "正在识别目标页数据源并采集",
            )

        if collector.check_runtime_access is not None:
            await collector.check_runtime_access()
        reader = PageReader(collector, tid)
        try:
            prof, tbls, tab_api_choices = await probe_single_tab(ctx, tid, reader=reader, nav_meta=nav_meta_ms, since_seq=nav_start_seq)
        except WorkbenchError as probe_wb_exc:
            ctx.stop_plan(
                "sourceMissing",
                f"「{display_name}」连接异常（{probe_wb_exc.code}）：{probe_wb_exc.message}",
                stage="collecting",
                exc=probe_wb_exc,
                recovery={"action": "retry", "original_prompt": ctx.user_prompt},
            )
            return False, collected_catalog
        except Exception as probe_exc:
            ctx.stop_plan(
                "sourceMissing",
                f"「{display_name}」页面读取失败",
                stage="collecting",
                exc=probe_exc,
                recovery={"action": "retry", "original_prompt": ctx.user_prompt},
            )
            return False, collected_catalog

        has_biz_api = target_ready(reader.last, tab_api_choices)
        is_spa_ms_nav = nav_start_seq > 0 and not bool(nav_meta_ms.get("doc_replaced"))
        if (
            not has_biz_api
            and (not tbls or is_spa_ms_nav)
            and plan_item.menu_path
            and not nav_already_confirmed_on_tab
        ):
            for _ in range(ctx.settle_max_retries):
                if ctx.settle_interval_s > 0:
                    await asyncio.sleep(ctx.settle_interval_s)
                if collector.check_runtime_access is not None:
                    await collector.check_runtime_access()
                try:
                    prof, tbls, tab_api_choices = await probe_single_tab(
                        ctx, tid, reader=reader, nav_meta=nav_meta_ms, since_seq=nav_start_seq,
                    )
                except WorkbenchError as retry_wb_exc:
                    ctx.stop_plan(
                        "sourceMissing",
                        f"「{display_name}」连接异常（{retry_wb_exc.code}）：{retry_wb_exc.message}",
                        stage="collecting",
                        exc=retry_wb_exc,
                        recovery={"action": "retry", "original_prompt": ctx.user_prompt},
                    )
                    return False, collected_catalog
                has_biz_api = target_ready(reader.last, tab_api_choices)
                if has_biz_api or (not is_spa_ms_nav and tbls):
                    break

        if not prof and not reader.legacy:
            ctx.stop_plan("readTimeout", stage="collecting")
            return False, collected_catalog
        tab_url = str(prof.get("url") or "")
        required_full = bool(ms_intent.full_scope or plan_item.full_scope)
        from .source_binding import project_sequences

        tab_api_choices = project_sequences(collector, tid, tab_api_choices, full=required_full)
        effective_plan = (
            plan_item.model_copy(update={"full_scope": True})
            if required_full and not plan_item.full_scope
            else plan_item
        )
        allow_all = bool(ctx.exec_mode == "guided_auto" and "fetch_paginated" in collector.runtime_permissions)
        # All three selectors must operate on the same host-authorized catalog.
        candidates = resolve_source_candidates(
            [{**api, "kind": "observed_api", "can_traverse": api.get("paginatable")}
             for api in tab_api_choices],
            required_full=required_full, allowed_permissions=collector.runtime_permissions, exec_mode=ctx.exec_mode,
        )
        eligible_ids = {api.get("reqId") for api in candidates["eligible"]}
        tab_api_choices = [api for api in tab_api_choices if api.get("reqId") in eligible_ids]
        if not tab_api_choices and not tbls and candidates["rejected"]:
            denied = any(item.get("reject_reason") == "PERMISSION_DENIED" for item in candidates["rejected"])
            collector.fail_collection("SOURCE_PERMISSION_DENIED" if denied else "SOURCE_MISSING", required_full=required_full)
            ctx.stop_plan("policyBlocked" if denied else "sourceMissing", "当前来源无法满足权限或采集范围要求。", stage="collecting")
            return False, collected_catalog
        chosen_source: BrowserRead | None = None

        # Tier 1 (L0, 0-LLM): match saved ObservedRecipe for this app (never let wide recipe widen scope)
        try:
            app_recipe_store = ObservedRecipeStore(
                ctx.workspace_root, owner_key=ctx.owner_key, app_id=tab_aid,
            )
            for rec in await asyncio.to_thread(app_recipe_store.list_recipes):
                if resolved_menu and rec.menu_path and rec.menu_path[-1] != resolved_menu[-1]:
                    continue
                m_api, _ = match_live_api_for_recipe(
                    rec, tab_api_choices, tid, current_page_url=tab_url,
                )
                if m_api is not None and not m_api.get("observed_page_ids"):
                    chosen_source = BrowserRead(
                        kind="api",
                        tab_id=tid,
                        req_id=str(m_api["reqId"]),
                        all_pages=bool(required_full and allow_all),
                        items_path=rec.items_path or (str(m_api.get("itemsPath") or "").strip() or None),
                        page_param=rec.page_param or None,
                    )
                    break
        except Exception:
            pass

        # Tier 2 (0-LLM): deterministic unique aligned/list API or sole JSP DOM table
        if chosen_source is None:
            chosen_source = try_select_tab_source_deterministically(
                effective_plan,
                tid,
                tab_api_choices,
                tbls,
                allow_all_pages=allow_all,
            )

        # Tier 3 (1-LLM): single lightweight select_tab_source call
        if chosen_source is None:
            tab_ctx = {
                "tab": tid,
                "url": tab_url,
                "apis": tab_api_choices,
                "tables": tbls,
                "page": str(prof.get("text_excerpt") or prof.get("textExcerpt") or "")[:1200],
            }
            sel = await select_tab_source(
                ctx.planner_model,
                effective_plan,
                tab_ctx,
                allow_all_pages=allow_all,
                diag_context=ctx.diag_ctx,
            )
            if isinstance(sel, str):
                ctx.stop_plan(
                    "sourceFieldUnresolved",
                    sel,
                    stage="collecting",
                    recovery={
                        "action": "continue_on_current_page",
                        "original_prompt": ctx.user_prompt,
                        "blocked_url": tab_url,
                    },
                )
                return False, collected_catalog
            chosen_source = sel

        if chosen_source.tab_id != tid or (chosen_source.kind == "api" and chosen_source.req_id not in eligible_ids):
            ctx.stop_plan("sourceMissing", "所选来源不在当前标签页的可用列表中。", stage="collecting")
            return False, collected_catalog
        # Shared scope & permission gate before any host bridge call (A-5)
        try:
            chosen_source = enforce_tab_source_scope(
                chosen_source,
                required_full=required_full,
                exec_mode=ctx.exec_mode,
                runtime_permissions=collector.runtime_permissions,
                authorized_tabs=collector.read_target_tabs,
            )
        except SourceContractError as scope_exc:
            collector.fail_collection(scope_exc.code, required_full=required_full)
            ctx.stop_plan(
                "policyBlocked" if scope_exc.code == "SOURCE_PERMISSION_DENIED" else "sourceMissing",
                f"「{display_name}」无法满足采集范围与权限要求：{scope_exc}",
                stage="collecting",
            )
            return False, collected_catalog

        # Pure host collection into immutable ds_*
        try:
            cap_res = await collect_browser_source(
                chosen_source,
                collector,
                tab_api_choices,
                slot=slots[step_idx],
                dataset_name=f"{display_name}（{plan_item.alias}）",
                source_app_name=display_name,
                source_menu_path=resolved_menu or None,
            )
        except WorkbenchError as cap_exc:
            ctx.stop_plan(
                "sourceMissing",
                f"「{display_name}」数据采集未完成：{cap_exc.message}",
                stage="collecting",
                exc=cap_exc,
            )
            return False, collected_catalog

        ds_id = cap_res["dataset_id"]
        ds_meta = collector.evidence.sources.get(ds_id) or {}
        cov = ds_meta.get("coverage") if isinstance(ds_meta.get("coverage"), dict) else {}
        col_labels = (
            extract_column_labels(tab_api_choices, selected_req_id=chosen_source.req_id)
            if chosen_source.kind == "api"
            else {}
        )
        if col_labels:
            collector.field_labels.update({k: v for k, v in col_labels.items() if k not in collector.field_labels})
            collector.evidence.field_labels.update({k: v for k, v in col_labels.items() if k not in collector.evidence.field_labels})
        collected_catalog.append({
            "alias": plan_item.alias,
            "dataset_id": ds_id,
            "app_id": tab_aid,
            "app_name": display_name,
            **({"menu_path": resolved_menu} if resolved_menu else {}),
            "source_kind": ds_meta.get("source_kind"),
            "total_records": int(ds_meta.get("total_records") or 0),
            "columns": list(ds_meta.get("columns") or [])[:40],
            **({"column_labels": col_labels} if col_labels else {}),
            "coverage_status": str(cov.get("status") or "unknown"),
            "captured_at": str(ds_meta.get("created_at") or ""),
        })
        completed_steps.append(CompletedTabStep(
            step_index=step_idx,
            alias=plan_item.alias,
            tab_id=tid,
            app_id=tab_aid,
            app_name=display_name,
            menu_path=tuple(resolved_menu),
            dataset_id=ds_id,
            records_sha256=str(ds_meta.get("records_sha256") or ""),
            source_kind=str(ds_meta.get("source_kind") or ""),
            total_records=int(ds_meta.get("total_records") or 0),
            columns=tuple(str(c) for c in (ds_meta.get("columns") or [])[:40]),
            column_labels=dict(col_labels),
            coverage_status=str(cov.get("status") or "unknown"),
            captured_at=str(ds_meta.get("created_at") or ""),
        ))
        ctx.stage_tracker.finish(
            "done",
            f"已采集「{display_name}」{int(ds_meta.get('total_records') or 0)} 条（{plan_item.alias}）",
        )

    # Phase 2C: If multi_source also carries a cross-tab fill_target, navigate & Electron-inspect it.
    if ms_intent.fill_target is not None:
        if resolved_fill and _purchase_reconciliation(ctx.user_prompt):
            ok = await _prepare_purchase_review(
                ctx, ms_intent.fill_target, completed_steps, resolved_tab_tuples, resolved_fill,
            )
            return ok, collected_catalog
        fill_ok, _inspected_form = await prepare_fill_target(
            ctx,
            ms_intent.fill_target,
            resolved_fill=resolved_fill,
            completed_steps=completed_steps,
            resolved_tabs=resolved_tab_tuples,
        )
        if not fill_ok:
            return False, collected_catalog
    return True, collected_catalog
