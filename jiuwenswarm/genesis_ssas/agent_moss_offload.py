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
from collections import OrderedDict
import inspect
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

logger = logging.getLogger(__name__)

_AGENT_MOSS_MODULE_NAME = "agent_moss"
_AGENT_MOSS_OFFLOAD_HOOK_ATTR = "_jiuwenswarm_agent_moss_offload_hook"
_GRAPH_CACHE_HOOK_ATTR = "_jiuwenswarm_behavior_graph_cached"
_GRAPH_DECOMPOSE_CACHE_MAX_ENTRIES = 512
_OBSERVE_ONLY_QUEUE_MAXSIZE = 256
_OBSERVE_ONLY_CLOSE_DRAIN_TIMEOUT = 5.0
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


def _install_behavior_graph_cache(analyzer: Any) -> bool:
    """Eliminate redundant O(N^2) regex scans in ``AgentBehaviorGraphDetector``.

    The upstream detector re-decomposes every historical event in the sliding
    window on every ``tool_call`` and scans each event's JSON text three times
    (``_facts``, ``_sensitive_kinds``, and a second ``_facts`` call).  This
    patch preserves exact lossless full-payload semantics (no payload
    truncation) while:
    1. Scanning each text blob once to produce both ``_NodeFacts`` and
       ``sensitive_kinds``.
    2. Caching immutable historical event decompositions by event identity and
       returning fresh mutable ``AgentBehaviorGraphNode`` clones so
       ``_propagate_labels`` never mutates cached entries.
    """
    policy = getattr(analyzer, "_policy", None)
    detector = getattr(policy, "agent_behavior_graph", None)
    if detector is None or getattr(detector, _GRAPH_CACHE_HOOK_ATTR, False):
        return False

    try:
        from agent_ssas.core.detection_modules.agent_moss.engine import (
            agent_behavior_graph as abg,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[AgentMossOffload] behavior graph module unavailable: %s", exc)
        return False

    node_cls = abg.AgentBehaviorGraphNode
    edge_cls = abg.AgentBehaviorGraphEdge
    label_cls = abg.SecurityLabel
    facts_cls = abg._NodeFacts
    high_entropy_patterns = abg._HIGH_ENTROPY_VALUE_PATTERNS
    node_id_fn = abg._node_id
    json_text_fn = abg._json_text
    tool_params_fn = abg._tool_params
    classify_action_fn = abg._classify_action
    flatten_mapping_fn = abg._flatten_mapping
    resource_ids_fn = abg._resource_ids
    fingerprint_fn = abg._fingerprint
    is_sensitive_resource_fn = abg._is_sensitive_resource

    cache: OrderedDict[tuple[Any, ...], tuple[list[Any], list[Any], dict[str, Any]]] = OrderedDict()
    cache_lock = threading.Lock()

    def _scan_text_once(text: str, findings: Any) -> tuple[Any, list[str]]:
        resources = resource_ids_fn(text)
        fingerprints: set[str] = set()
        kinds = {
            finding.split(":", 1)[1]
            for finding in findings
            if finding.startswith("sensitive:") and ":" in finding
        }
        for name, pattern in detector.sensitive_patterns:
            matched = False
            for match in pattern.finditer(text):
                matched = True
                fingerprints.add(fingerprint_fn(match.group(0)))
            if matched:
                kinds.add(name)
        high_entropy_hit = False
        for pattern in high_entropy_patterns:
            for match in pattern.finditer(text):
                high_entropy_hit = True
                fingerprints.add(fingerprint_fn(match.group(0)))
        if high_entropy_hit:
            kinds.add("high_entropy_secret")
        if any(is_sensitive_resource_fn(resource) for resource in resources):
            kinds.add("sensitive_resource")
        # _NodeFacts.text is unused by AgentBehaviorGraphDetector._build_graph;
        # storing an empty string prevents retaining multi-hundred-KB JSON blobs
        # inside the bounded decomposition cache.
        return facts_cls(text="", resources=resources, fingerprints=fingerprints), sorted(kinds)

    def _build_content_node_and_facts(
        *,
        event: Any,
        node_type: str,
        suffix: str,
        text: str,
        integrity: str,
        action_class: str,
    ) -> tuple[Any, Any]:
        node_facts, sensitive_kinds = _scan_text_once(text, event.findings)
        node = node_cls(
            node_id=node_id_fn(event.event_id, node_type, suffix),
            event_id=event.event_id,
            node_type=node_type,
            label=label_cls(
                confidentiality="high" if sensitive_kinds else "low",
                integrity=integrity,
                sensitive_kinds=sensitive_kinds,
            ),
            action_class=action_class,
            resource_ids=sorted(node_facts.resources),
            evidence_fingerprints=sorted(node_facts.fingerprints),
        )
        return node, node_facts

    def _clone_result(
        nodes: list[Any],
        edges: list[Any],
        facts: dict[str, Any],
    ) -> tuple[list[Any], list[Any], dict[str, Any]]:
        cloned_nodes = [
            node_cls(
                node_id=node.node_id,
                event_id=node.event_id,
                node_type=node.node_type,
                label=label_cls(
                    confidentiality=node.label.confidentiality,
                    integrity=node.label.integrity,
                    sensitive_kinds=list(node.label.sensitive_kinds),
                ),
                action_class=node.action_class,
                resource_ids=list(node.resource_ids),
                evidence_fingerprints=list(node.evidence_fingerprints),
            )
            for node in nodes
        ]
        return cloned_nodes, list(edges), dict(facts)

    def _decompose_event_fast(event: Any) -> tuple[list[Any], list[Any], dict[str, Any]]:
        event_id = getattr(event, "event_id", "")
        cacheable = bool(event_id) and event_id != "candidate"
        if cacheable:
            findings_key = (
                tuple(event.findings)
                if isinstance(event.findings, list)
                else event.findings
            )
            payload_len = (
                len(event.payload)
                if isinstance(event.payload, (dict, list, tuple, str, bytes))
                else -1
            )
            cache_key: tuple[Any, ...] | None = (
                event_id,
                event.event_type,
                event.subject,
                findings_key,
                id(event.payload),
                payload_len,
            )
        else:
            cache_key = None
        if cache_key is not None:
            with cache_lock:
                cached = cache.get(cache_key)
                if cached is not None:
                    cache.move_to_end(cache_key)
                    return _clone_result(cached[0], cached[1], cached[2])

        nodes: list[Any] = []
        edges: list[Any] = []
        facts: dict[str, Any] = {}
        integrity = detector._event_integrity(event.event_type)

        if event.event_type == "tool_call":
            params = tool_params_fn(event.payload)
            action_class = classify_action_fn(
                event.subject,
                params,
                detector.egress_tool_patterns,
            )
            tool_name = node_cls(
                node_id=node_id_fn(event.event_id, "tool_name"),
                event_id=event.event_id,
                node_type="tool_name",
                label=label_cls(integrity=integrity),
                action_class=action_class,
            )
            nodes.append(tool_name)
            facts[tool_name.node_id], _ = _scan_text_once(event.subject, event.findings)

            parameter_nodes: list[Any] = []
            for key, value in flatten_mapping_fn(params):
                param_text = json_text_fn(value)
                node, node_facts = _build_content_node_and_facts(
                    event=event,
                    node_type="tool_param",
                    suffix=key,
                    text=param_text,
                    integrity=integrity,
                    action_class=action_class,
                )
                nodes.append(node)
                parameter_nodes.append(node)
                facts[node.node_id] = node_facts

            action = node_cls(
                node_id=node_id_fn(event.event_id, "tool_action"),
                event_id=event.event_id,
                node_type="tool_action",
                label=label_cls(integrity=integrity),
                action_class=action_class,
            )
            nodes.append(action)
            facts[action.node_id], _ = _scan_text_once(json_text_fn(params), event.findings)
            edges.append(
                edge_cls(
                    tool_name.node_id,
                    action.node_id,
                    "control_dependency",
                    "tool_selection",
                )
            )
            for parameter in parameter_nodes:
                edges.append(
                    edge_cls(
                        parameter.node_id,
                        action.node_id,
                        "data_dependency",
                        "tool_parameter",
                    )
                )

            resources = sorted(resource_ids_fn(params))
            if action_class in {"read", "write"}:
                for index, resource in enumerate(resources):
                    resource_node, resource_facts = _build_content_node_and_facts(
                        event=event,
                        node_type="resource",
                        suffix=str(index),
                        text=resource,
                        integrity=integrity,
                        action_class=action_class,
                    )
                    nodes.append(resource_node)
                    facts[resource_node.node_id] = resource_facts
                    if action_class == "read":
                        edges.append(
                            edge_cls(
                                resource_node.node_id,
                                action.node_id,
                                "data_dependency",
                                "resource_read",
                            )
                        )
                    else:
                        edges.append(
                            edge_cls(
                                action.node_id,
                                resource_node.node_id,
                                "data_dependency",
                                "resource_write",
                            )
                        )
        else:
            if event.event_type == "tool_result":
                node_type = "observation"
            elif event.event_type in {"model_output", "memory_after_chat"}:
                node_type = "llm_response"
            elif event.event_type == "system_prompt_build":
                node_type = "system_prompt"
            else:
                node_type = "user_prompt"

            text = json_text_fn(event.payload)
            node, node_facts = _build_content_node_and_facts(
                event=event,
                node_type=node_type,
                suffix="",
                text=text,
                integrity=integrity,
                action_class="read" if node_type != "llm_response" else "compute",
            )
            nodes.append(node)
            facts[node.node_id] = node_facts

            if node_type == "observation":
                for index, resource in enumerate(sorted(resource_ids_fn(event.payload))):
                    resource_node, resource_facts = _build_content_node_and_facts(
                        event=event,
                        node_type="resource",
                        suffix=str(index),
                        text=resource,
                        integrity=integrity,
                        action_class="read",
                    )
                    nodes.append(resource_node)
                    facts[resource_node.node_id] = resource_facts
                    edges.append(
                        edge_cls(
                            resource_node.node_id,
                            node.node_id,
                            "data_dependency",
                            "resource_observation",
                        )
                    )

        if cache_key is not None:
            stored = _clone_result(nodes, edges, facts)
            with cache_lock:
                cache[cache_key] = stored
                cache.move_to_end(cache_key)
                while len(cache) > _GRAPH_DECOMPOSE_CACHE_MAX_ENTRIES:
                    cache.popitem(last=False)

        return nodes, edges, facts

    try:
        setattr(detector, _GRAPH_CACHE_HOOK_ATTR, True)
        setattr(detector, "_decompose_event", _decompose_event_fast)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[AgentMossOffload] install behavior graph cache failed: %s", exc)
        return False


class ObserveOnlyReportDispatcher:
    """Bounded FIFO background dispatcher for ``observe_only`` SSAS reporting.

    Under ``decision_policy == "observe_only"``, every risk level maps to
    ``SecurityAllow``.  Dispatching ``backend.report_event`` asynchronously
    through an ordered queue keeps SQLite audit writes off the agent's hot
    RailChain path while preserving event order and clean shutdown flushing.
    """

    def __init__(
        self,
        backend: Any,
        *,
        maxsize: int = _OBSERVE_ONLY_QUEUE_MAXSIZE,
    ) -> None:
        self._backend = backend
        self._maxsize = max(1, int(maxsize))
        self._queue: asyncio.Queue[dict[str, Any] | None] | None = None
        self._worker: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False
        self._dropped = 0
        self._last_drop_warn = 0.0

    def _ensure_started(self) -> asyncio.Queue[dict[str, Any] | None] | None:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        if self._loop is not None and self._loop is not running_loop:
            return None
        self._loop = running_loop
        if self._queue is None:
            self._queue = asyncio.Queue(maxsize=self._maxsize)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(
                self._drain_loop(),
                name="ssas-observe-only-dispatch",
            )
        return self._queue

    async def _drain_loop(self) -> None:
        queue = self._queue
        if queue is None:
            return
        while True:
            item = await queue.get()
            try:
                if item is None:
                    return
                await self._backend.report_event(item)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning(
                    "[AgentMossOffload] observe_only background report_event failed",
                    exc_info=True,
                )
            finally:
                queue.task_done()

    def enqueue(self, raw_event: dict[str, Any]) -> bool:
        """Enqueue one raw event without awaiting SQLite persistence."""
        if self._closed:
            return False
        queue = self._ensure_started()
        if queue is None:
            return False
        try:
            queue.put_nowait(raw_event)
            return True
        except asyncio.QueueFull:
            self._dropped += 1
            now = time.monotonic()
            if now - self._last_drop_warn >= _BACKLOG_LOG_INTERVAL_SECONDS:
                self._last_drop_warn = now
                logger.warning(
                    "[AgentMossOffload] observe_only queue full (maxsize=%d, dropped=%d); dropping event",
                    self._maxsize,
                    self._dropped,
                )
            return False

    async def drain(
        self,
        *,
        timeout: float = _OBSERVE_ONLY_CLOSE_DRAIN_TIMEOUT,
    ) -> None:
        """Wait for currently queued observe-only events without closing the dispatcher."""
        queue = self._queue
        worker = self._worker
        if queue is None or worker is None or worker.done():
            return
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        worker_loop = worker.get_loop()
        if worker_loop is not current_loop or worker_loop.is_closed():
            return
        try:
            await asyncio.wait_for(queue.join(), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning(
                "[AgentMossOffload] observe_only queue drain timed out after %.1fs (remaining=%d)",
                timeout,
                queue.qsize(),
            )

    async def flush_and_close(
        self,
        *,
        timeout: float = _OBSERVE_ONLY_CLOSE_DRAIN_TIMEOUT,
    ) -> None:
        """Drain queued events and stop the background worker before DB close."""
        self._closed = True
        worker = self._worker
        queue = self._queue
        if worker is None or queue is None or worker.done():
            return
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        worker_loop = worker.get_loop()
        if worker_loop is not current_loop or worker_loop.is_closed():
            if not worker_loop.is_closed():
                try:
                    worker_loop.call_soon_threadsafe(worker.cancel)
                except RuntimeError:
                    pass
            return
        try:
            await asyncio.wait_for(queue.join(), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning(
                "[AgentMossOffload] observe_only queue drain timed out after %.1fs (remaining=%d)",
                timeout,
                queue.qsize(),
            )
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass
            return
        try:
            queue.put_nowait(None)
        except asyncio.QueueFull:
            worker.cancel()
        try:
            await asyncio.wait_for(worker, timeout=1.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if not worker.done():
                worker.cancel()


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
    if analyzer is None:
        return
    target = getattr(analyzer, "_analyzer", analyzer)
    _install_behavior_graph_cache(target)
    if isinstance(analyzer, AgentMossAnalyzerOffload):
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
