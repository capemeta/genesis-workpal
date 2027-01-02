# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bridge between ``runtime_bridge`` and the navigation engine (design I-04/I-05).

The thin dispatch shell stays in ``runtime_bridge._run_guided_navigation``; this
module owns tool events, the browser lock, budgets and the interim model repair wiring.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from jiuwenswarm.genesis_workbench.navigation.ask import NavTokenStore
from jiuwenswarm.genesis_workbench.navigation.config import llm_repair_enabled
from jiuwenswarm.genesis_workbench.navigation.engine import NavigationEngine
from jiuwenswarm.genesis_workbench.navigation.memory import NavFingerprint, NavMemoryStore
from jiuwenswarm.genesis_workbench.navigation.models import NavResult
from jiuwenswarm.genesis_workbench.navigation.primitives import BrowserPrimitives
from jiuwenswarm.genesis_workbench.page_observation import PageReader
from jiuwenswarm.genesis_workbench.navigation.strategies.llm import LlmStrategy
from jiuwenswarm.genesis_workbench.navigation.strategies.vision import VisionCaller, VisionStrategy

if TYPE_CHECKING:
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

NavCall = Callable[[str, str, dict[str, Any]], Awaitable[tuple[bool, dict[str, Any]]]]

_EXACT_BUDGET_S = 30.0
_LLM_REPAIR_BUDGET_S = 45.0
_SAFE_REASON_RE = re.compile(r"[A-Za-z0-9_.-]{1,48}")


