# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Run AgentMoss behavior analysis off the shared Worker event loop.

``AgentMossAnalyzer.analyze`` is declared ``async def`` but performs the
synchronous, CPU-heavy behavior-graph analysis before returning.  This module
moves that call to one dedicated worker thread while keeping calls to an
analyzer serialized, so the shared event loop stays free for session switching
and other interactive work.

The executor intentionally has a single worker.  AgentMoss is pure-Python CPU
work protected by the GIL, so extra threads would only add contention; one
dedicated thread bounds its CPU footprint to one core and keeps analysis order
deterministic without competing with the default asyncio thread pool.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

logger = logging.getLogger(__name__)

_AGENT_MOSS_MODULE_NAME = "agent_moss"
_AGENT_MOSS_OFFLOAD_HOOK_ATTR = "_jiuwenswarm_agent_moss_offload_hook"
_SLOW_ANALYZE_SECONDS = 5.0
_BACKLOG_WARN_THRESHOLD = 8
_BACKLOG_LOG_INTERVAL_SECONDS = 30.0

_EXECUTOR_LOCK = threading.Lock()
_EXECUTOR: ThreadPoolExecutor | None = None


def _get_analyze_executor() -> ThreadPoolExecutor:
    """Return the single-worker executor dedicated to AgentMoss analysis."""
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        if _EXECUTOR is None:
            _EXECUTOR = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="agent-moss-analyze",
            )
        return _EXECUTOR


def _analysis_target(model_data: Any) -> str:
    """Return non-sensitive event identifiers for diagnostics."""
    event: Any = None
    if isinstance(model_data, dict):
        event = model_data.get("agentmoss_event")
        if not isinstance(event, dict):
            event = model_data
    else:
        event = {}
    event_type = str(event.get("event_type") or "-")
    session_id = str(event.get("session_id") or "-")
    return f"event_type={event_type} session_id={session_id}"


def _invoke_agent_moss_analyze(analyze: Callable[[Any], Any], model_data: Any) -> Any:
    """Invoke one analyzer call inside the dedicated worker thread.

    ``AgentMossAnalyzer.analyze`` is a coroutine function whose body performs
    synchronous work.  Drive it on a private loop in the worker thread so the
    body never runs on the host event loop.  Non-coroutine awaitables are
    returned to the caller to await on the host loop.
    """
    result = analyze(model_data)
    if inspect.iscoroutine(result):
        return asyncio.run(result)
    return result


class AgentMossAnalyzerOffload:
    """Serialize AgentMoss analysis on a dedicated worker thread.

    The analyzer mutates bounded per-session history and its report cache under
    an internal threading lock.  Each call therefore runs under an
    ``asyncio.Lock`` in arrival order.  The lock is owned by an independent task
    shielded from caller cancellation, so an abandoned awaiter cannot release
    the lock while its worker thread is still mutating analyzer state.
    """

    def __init__(self, analyzer: Any) -> None:
        self._analyzer = analyzer
        self._analyze_lock = asyncio.Lock()
        self._in_flight: "set[asyncio.Task[Any]]" = set()
        self._pending = 0
        self._running = 0
        self._last_backlog_log = 0.0

    @property
    def pending_count(self) -> int:
        """Number of calls waiting to enter the analysis section."""
        return max(self._pending, 0)

    @property
    def running_count(self) -> int:
        """Number of calls currently executing analysis (0 or 1)."""
        return self._running

    def __getattr__(self, name: str) -> Any:
        return getattr(self._analyzer, name)

    async def analyze(self, model_data: Any) -> Any:
        self._pending += 1
        if self._pending >= _BACKLOG_WARN_THRESHOLD:
            now = time.monotonic()
            if now - self._last_backlog_log >= _BACKLOG_LOG_INTERVAL_SECONDS:
                self._last_backlog_log = now
                logger.warning(
                    "[AgentMossOffload] analysis backlog pending=%d running=%d",
                    self._pending,
                    self._running,
                )
        task = asyncio.create_task(self._analyze_serialized(model_data))
        self._in_flight.add(task)
        task.add_done_callback(self._on_analyze_done)
        return await asyncio.shield(task)

    def _on_analyze_done(self, task: "asyncio.Task[Any]") -> None:
        self._in_flight.discard(task)
        if not task.cancelled():
            # Retrieve any exception so an abandoned shielded task cannot emit
            # "Task exception was never retrieved" warnings.
            task.exception()

    async def _analyze_serialized(self, model_data: Any) -> Any:
        loop = asyncio.get_running_loop()
        queued_at = loop.time()
        async with self._analyze_lock:
            self._pending = max(self._pending - 1, 0)
            self._running += 1
            wait_seconds = loop.time() - queued_at
            started = time.monotonic()
            try:
                analyze = getattr(self._analyzer, "analyze")
                result = await loop.run_in_executor(
                    _get_analyze_executor(),
                    _invoke_agent_moss_analyze,
                    analyze,
                    model_data,
                )
                if inspect.isawaitable(result):
                    return await result
                return result
            finally:
                self._running = max(self._running - 1, 0)
                elapsed = time.monotonic() - started
                if elapsed >= _SLOW_ANALYZE_SECONDS:
                    logger.warning(
                        "[AgentMossOffload] analyze took %.2fs (queued %.2fs) %s",
                        elapsed,
                        wait_seconds,
                        _analysis_target(model_data),
                    )


def _wrap_agent_moss_analyzer(module_manager: Any) -> None:
    """Wrap the loaded agent_moss analyzer when present (idempotent)."""
    get_module = getattr(module_manager, "get_module", None)
    if not callable(get_module):
        return
    try:
        module = get_module(_AGENT_MOSS_MODULE_NAME)
    except Exception:
        logger.exception("[AgentMossOffload] resolve agent_moss module failed")
        return
    if module is None:
        return
    analyzer = getattr(module, "analyzer", None)
    if analyzer is None or isinstance(analyzer, AgentMossAnalyzerOffload):
        return
    try:
        module.analyzer = AgentMossAnalyzerOffload(analyzer)
    except Exception as exc:
        logger.warning("[AgentMossOffload] install analyzer offload failed: %s", exc)


def install_agent_moss_offload(backend: Any) -> None:
    """Install AgentMoss analyzer offload after module initialization.

    Hooks the backend instance's module manager ``initialize`` so the wrapper
    is applied once module loading finishes; an already-initialized reused
    backend is wrapped immediately.  Remote backends without a local module
    manager are left untouched.  Idempotent across repeated assembly.
    """
    if backend is None:
        return
    manager = getattr(backend, "_module_manager", None)
    if manager is None or getattr(manager, _AGENT_MOSS_OFFLOAD_HOOK_ATTR, False):
        return
    _wrap_agent_moss_analyzer(manager)
    initialize = getattr(manager, "initialize", None)
    if not callable(initialize):
        return

    async def _initialize_with_moss_offload(*args: Any, **kwargs: Any) -> Any:
        try:
            return await initialize(*args, **kwargs)
        finally:
            _wrap_agent_moss_analyzer(manager)

    try:
        setattr(manager, _AGENT_MOSS_OFFLOAD_HOOK_ATTR, True)
        setattr(manager, "initialize", _initialize_with_moss_offload)
    except Exception as exc:
        logger.warning(
            "[AgentMossOffload] hook module manager initialize failed: %s",
            exc,
        )
