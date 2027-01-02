# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded intra-turn LRU secondary browser pool for Genesis Workbench (Phase 1 / I-01).

Replaces the single-slot ``_WorkbenchBrowserRouter.secondary`` with a deterministic
LRU pool supporting lazy secondary connections, config-drift rebuilds, fault slot
eviction, idle timeout safeguards, and explicit lock separation so callers that
already hold ``collector.browser_read_lock`` never deadlock on non-reentrant locks.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
import json
import logging
import os
import time
from typing import Any, Awaitable, Callable, Mapping

from anyio import CancelScope
from openjiuwen.core.foundation.tool import McpToolResult
from openjiuwen.core.foundation.tool.mcp.base import NO_TIMEOUT

from jiuwenswarm.genesis_workbench.dom_resume import DOM_COLLECTION_TIMEOUT_S, MISMATCH, PAGER, ResumeArgs
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.page_observation import (
    LIST, PROFILE, PRIVATE_FIELDS, ObservationArgs, ObservationChannel,
)

logger = logging.getLogger(__name__)


async def invoke_pager(client: Any, invoke: Callable, args: dict) -> Any:
    """A cancelled SDK response may leave the host clicking. Close only this tab's transport."""
    try:
        return await invoke(args, timeout=DOM_COLLECTION_TIMEOUT_S)
    except (asyncio.CancelledError, Exception):
        with CancelScope(shield=True):
            try:
                await client.disconnect(timeout=5)
            except Exception:
                logger.warning("[workbench_runtime] Pagination disconnect failed", exc_info=True)
        raise


# These controls require an operation-bound session, never a generic browser call.
PRIVATE_RELOAD_TOOLS = frozenset({
    "workbench_auth_handoff",
    "workbench_prepare_reload",
    "workbench_reload_current_page",
    "workbench_close_reload",
})

_DEFAULT_MAX_SECONDARY_TABS = 2
_MIN_SECONDARY_TABS = 1
_MAX_SECONDARY_TABS = 4

_DEFAULT_IDLE_TTL_S = 120.0
_MIN_IDLE_TTL_S = 30.0
_MAX_IDLE_TTL_S = 600.0

_DISCONNECT_TIMEOUT_S = 5.0

_TAB_CLOSED_MARKERS = (
    "tab_closed",
    "target closed",
    "target page, context or browser has been closed",
    "target not found",
    "session closed",
    "not connected",
    "broken pipe",
    "epipe",
    "eof",
)


def parse_max_secondary_tabs(raw: str | None = None) -> int:
    """Resolve max secondary browser slots from env, clamped to [1, 4]."""
    value = raw if raw is not None else os.environ.get("WORKPAL_MAX_SECONDARY_TABS", "")
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return _DEFAULT_MAX_SECONDARY_TABS
    return max(_MIN_SECONDARY_TABS, min(_MAX_SECONDARY_TABS, parsed))


def parse_secondary_idle_ttl_s(raw: str | None = None) -> float:
    """Resolve long-turn secondary slot idle TTL in seconds, clamped to [30, 600]."""
    value = raw if raw is not None else os.environ.get("WORKPAL_SECONDARY_IDLE_TTL_S", "")
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return _DEFAULT_IDLE_TTL_S
    if parsed != parsed:  # NaN guard
        return _DEFAULT_IDLE_TTL_S
    return max(_MIN_IDLE_TTL_S, min(_MAX_IDLE_TTL_S, parsed))