def _parse_payload(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        try:
            parsed = json.loads(text[start:end + 1])
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _preview(ok: bool, parsed: dict[str, Any]) -> str:
    if ok:
        return "已完成"
    err_code = str(parsed.get("error") or "未命中目标")
    err_reason = str(parsed.get("reason") or "").strip()
    safe_reason = err_reason if _SAFE_REASON_RE.fullmatch(err_reason) else ""
    return f"{err_code} ({safe_reason})" if safe_reason else err_code


def _mark_unverified(collector: "WorkbenchTurnEventCollector", tab_id: str) -> None:
    collector.evidence.pending_operations[f"nav_{uuid.uuid4().hex[:6]}"] = ("workbench_nav_act", tab_id)


def _make_caller(
    collector: "WorkbenchTurnEventCollector",
    *,
    deadline: float,
    emit_events: bool,
    tab_id: str | None = None,
) -> NavCall:
    use_secondary = bool(tab_id and tab_id != collector.context_tab_id)
    eff_tab_id = str(tab_id or collector.context_tab_id or "").strip()
    read_primary = collector.read_registered_browser
    read_secondary = collector.read_secondary_browser

    async def call(tool_name: str, label: str, args: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        if deadline - time.monotonic() <= 0:
            return False, {"error": "NAVIGATION_BUDGET_EXCEEDED"}
        if collector.check_runtime_access is not None:
            await collector.check_runtime_access()
        span_id = f"nav_tool_{uuid.uuid4().hex[:8]}"
        started = time.monotonic()
        if emit_events:
            collector.emit_event(
                "tool.start",
                {
                    "span_id": span_id,
                    "tool_name": tool_name,
                    "kind": "browser",
                    "label": label,
                    "page_activity": True,
                    **({"tab_id": eff_tab_id} if eff_tab_id else {}),
                },
            )
        ok = False
        parsed: dict[str, Any] = {}
        attempted = False
        try:
            async with collector.browser_read_lock:
                timeout_s = max(2.0, min(14.0, deadline - time.monotonic()))
                if tool_name == "workbench_list_apis" and not args:
                    baseline = await asyncio.wait_for(PageReader(collector, eff_tab_id).baseline(), timeout=timeout_s)
                    if baseline is not None:
                        ok = True
                        return True, {"seq": baseline.seq, "baseline": baseline}
                if use_secondary:
                    if read_secondary is None or tab_id is None:
                        parsed = {"error": "BROWSER_UNAVAILABLE"}
                        return False, parsed
                    target_app_id = collector.read_target_tabs.get(tab_id, "")
                    if not collector.origins_for_tab(target_app_id, tab_id):
                        parsed = {"error": "TARGET_NOT_AUTHORIZED"}
                        return False, parsed
                    attempted = True
                    sec = await asyncio.wait_for(read_secondary(tab_id, tool_name, args), timeout=timeout_s)
                    if sec is None:
                        parsed = {"error": "BROWSER_UNAVAILABLE"}
                        return False, parsed
                    raw_ok, raw_text = sec
                else:
                    assert read_primary is not None  # checked by the public entry points
                    attempted = True
                    raw_ok, raw_text = await asyncio.wait_for(read_primary(tool_name, args), timeout=timeout_s)
            parsed = _parse_payload(raw_text)
            ok = bool(raw_ok and not parsed.get("error") and parsed.get("ok") is not False)
            return ok, parsed
        except TimeoutError:
            parsed = {"error": "NAVIGATION_TIMEOUT"}
            if not attempted:
                parsed["dispatched"] = False
            return False, parsed
        except (asyncio.CancelledError, Exception):
            if tool_name == "workbench_nav_verify" or (attempted and tool_name == "workbench_nav_act"):
                _mark_unverified(collector, eff_tab_id)
            raise
        finally:
            if emit_events:
                collector.emit_event(
                    "tool.end",
                    {
                        "span_id": span_id,
                        "tool_name": tool_name,
                        "kind": "browser",
                        "label": label,
                        "status": "done" if ok else "error",
                        "duration_ms": max(0, int((time.monotonic() - started) * 1000)),
                        "result_preview": _preview(ok, parsed),
                        **({"tab_id": eff_tab_id} if eff_tab_id else {}),
                    },
                )

    return call


async def run_guided_navigation(
    collector: "WorkbenchTurnEventCollector",
    menu_path: list[str],
    *,
    mode: str = "interactive",
    planner_model: Any = None,
    prompt: str = "",
    diag_context: dict[str, str] | None = None,
    tab_id: str | None = None,
    session_decisions: NavTokenStore | None = None,
    authorized_override: bool = False,
    memory: NavMemoryStore | None = None,
    origin: str = "",
    expected_fingerprint: NavFingerprint | None = None,
    vision_caller: VisionCaller | None = None,
) -> NavResult:
    """Run the navigation engine with the same preflight checks as the caller contract."""
    use_secondary = bool(tab_id and tab_id != collector.context_tab_id)
    if (use_secondary and collector.read_secondary_browser is None) or (
        not use_secondary and collector.read_registered_browser is None
    ):
        if not collector.allowed_origins:
            return NavResult(False, "catalogUnavailable", {"error": "CATALOG_UNAVAILABLE"})
        return NavResult(False, "browserUnavailable", {"error": "BROWSER_UNAVAILABLE"})
    if "navigate" not in collector.runtime_permissions:
        return NavResult(False, "navigationRequired", {"error": "NAVIGATE_PERMISSION_MISSING"})

    eff_tab_id = str(tab_id or collector.context_tab_id or "").strip()
    eff_diag_context: dict[str, str] | None = (
        {**(diag_context or {}), **({"tab": eff_tab_id} if eff_tab_id else {})}
        if (diag_context is not None or eff_tab_id)
        else None
    )

    llm_strategy: LlmStrategy | None = None
    if mode != "unattended" and not authorized_override and planner_model is not None and llm_repair_enabled():
        async def _propose_candidate(payload: dict[str, Any]) -> dict[str, Any] | None:
            from jiuwenswarm.genesis_workbench.task_planning import repair_navigation_path

            return await repair_navigation_path(
                planner_model,
                payload,
                diag_context=eff_diag_context,
            )

        llm_strategy = LlmStrategy(_propose_candidate, diag_context=eff_diag_context)

    vision_strategy: VisionStrategy | None = None
    if mode != "unattended" and not authorized_override and getattr(collector, "vision_egress_allowed", True):
        vision_strategy = VisionStrategy(vision_caller=vision_caller, diag_context=eff_diag_context)

    budget_s = _LLM_REPAIR_BUDGET_S if llm_strategy is not None else _EXACT_BUDGET_S
    deadline = time.monotonic() + budget_s
    primitives = BrowserPrimitives(_make_caller(collector, deadline=deadline, emit_events=True, tab_id=tab_id))
    engine = NavigationEngine(
        primitives,
        mode=mode,
        llm_strategy=llm_strategy,
        vision_strategy=vision_strategy,
        prompt=prompt,
        diag_context=eff_diag_context,
        budget_s=budget_s,
        session_decisions=session_decisions,
        authorized_override=authorized_override,
        memory=memory,
        origin=origin,
        tab_id=eff_tab_id or None,
        expected_fingerprint=expected_fingerprint,
    )
    result = await engine.navigate(list(menu_path))
    if result.ok or result.reason == "confirmMenu":
        if result.meta.get("via_click") is True:
            collector.evidence.navigation_via_spa_click = True
    elif result.meta.get("unsafe_effect") is True or result.meta.get("dispatch_unverified") is True:
        _mark_unverified(collector, eff_tab_id)
    return result