def _compute_config_digest(
    tab_id: str,
    app_id: str,
    exec_mode: str,
    origins: list[str],
    config: Any,
) -> str:
    """Compute a stable digest covering tab identity, permissions, origins, and MCP config."""
    env_raw = getattr(config, "env", None)
    env_items = sorted((str(k), str(v)) for k, v in env_raw.items()) if isinstance(env_raw, Mapping) else []
    args_raw = getattr(config, "args", None)
    args_list = [str(item) for item in args_raw] if isinstance(args_raw, (list, tuple)) else []
    payload = {
        "tab_id": tab_id,
        "app_id": app_id,
        "exec_mode": exec_mode,
        "origins": sorted(str(o) for o in origins),
        "server_name": str(getattr(config, "server_name", "") or ""),
        "command": str(getattr(config, "command", "") or ""),
        "args": args_list,
        "env": env_items,
        "params": getattr(config, "params", None) if isinstance(getattr(config, "params", None), dict) else None,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return sha256(encoded).hexdigest()


def _extract_error_text(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, McpToolResult):
        parts = [str(raw.error or "")]
        if isinstance(raw.data, dict):
            parts.append(str(raw.data.get("result") or ""))
            parts.append(str(raw.data.get("error") or ""))
        return " ".join(p for p in parts if p)
    return str(raw or "")


def classify_slot_error(raw: Any = "", exc: BaseException | None = None) -> str | None:
    """Classify fatal slot-level browser errors that require immediate eviction."""
    if exc is not None:
        if isinstance(exc, (BrokenPipeError, EOFError, ConnectionError, OSError)):
            return "TAB_CLOSED"
        exc_text = str(exc).lower()
        if any(marker in exc_text for marker in _TAB_CLOSED_MARKERS):
            return "TAB_CLOSED"
    text = _extract_error_text(raw)
    if not text:
        return None
    upper = text.upper()
    if "WORKBENCH_IDENTITY_CHANGED" in upper or "IDENTITY_CHANGED" in upper:
        return "IDENTITY_CHANGED"
    if "WORKBENCH_PAGE_OUTSIDE_SCOPE" in upper or "TARGET_ORIGIN_CHANGED" in upper:
        return "TARGET_ORIGIN_CHANGED"
    lower = text.lower()
    if any(marker in lower for marker in _TAB_CLOSED_MARKERS):
        return "TAB_CLOSED"
    # Also inspect structured JSON payload error field if present.
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        err_code = str(parsed.get("error") or parsed.get("code") or "").strip().upper()
        if err_code in {"WORKBENCH_IDENTITY_CHANGED", "IDENTITY_CHANGED"}:
            return "IDENTITY_CHANGED"
        if err_code in {"WORKBENCH_PAGE_OUTSIDE_SCOPE", "TARGET_ORIGIN_CHANGED"}:
            return "TARGET_ORIGIN_CHANGED"
        if err_code in {"TAB_CLOSED", "TARGET_CLOSED", "TARGET_NOT_FOUND"}:
            return "TAB_CLOSED"
    return None


def _error_json(code: str, message: str) -> str:
    return json.dumps({"ok": False, "error": code, "message": message}, ensure_ascii=False)


class _PoolAcquireError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class BrowserPoolSlot:
    """One live secondary tab MCP client managed by ``WorkbenchBrowserPool``."""

    tab_id: str
    app_id: str
    config_digest: str
    client: Any
    config: Any
    created_at: float
    last_used_at: float
    calls: int = 0


def _default_client_factory(config: Any) -> Any:
    from openjiuwen.harness.tools.browser_move.clients import BrowserMoveStdioClient

    return BrowserMoveStdioClient(config)


class LazyPrimaryBrowserClient:
    """Defer primary-tab BrowserMoveStdioClient connection until a tool actually targets the primary tab."""

    def __init__(
        self,
        config: Any,
        *,
        client_factory: Callable[[Any], Any] | None = None,
        connect_timeout_s: float = 30.0,
        on_connect_progress: Callable[[str], None] | None = None,
    ) -> None:
        self._config = config
        self._client_factory = client_factory or _default_client_factory
        self._connect_timeout_s = float(connect_timeout_s)
        self._on_connect_progress = on_connect_progress
        self._client: Any = None
        self._connected: bool = False

    @property
    def is_connected(self) -> bool:
        return self._connected and self._client is not None

    async def ensure_connected(self) -> Any:
        if self._connected and self._client is not None:
            return self._client
        if callable(self._on_connect_progress):
            try:
                self._on_connect_progress("正在连接当前应用页签")
            except Exception:
                pass
        client = self._client_factory(self._config)
        connected = False
        try:
            connected = bool(await client.connect(timeout=self._connect_timeout_s))
        except Exception as exc:
            raise WorkbenchError(
                503,
                "WORKBENCH_BROWSER_START_FAILED",
                "工作台浏览器连接未能就绪。请确认目标页仍打开后重试。",
            ) from exc
        finally:
            if not connected:
                with CancelScope(shield=True):
                    try:
                        await client.disconnect(timeout=_DISCONNECT_TIMEOUT_S)
                    except Exception:
                        pass
        if not connected:
            raise WorkbenchError(
                503,
                "WORKBENCH_BROWSER_START_FAILED",
                "工作台浏览器连接未能就绪。请确认目标页仍打开后重试。",
            )
        self._client = client
        self._connected = True
        return client

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        timeout: float = NO_TIMEOUT,
    ) -> Any:
        client = await self.ensure_connected()
        return await client.call_tool(tool_name, arguments, timeout=timeout)

    async def disconnect(self, *, timeout: float = _DISCONNECT_TIMEOUT_S) -> None:
        client = self._client
        self._client = None
        self._connected = False
        if client is not None:
            with CancelScope(shield=True):
                try:
                    await client.disconnect(timeout=timeout)
                except Exception:
                    logger.warning("[workbench_pool] Lazy primary browser disconnect failed", exc_info=True)


class WorkbenchBrowserPool:
    """Route primary and secondary browser tools with bounded intra-turn LRU reuse.

    Lock contract (I-P1-2):
    - ``call_tool()`` acquires ``collector.browser_read_lock`` (MCP / DeepAgent path).
    - ``read_tab_unlocked()`` requires the caller to ALREADY hold ``collector.browser_read_lock``
      (host navigation / dataset capture / recipe replay path) and never re-acquires the lock.
    """

    def __init__(
        self,
        primary: Any,
        collector: Any,
        build_config: Callable[[str, str, list[str]], Any],
        *,
        read_client_fn: Callable[[Any, str, dict[str, Any]], Awaitable[tuple[bool, str]]] | None = None,
        client_factory: Callable[[Any], Any] | None = None,
        browser_step_permissions: Mapping[str, str] | None = None,
        connect_timeout_s: float = 15.0,
        max_secondary_tabs: int | None = None,
        idle_ttl_s: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        diag_context: Callable[[], dict[str, str]] | None = None,
    ) -> None:
        self.primary = primary
        self.collector = collector
        self.build_config = build_config
        self._read_client_fn = read_client_fn
        self._client_factory = client_factory or _default_client_factory
        self._browser_step_permissions = dict(browser_step_permissions or {})
        self._connect_timeout_s = float(connect_timeout_s)
        self.max_secondary_tabs = (
            max(_MIN_SECONDARY_TABS, min(_MAX_SECONDARY_TABS, int(max_secondary_tabs)))
            if max_secondary_tabs is not None
            else parse_max_secondary_tabs()
        )
        self.idle_ttl_s = (
            max(_MIN_IDLE_TTL_S, min(_MAX_IDLE_TTL_S, float(idle_ttl_s)))
            if idle_ttl_s is not None
            else parse_secondary_idle_ttl_s()
        )
        self._clock = clock
        self._diag_context = diag_context
        self._slots: OrderedDict[str, BrowserPoolSlot] = OrderedDict()
        self._last_tool_result_digest: dict[tuple[str, str, str], str] = {}
        self._blocked_loop_reason: dict[str, str] = {}
        self._prewarm_tasks: dict[str, asyncio.Task[None]] = {}
        self._pool_generation: int = 0
        self.observations = ObservationChannel()

    @property
    def active_secondary_tab_ids(self) -> tuple[str, ...]:
        return tuple(self._slots.keys())

    @property
    def secondary(self) -> tuple[str, Any, Any] | None:
        """Read-only compatibility view of the most recently used secondary slot."""
        if not self._slots:
            return None
        slot = next(reversed(self._slots.values()))
        return (slot.tab_id, slot.config, slot.client)

    def _log_diag(self, action: str, *, tab_id: str = "-", reason: str = "-", extra: str = "") -> None:
        ctx = self._diag_context() if self._diag_context is not None else {}
        logger.info(
            "[workbench.diag] session=%s turn=%s req=%s stage=browser_pool action=%s tab=%s reason=%s active=%d%s",
            ctx.get("session", "-"),
            ctx.get("turn", "-"),
            ctx.get("req", "-"),
            action,
            tab_id or "-",
            reason or "-",
            len(self._slots),
            f" {extra}" if extra else "",
        )

    @staticmethod
    def _error(code: str, message: str) -> McpToolResult:
        error = f"{code}: {message}"
        return McpToolResult(success=False, data={"result": error}, error=error)

    async def _disconnect_client(self, client: Any) -> None:
        self.observations.forget(client)
        with CancelScope(shield=True):
            try:
                await client.disconnect(timeout=_DISCONNECT_TIMEOUT_S)
            except Exception:
                logger.warning("[workbench_pool] Secondary browser disconnect failed", exc_info=True)

    async def evict_tab_unlocked(self, tab_id: str, *, reason: str = "") -> bool:
        """Remove and disconnect a single secondary slot (caller must hold browser_read_lock)."""
        slot = self._slots.pop(tab_id, None)
        getattr(self.collector, "source_observations", {}).pop(tab_id, None)
        if slot is None:
            return False
        self._log_diag("evict", tab_id=tab_id, reason=reason or "explicit")
        await self._disconnect_client(slot.client)
        return True

    async def evict_idle_unlocked(self) -> int:
        """Evict slots idle longer than ``idle_ttl_s`` (caller must hold browser_read_lock)."""
        now = self._clock()
        stale_ids = [
            tid for tid, slot in self._slots.items()
            if (now - slot.last_used_at) > self.idle_ttl_s
        ]
        evicted = 0
        for tid in stale_ids:
            if await self.evict_tab_unlocked(tid, reason="idle_ttl"):
                evicted += 1
        return evicted

    async def evict_idle(self) -> int:
        """Non-intrusive idle sweep; skips immediately if browser_read_lock is busy."""
        lock = self.collector.browser_read_lock
        if lock.locked():
            return 0
        async with lock:
            return await self.evict_idle_unlocked()

    async def close_all_secondary(self) -> None:
        """Cancel pending prewarms and disconnect every secondary browser slot safely."""
        self._pool_generation += 1
        pending = list(self._prewarm_tasks.values())
        self._prewarm_tasks.clear()
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            with CancelScope(shield=True):
                await asyncio.gather(*pending, return_exceptions=True)
        if not self._slots:
            return
        slots = list(self._slots.values())
        for tab in self._slots:
            getattr(self.collector, "source_observations", {}).pop(tab, None)
        self._slots.clear()
        self._log_diag("close_all", reason="turn_or_session_release", extra=f"closed={len(slots)}")
        for slot in slots:
            await self._disconnect_client(slot.client)

    def prewarm_tab(self, tab_id: str, app_id: str, origins: list[str]) -> asyncio.Task[None] | None:
        """Best-effort async pre-warm of a secondary tab MCP connection to overlap with LLM latency."""
        clean_tab = str(tab_id or "").strip()
        if not clean_tab or clean_tab == self.collector.context_tab_id or not origins:
            return None
        if clean_tab in self._slots:
            return None
        existing_task = self._prewarm_tasks.get(clean_tab)
        if existing_task is not None and not existing_task.done():
            return existing_task
        expected_gen = self._pool_generation

        async def _run() -> None:
            try:
                async with self.collector.browser_read_lock:
                    if self._pool_generation != expected_gen or clean_tab in self._slots:
                        return
                    if self.collector.check_runtime_access is not None:
                        await self.collector.check_runtime_access()
                    live_app = self.collector.read_target_tabs.get(clean_tab, app_id)
                    live_origins = self.collector.origins_for_tab(live_app, clean_tab)
                    if not live_origins:
                        return
                    await self._acquire_slot_unlocked(
                        clean_tab,
                        live_app,
                        list(live_origins),
                        reason="prewarm",
                    )
                    if self._pool_generation != expected_gen:
                        await self.evict_tab_unlocked(clean_tab, reason="closed_during_prewarm")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "[workbench_pool] Best-effort prewarm skipped for %s (%s)",
                    clean_tab,
                    type(exc).__name__,
                )

        task = asyncio.create_task(_run())
        self._prewarm_tasks[clean_tab] = task

        def _cleanup(done_task: asyncio.Task[None]) -> None:
            if self._prewarm_tasks.get(clean_tab) is done_task:
                self._prewarm_tasks.pop(clean_tab, None)

        task.add_done_callback(_cleanup)
        return task

    async def close_secondary(self) -> None:
        """Release the turn's capability cache before its primary transport is disconnected."""
        if self.primary is not None and not isinstance(self.primary, LazyPrimaryBrowserClient):
            self.observations.forget(self.primary)
        await self.close_all_secondary()

    async def _acquire_slot_unlocked(
        self,
        tab_id: str,
        app_id: str,
        origins: list[str],
        *,
        reason: str = "lazy_acquire",
    ) -> BrowserPoolSlot:
        """Return a healthy secondary slot for ``tab_id`` (caller must hold browser_read_lock)."""
        await self.evict_idle_unlocked()
        config = self.build_config(tab_id, app_id, origins)
        if config is None:
            raise _PoolAcquireError("WORKBENCH_BROWSER_UNAVAILABLE", "目标标签的浏览器连接不可用。")
        digest = _compute_config_digest(
            tab_id,
            app_id,
            str(getattr(self.collector, "exec_mode", "") or ""),
            origins,
            config,
        )
        existing = self._slots.get(tab_id)
        if existing is not None:
            if existing.config_digest == digest:
                existing.last_used_at = self._clock()
                self._slots.move_to_end(tab_id)
                return existing
            await self.evict_tab_unlocked(tab_id, reason="config_drift")

        while len(self._slots) >= self.max_secondary_tabs:
            oldest_tab_id = next(iter(self._slots))
            await self.evict_tab_unlocked(oldest_tab_id, reason="lru_evict")

        client = self._client_factory(config)
        connected = False
        try:
            connected = bool(await client.connect(timeout=self._connect_timeout_s))
        except Exception as exc:
            code = classify_slot_error(exc=exc) or "WORKBENCH_BROWSER_UNAVAILABLE"
            raise _PoolAcquireError(
                code,
                "目标标签已关闭或不可访问，请确认标签仍处于打开状态。" if code == "TAB_CLOSED"
                else "无法连接目标标签，请确认它仍然打开且空闲。",
            ) from exc
        finally:
            if not connected:
                await self._disconnect_client(client)

        if not connected:
            raise _PoolAcquireError("WORKBENCH_BROWSER_UNAVAILABLE", "无法连接目标标签，请确认它仍然打开且空闲。")

        now = self._clock()
        slot = BrowserPoolSlot(
            tab_id=tab_id,
            app_id=app_id,
            config_digest=digest,
            client=client,
            config=config,
            created_at=now,
            last_used_at=now,
        )
        self._slots[tab_id] = slot
        self._log_diag("connect", tab_id=tab_id, reason=reason)
        return slot

    async def _invoke_read_unlocked(
        self,
        client: Any,
        tool_name: str,
        args: dict[str, Any],
    ) -> tuple[bool, str]:
        if isinstance(args, ResumeArgs):
            if tool_name != PAGER:
                return False, json.dumps({"error": MISMATCH})
            cards = self.observations.cards(client)
            discover = cards is None
            if discover:
                cards = await client.list_tools(timeout=5)
            if not args.supported(cards):
                return False, json.dumps({"error": MISMATCH})
            if discover:
                self.observations.register(client, {card.name: card for card in cards})
            await args.verify()

            async def dispatch(payload: dict, *, timeout: float) -> Any:
                return await client.call_tool(PAGER, payload, timeout=timeout)

            try:
                result = await invoke_pager(client, dispatch, dict(args))
            except (asyncio.CancelledError, Exception):
                self.observations.forget(client)
                raise
            if type(result) is str:
                return True, result
            error = getattr(result, "error", None)
            if getattr(result, "success", None) is False and isinstance(error, str) and len(error) <= 512:
                return False, error
            return False, json.dumps({"error": MISMATCH})
        if isinstance(args, ObservationArgs):
            return await self.observations.call(client, tool_name, args)
        if PRIVATE_FIELDS.intersection(args):
            return False, _error_json("READ_ONLY_POLICY_BLOCKED", "Private observation")
        if self._read_client_fn is not None:
            return await self._read_client_fn(client, tool_name, args)
        result = await client.call_tool(tool_name, args)
        ok = bool(getattr(result, "success", True))
        if isinstance(result, McpToolResult):
            if not ok:
                return False, str(result.error or (result.data or {}).get("result") or "")
            data = result.data
            if isinstance(data, dict) and isinstance(data.get("result"), str):
                return True, data["result"]
            return True, json.dumps(data, ensure_ascii=False, default=str) if data is not None else ""
        return ok, str(result or "")

    async def probe_authentication(self, tab_id: str, action: str) -> dict:
        """Use the leased connection directly. Never expose the control to the agent."""
        async with self.collector.browser_read_lock, asyncio.timeout(8):
            if tab_id == self.collector.context_tab_id:
                client = self.primary
                if isinstance(client, LazyPrimaryBrowserClient):
                    client = await client.ensure_connected()
            else:
                slot = self._slots.get(tab_id)
                client = slot.client if slot else None
            if client is None:
                return {}
            result = await client.call_tool("workbench_auth_handoff", {"action": action}, timeout=6)
            if type(result) is not str or len(result) > 256:
                return {}
            payload = json.loads(result)
            return payload if isinstance(payload, dict) else {}

    async def read_tab_unlocked(
        self,
        tab_id: str,
        tool_name: str,
        args: dict[str, Any],
    ) -> tuple[bool, str]:
        """Execute a host read/nav/capture call on ``tab_id``.

        Caller MUST already hold ``self.collector.browser_read_lock``.
        """
        if not self.collector.browser_read_lock.locked():
            raise RuntimeError("WorkbenchBrowserPool.read_tab_unlocked requires collector.browser_read_lock")
        if getattr(self.collector, "handoff_pending", False):
            return False, _error_json("HANDOFF_PENDING", "Human verification required")
        if tool_name in PRIVATE_RELOAD_TOOLS:
            return False, _error_json("READ_ONLY_POLICY_BLOCKED", "Private reload control")
        if isinstance(args, ObservationArgs):
            args.check()
        if self.collector.check_runtime_access is not None:
            try:
                await self.collector.check_runtime_access()
            except WorkbenchError as exc:
                if isinstance(args, ObservationArgs):
                    raise
                return False, _error_json(exc.code, exc.message)
        if isinstance(args, ObservationArgs):
            args.check()

        if not tab_id or tab_id == self.collector.context_tab_id:
            if self.primary is None:
                return False, _error_json("WORKBENCH_BROWSER_UNAVAILABLE", "当前起始页签未绑定浏览器连接，请先打开目标网页或应用标签。")
            primary_client = (
                await self.primary.ensure_connected()
                if isinstance(self.primary, LazyPrimaryBrowserClient)
                else self.primary
            )
            return await self._invoke_read_unlocked(primary_client, tool_name, args)

        app_id = self.collector.read_target_tabs.get(tab_id, "")
        origins = self.collector.origins_for_tab(app_id, tab_id)
        if not origins:
            await self.evict_tab_unlocked(tab_id, reason="not_authorized")
            return False, _error_json("TARGET_NOT_AUTHORIZED", "请使用本轮已授权的工作台 tab_id。")

        if not app_id and hasattr(self.collector, "untrusted_content_read"):
            self.collector.untrusted_content_read = True

        try:
            slot = await self._acquire_slot_unlocked(tab_id, app_id, origins)
        except _PoolAcquireError as exc:
            return False, _error_json(exc.code, exc.message)

        try:
            ok, raw_text = await self._invoke_read_unlocked(slot.client, tool_name, args)
        except Exception as exc:
            code = classify_slot_error(exc=exc)
            if code is not None:
                await self.evict_tab_unlocked(tab_id, reason=code)
                return False, _error_json(code, _human_slot_error(code))
            raise

        err_code = None if ok and isinstance(args, (ObservationArgs, ResumeArgs)) else classify_slot_error(raw_text)
        if err_code is not None:
            await self.evict_tab_unlocked(tab_id, reason=err_code)
            return False, _error_json(err_code, _human_slot_error(err_code))

        slot.calls += 1
        slot.last_used_at = self._clock()
        self._slots.move_to_end(tab_id)
        return ok, raw_text

    def reset_loop_guard(self, tab_id: str | None = None) -> None:
        """Reset per-tab loop/stagnation blocks after external page changes such as human handoff."""
        guard = getattr(self.collector, "loop_guard", None)
        business_object = str(tab_id or "").strip() if tab_id else None
        if guard is not None and hasattr(guard, "reset_scope"):
            guard.reset_scope(business_object)
        if not business_object:
            self._blocked_loop_reason.clear()
            self._last_tool_result_digest.clear()
            return
        prefix = f"{business_object}:"
        for key in [k for k in self._blocked_loop_reason if k.startswith(prefix)]:
            self._blocked_loop_reason.pop(key, None)
        for key in [k for k in self._last_tool_result_digest if k[0] == business_object]:
            self._last_tool_result_digest.pop(key, None)

    @staticmethod
    def _normalize_target_args(tool_name: str, args: dict[str, Any]) -> None:
        """Map legacy Playwright ``ref`` fields to Playwright MCP 0.0.78 ``target`` fields."""
        if tool_name in {
            "browser_click",
            "browser_type",
            "browser_select_option",
            "browser_hover",
            "browser_snapshot",
            "browser_take_screenshot",
        }:
            raw_target = args.get("target")
            raw_ref = args.get("ref")
            if (not isinstance(raw_target, str) or not raw_target.strip()) and isinstance(raw_ref, str) and raw_ref.strip():
                args["target"] = raw_ref.strip()
                args.pop("ref", None)
        elif tool_name == "browser_fill_form" and isinstance(args.get("fields"), list):
            for item in args["fields"]:
                if not isinstance(item, dict):
                    continue
                raw_target = item.get("target")
                raw_ref = item.get("ref")
                if (not isinstance(raw_target, str) or not raw_target.strip()) and isinstance(raw_ref, str) and raw_ref.strip():
                    item["target"] = raw_ref.strip()
                    item.pop("ref", None)

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        timeout: float = NO_TIMEOUT,
    ) -> Any:
        """Offer a handoff outside the browser lock, without replaying a blocked operation."""
        result = await self._dispatch_tool(tool_name, arguments, timeout=timeout)
        text = _extract_error_text(result)
        request = getattr(self.collector, "request_human_handoff", None)
        if request and len(text) <= 128 and "AUTHENTICATION_REQUIRED" in text:
            try:
                response = json.loads(text)
            except ValueError:
                return result
            if (isinstance(response, dict) and response.get("error") == "AUTHENTICATION_REQUIRED"
                    and response.get("state") in ("sign_in", "verification") and len(response) == 2):
                tid = arguments.get("tab_id") or self.collector.context_tab_id
                if tid and self.collector.read_target_tabs.get(tid):
                    decision = await request(tid, "", "")
                    if decision == "verified":
                        return self._error("PAGE_CHANGED", "Login checked. Inspect the business page again before acting.")
        return result

    async def _dispatch_tool(self, tool_name: str, arguments: dict[str, Any], *, timeout: float) -> Any:
        """Serialize browser dispatch and authorization under the turn lock."""
        if PRIVATE_FIELDS.intersection(arguments):
            return self._error("READ_ONLY_POLICY_BLOCKED", "Private observation")
        if tool_name in PRIVATE_RELOAD_TOOLS:
            return self._error("READ_ONLY_POLICY_BLOCKED", "Private reload control")
        args = dict(arguments)
        tab_id = args.pop("tab_id", None)
        self._normalize_target_args(tool_name, args)
        generation = getattr(self.collector, "handoff_generation", 0)
        async with self.collector.browser_read_lock:
            if (getattr(self.collector, "handoff_pending", False)
                    or generation != getattr(self.collector, "handoff_generation", 0)):
                return self._error("HANDOFF_PENDING", "Human verification required")
            if self.collector.check_runtime_access is not None:
                try:
                    await self.collector.check_runtime_access()
                except WorkbenchError as exc:
                    return self._error(exc.code, exc.message)
                permission = self._browser_step_permissions.get(tool_name)
                if permission and permission not in self.collector.runtime_permissions:
                    return self._error("WORKBENCH_REPLAY_NOT_ALLOWED", "助理无权执行此页面操作")

            guard = getattr(self.collector, "loop_guard", None)
            business_object = str(tab_id or getattr(self.collector, "context_tab_id", "") or "primary")
            stable_args = {
                k: v for k, v in args.items()
                if k not in {"ref", "target", "element_ref", "element", "timestamp", "ts"}
            }
            if tool_name in {"browser_click", "browser_type", "browser_select_option", "browser_hover"}:
                elem_label = " ".join(str(args.get("element") or "").strip().lower().split())[:60]
                if elem_label:
                    stable_args["_element"] = elem_label
                elif not str(stable_args.get("selector") or "").strip():
                    # Stable selectors survive ref churn. Without one, keep distinct MCP targets separate.
                    # Playwright MCP 0.0.78 passes `target` without `element`; include it so
                    # one failing element ref cannot globally lock out all other clicks on the tab.
                    target_label = " ".join(
                        str(args.get("target") or args.get("ref") or args.get("element_ref") or "").strip().split()
                    )[:80]
                    if target_label:
                        stable_args["_target"] = target_label
            query_digest = str(stable_args.get("query_digest") or "")
            page_pos = (
                args.get("page")
                or args.get("page_num")
                or args.get("url")
                or args.get("page_pos")
                or stable_args.get("selector")
                or ""
            )
            intent_sig = json.dumps(stable_args, ensure_ascii=False, sort_keys=True, default=str)
            stagnation_key = f"{business_object}:{query_digest}:{tool_name}:{intent_sig}"
            osc_key = f"{business_object}:{query_digest}:{tool_name}"
            if guard is not None:
                blocked_reason = (
                    self._blocked_loop_reason.get(stagnation_key)
                    or self._blocked_loop_reason.get(osc_key)
                )
                if blocked_reason:
                    return self._error(
                        blocked_reason,
                        "检测到重复无进展操作或页面状态振荡，已停止继续重试。",
                    )

            if tab_id is None or tab_id == self.collector.context_tab_id:
                if self.primary is None:
                    return self._error("TARGET_NOT_AUTHORIZED", "当前起始页签未绑定应用页面，请传入已打开标签的 tab_id。")
                result = await self.primary.call_tool(tool_name, args, timeout=timeout)
            else:
                app_id = self.collector.read_target_tabs.get(tab_id, "")
                origins = self.collector.origins_for_tab(app_id, tab_id)
                if not origins:
                    await self.evict_tab_unlocked(tab_id, reason="not_authorized")
                    return self._error("TARGET_NOT_AUTHORIZED", "请使用本轮已授权的工作台 tab_id。")

                # Reading or interacting with a temporary external tab taints turn context against indirect injection.
                if not app_id and hasattr(self.collector, "untrusted_content_read"):
                    self.collector.untrusted_content_read = True

                try:
                    slot = await self._acquire_slot_unlocked(tab_id, app_id, origins)
                except _PoolAcquireError as exc:
                    return self._error(exc.code, exc.message)

                try:
                    result = await slot.client.call_tool(tool_name, args, timeout=timeout)
                except Exception as exc:
                    code = classify_slot_error(exc=exc)
                    if code is not None:
                        await self.evict_tab_unlocked(tab_id, reason=code)
                        return self._error(code, _human_slot_error(code))
                    raise

                err_code = classify_slot_error(result)
                if err_code is not None:
                    await self.evict_tab_unlocked(tab_id, reason=err_code)
                    return self._error(err_code, _human_slot_error(err_code))

                slot.calls += 1
                slot.last_used_at = self._clock()
                self._slots.move_to_end(tab_id)

            if guard is not None:
                res_ok = bool(getattr(result, "success", True))
                if tool_name == "browser_navigate" and res_ok:
                    self.reset_loop_guard(business_object)
                else:
                    raw_text = _extract_error_text(result)
                    res_hash = sha256(raw_text.encode("utf-8", errors="ignore")).hexdigest()[:16]
                    digest_key = (business_object, tool_name, intent_sig)
                    prev_hash = self._last_tool_result_digest.get(digest_key)
                    self._last_tool_result_digest[digest_key] = res_hash
                    # Distinct logical arguments that succeed always count as progress;
                    # only failures or identical (tab, tool, args) yielding an unchanged result count as stagnant.
                    progressed = bool(res_ok and (prev_hash is None or res_hash != prev_hash))
                    verdict = guard.check_and_record(
                        action=tool_name,
                        business_object=business_object,
                        query_digest=query_digest,
                        page_pos=page_pos,
                        intent=intent_sig,
                        progressed=progressed,
                        ref=str(args.get("target") or args.get("ref") or args.get("element_ref") or ""),
                    )
                    if verdict.get("action") == "block":
                        reason = str(verdict.get("reason") or "STAGNATION_LIMIT_REACHED")
                        if reason in {"OSCILLATION_DETECTED", "CYCLE_DETECTED_3"}:
                            self._blocked_loop_reason[osc_key] = reason
                        else:
                            self._blocked_loop_reason[stagnation_key] = reason
                        return self._error(
                            reason,
                            "检测到重复无进展操作或页面状态振荡，已停止继续重试。",
                        )
                    if progressed:
                        self._blocked_loop_reason.pop(stagnation_key, None)
                        self._blocked_loop_reason.pop(osc_key, None)

            return result


def _human_slot_error(code: str) -> str:
    if code == "TAB_CLOSED":
        return "目标标签页已关闭或连接中断，请确认该页面仍处于打开状态后重试。"
    if code == "TARGET_ORIGIN_CHANGED":
        return "目标标签页已跳转至未授权域名，已停止操作。"
    if code == "IDENTITY_CHANGED":
        return "目标系统登录身份已变化，请重新确认后重试。"
    return "目标标签页暂时不可用，请重试。"
