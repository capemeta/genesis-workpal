"""JiuwenSwarm wiring for Core Symphony execution evidence and packages."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
import re
from typing import Any, Callable, Literal

from openjiuwen.agent_evolving.trajectory.messages import DEFAULT_EVOLUTION_MESSAGE_FIELDS
from openjiuwen.agent_evolving.trajectory.spans import iter_compact_spans, merge_trajectories
from openjiuwen.agent_evolving.trajectory.windows import (
    OnlineTrajectoryWindow,
    is_trajectory_event_span,
)
from openjiuwen.harness.rails.evolution import (
    EvolutionRail,
    EvolutionTriggerPoint,
    PublishedCapabilitySnapshotProvider,
    SymphonyGraphEvolutionRail,
    TeamSymphonyGraphEvolutionRail,
)
from openjiuwen.harness.rails.evolution.evolution_rail import BackgroundTask
from openjiuwen.harness.rails.evolution.symphony_execution_fragments import (
    project_symphony_execution_fragments,
)
from openjiuwen.harness.rails.evolution.symphony_graph_evolution_rail import (
    SymphonyGraphEvolutionInput,
    _first_fragment_trace,
    _invoke_result_contract,
    _is_cancelled_or_error_result,
    _is_interrupt_result,
)


class _LazyWindowSymphonyMixin:
    """Defer O(N^2) ``OnlineTrajectoryWindow`` rebuilds until explicitly read.

    ``SymphonyGraphEvolutionRail`` triggers evolution only on ``AFTER_INVOKE``
    and builds its final trajectory from ``state.increments`` rather than
    ``EvolutionRail._scope_windows``.  During ``after_model_call`` and
    ``after_tool_call``, eagerly updating and snapshotting ``_scope_windows``
    re-normalizes and copies up to 200 spans on every turn only to discard the
    returned snapshot.  This mixin records clean increments into ``state``
    identically while materializing ``_scope_windows`` lazily if
    ``get_trajectory`` or ``_project_window`` is ever called.
    """

    def _pending_increments_map(self) -> dict[tuple[str, ...], list[Any]]:
        pending = getattr(self, "_lazy_scope_increments", None)
        if pending is None:
            pending = {}
            self._lazy_scope_increments = pending
        return pending

    def _pending_span_counts_map(self) -> dict[tuple[str, ...], int]:
        counts = getattr(self, "_lazy_scope_span_counts", None)
        if counts is None:
            counts = {}
            self._lazy_scope_span_counts = counts
        return counts

    def _flush_lazy_scope_window(self, scope_key: tuple[str, ...]) -> None:
        scope_lock = self._scope_lock(scope_key)
        with scope_lock:
            with self._window_lock:
                pending = self._pending_increments_map().pop(scope_key, None)
                self._pending_span_counts_map().pop(scope_key, None)
            if not pending:
                return
            current = self._scope_windows.get(scope_key)
            if current is None:
                current = OnlineTrajectoryWindow()
            merged = pending[0] if len(pending) == 1 else merge_trajectories(*pending)
            current = current.updated(merged, self._max_trajectory_spans)
            with self._window_lock:
                if self._scope_locks.get(scope_key) is scope_lock:
                    self._scope_windows[scope_key] = current

    def _merge_clean_increment(self, capture: Any, increment: Any) -> Any:
        state = self._state(capture)
        if (
            state is None
            or getattr(self, "_evolution_trigger", None) != EvolutionTriggerPoint.AFTER_INVOKE
        ):
            return super()._merge_clean_increment(capture, increment)
        detached = increment.snapshot()
        detached_span_count = sum(
            1 for span in iter_compact_spans(detached) if not is_trajectory_event_span(span)
        )
        should_compact = False
        max_spans = getattr(self, "_max_trajectory_spans", None)
        scope_lock = self._scope_lock(capture.scope_key)
        with scope_lock, self._window_lock:
            if self._scope_locks.get(capture.scope_key) is scope_lock:
                self._pending_increments_map().setdefault(capture.scope_key, []).append(detached)
                counts = self._pending_span_counts_map()
                updated_pending = counts.get(capture.scope_key, 0) + max(detached_span_count, 1)
                counts[capture.scope_key] = updated_pending
                if isinstance(max_spans, int) and max_spans > 0 and updated_pending > max_spans:
                    should_compact = True
        if should_compact:
            self._flush_lazy_scope_window(capture.scope_key)
        with state.lock:
            if state.continuity_break_pending:
                if state.increments:
                    state.current_continuity_index += 1
                state.continuity_break_pending = False
            state.increments.append(detached)
            state.increment_continuities.append(state.current_continuity_index)
            state.increment_span_counts.append(detached_span_count)
            state.span_count += detached_span_count
            self._trim_private_history(state)
        return None

    def _project_window(self, capture: Any) -> Any:
        self._flush_lazy_scope_window(capture.scope_key)
        return super()._project_window(capture)

    def get_trajectory(
        self,
        *,
        session_id: str,
        member_id: str | None = None,
        team_id: str | None = None,
    ) -> Any:
        if team_id is not None and member_id is not None:
            raise ValueError("member_id must be omitted for a Team trajectory scope")
        key = (
            ("team", str(team_id), str(session_id))
            if team_id is not None
            else ("agent", str(session_id), str(member_id or ""))
        )
        self._flush_lazy_scope_window(key)
        return super().get_trajectory(
            session_id=session_id,
            member_id=member_id,
            team_id=team_id,
        )

    def _build_detached_evolution_input(
        self,
        snapshot: dict[str, Any],
    ) -> SymphonyGraphEvolutionInput | None:
        """Build ``SymphonyGraphEvolutionInput`` off the event loop from detached state."""
        increments = snapshot["increments"]
        if not increments:
            return None
        scope_metadata = snapshot["scope_metadata"]
        invoke_trajectory = self._with_scope_metadata(
            merge_trajectories(*increments),
            scope_metadata,
        )
        grouped: dict[int, list[Any]] = {}
        for continuity, increment in zip(snapshot["increment_continuities"], increments):
            grouped.setdefault(continuity, []).append(increment)
        continuities = tuple(
            (
                continuity,
                self._with_scope_metadata(
                    merge_trajectories(*group_increments),
                    scope_metadata,
                ),
            )
            for continuity, group_increments in grouped.items()
        )
        quality_codes = list(snapshot["quality_codes"])
        try:
            fragments = project_symphony_execution_fragments(
                continuities,
                team_members_only=snapshot["capture_mode"] == "team",
            )
        except MemoryError:
            raise
        except Exception:
            if "execution_fragment_projection_error" not in quality_codes:
                quality_codes.append("execution_fragment_projection_error")
            fragments = ()

        # ``run_evolution`` reads ``prepared.messages`` only when an
        # ``input_consumer`` is registered; skip replaying/deep-copying the
        # full 200-span context window when no consumer is configured.
        if snapshot["need_messages"]:
            messages = tuple(
                deepcopy(
                    self._trajectory_to_messages(
                        invoke_trajectory,
                        fields=DEFAULT_EVOLUTION_MESSAGE_FIELDS,
                    )
                )
            )
        else:
            messages = ()

        return SymphonyGraphEvolutionInput(
            trajectory=invoke_trajectory.snapshot(),
            messages=messages,
            planned_graph=snapshot["planned_graph"],
            execution_fragments=tuple(fragments),
            execution_continuities=continuities,
            interrupt_continuations=snapshot["interrupt_continuations"],
            trace_ids=snapshot["trace_ids"],
            capability_snapshot=snapshot["capability_snapshot"],
            graph_snapshot=snapshot["graph_snapshot"],
            query=snapshot["query"],
            outcome=snapshot["outcome"],
            reason=snapshot["reason"],
            trace_id=snapshot["trace_id"] or _first_fragment_trace(fragments) or "unknown",
            session_id=snapshot["session_id"],
            capture_mode=snapshot["capture_mode"],
            quality_flags=tuple(quality_codes),
            edge_evaluator_llm=snapshot["edge_evaluator_llm"],
            edge_search_max_depth=snapshot["edge_search_max_depth"],
        )

    async def after_invoke(self, ctx: Any) -> None:
        """Offload CPU-heavy evolution preparation off the main invoke completion path.

        When ``async_evolution`` is enabled and neither ``_on_after_invoke`` nor
        ``_prepare_evolution_input`` has been customized by a subclass, snapshot
        the detached invoke state synchronously (<1 ms) so ``after_invoke``
        returns immediately after ``chat.final``, while trajectory merging,
        fragment projection, and evolution submission run in a tracked
        background task.
        """
        if (
            not getattr(self, "_async_evolution", False)
            or getattr(self, "_evolution_trigger", None) != EvolutionTriggerPoint.AFTER_INVOKE
            or type(self)._on_after_invoke is not SymphonyGraphEvolutionRail._on_after_invoke
            or type(self)._prepare_evolution_input is not SymphonyGraphEvolutionRail._prepare_evolution_input
        ):
            await super().after_invoke(ctx)
            return

        cleanup_capture = self._cleanup_seed()
        try:
            routed_capture = self._resolve_capture(ctx=ctx)
            if self._active_capture(routed_capture):
                cleanup_capture = routed_capture
            lifecycle_capture = self._lifecycle_capture(ctx, routed_capture)
            if lifecycle_capture is not None:
                cleanup_capture = lifecycle_capture
            if lifecycle_capture is None:
                await self._on_after_invoke(ctx, None)
                return
            if routed_capture is not lifecycle_capture:
                return
            self._drain_for_hook(ctx, capture=lifecycle_capture)
            state = self._state(lifecycle_capture)
            await self._on_after_invoke(ctx, None)
            if state is None or state.suppress_evolution or _is_cancelled_or_error_result(ctx.inputs):
                return
            if _is_interrupt_result(ctx.inputs):
                self._pause_interrupt_state(state, ctx.inputs)
                return
            if not self._allow_evolution_trigger(EvolutionTriggerPoint.AFTER_INVOKE, ctx):
                return
            with state.lock:
                increments = tuple(state.increments)
                if not increments:
                    return
                _, outcome, reason = _invoke_result_contract(ctx)
                snapshot = {
                    "increments": increments,
                    "increment_continuities": tuple(state.increment_continuities),
                    "scope_metadata": self._scope_metadata(lifecycle_capture),
                    "planned_graph": deepcopy(state.planned_graph),
                    "capability_snapshot": tuple(deepcopy(state.capability_snapshot)),
                    "graph_snapshot": deepcopy(state.graph_snapshot),
                    "quality_codes": tuple(state.quality_codes),
                    "edge_evaluator_llm": state.edge_evaluator_llm,
                    "edge_search_max_depth": state.edge_search_max_depth,
                    "trace_id": state.trace_id,
                    "interrupt_continuations": tuple(state.interrupt_continuations),
                    "trace_ids": tuple(state.trace_ids),
                    "query": state.original_query,
                    "outcome": outcome,
                    "reason": reason,
                    "session_id": state.session_id,
                    "capture_mode": state.capture_mode,
                    "need_messages": self._input_consumer is not None,
                }
            has_post_hook = (
                type(self)._on_after_evolution_triggered
                is not EvolutionRail._on_after_evolution_triggered
            )
            post_ctx = ctx if has_post_hook else None

            async def _run_prepared_in_background() -> None:
                try:
                    prepared = await asyncio.to_thread(
                        self._build_detached_evolution_input,
                        snapshot,
                    )
                    if prepared is None:
                        return
                    await self._safe_run_evolution(prepared)
                    if has_post_hook and post_ctx is not None:
                        await self._on_after_evolution_triggered(prepared.trajectory, post_ctx)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    import logging

                    logging.getLogger(__name__).warning(
                        "[SymphonyGraphEvolutionRail] background evolution failed (%s)",
                        type(exc).__name__,
                    )

            task = asyncio.create_task(
                _run_prepared_in_background(),
                name=f"symphony-evolution-{snapshot['session_id']}",
            )
            self._bg_tasks.add(BackgroundTask.from_asyncio_task(task, group="evolution"))
            self._bg_tasks = {item for item in self._bg_tasks if not item.done()}
        finally:
            if cleanup_capture is not None:
                self._unsubscribe_capture(cleanup_capture)

    def _reset_current_scope(self) -> None:
        capture = self._current_capture()
        if capture is not None:
            with self._window_lock:
                self._pending_increments_map().pop(capture.scope_key, None)
                self._pending_span_counts_map().pop(capture.scope_key, None)
        super()._reset_current_scope()

    def uninit(self, agent: Any) -> None:
        try:
            with self._window_lock:
                self._pending_increments_map().clear()
                self._pending_span_counts_map().clear()
        finally:
            super().uninit(agent)


class _LazySymphonyGraphEvolutionRail(_LazyWindowSymphonyMixin, SymphonyGraphEvolutionRail):
    """Single-agent SymphonyGraphEvolutionRail with lazy clean-window projection."""


class _LazyTeamSymphonyGraphEvolutionRail(_LazyWindowSymphonyMixin, TeamSymphonyGraphEvolutionRail):
    """Team SymphonyGraphEvolutionRail with lazy clean-window projection."""


class _EdgeEvaluationModelAdapter:
    """Remove a sole JSON code fence; keep Core's strict verdict validation."""

    def __init__(self, model: Any) -> None:
        self._model = model

    async def invoke(self, messages: Any, **kwargs: Any) -> Any:
        response = await self._model.invoke(messages, **kwargs)
        if getattr(response, "parser_content", None) is not None:
            return response
        content = response if isinstance(response, str) else getattr(response, "content", None)
        if isinstance(content, str):
            match = re.fullmatch(r"\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n```\s*", content, re.DOTALL)
            if match is not None:
                return match.group(1)
        return response


def _build_graph_evolution_rail(
    graph_dir: Path,
    *,
    capture_mode: Literal["agent", "team"],
    model: Any,
    channel_id: Callable[[], str | None],
    trajectory_span_processor: Any = None,
) -> Any:
    """Share evidence wiring while callers retain their model and route ownership."""
    from openjiuwen.extensions.observability.demand import get_trajectory_span_processor
    from jiuwenswarm.runtime.symphony.service import get_swarm_symphony_service

    service = get_swarm_symphony_service()
    runtime = service.runtime()
    mode = capture_mode

    async def submit_evolution(
        planned_graph: dict[str, Any] | None,
        execution_graph: dict[str, Any],
        *,
        session_id: str,
        capture_mode: str,
    ) -> None:
        await service.submit_evolution_and_notify(
            planned_graph,
            execution_graph,
            session_id=session_id,
            capture_mode=mode,
            channel_id=channel_id(),
        )

    rail = (
        _LazyTeamSymphonyGraphEvolutionRail
        if mode == "team"
        else _LazySymphonyGraphEvolutionRail
    )
    return rail(
        trajectory_span_processor=trajectory_span_processor
        or get_trajectory_span_processor(),
        graph_snapshot_provider=runtime.capture_graph_snapshot,
        capability_snapshot_provider=PublishedCapabilitySnapshotProvider(graph_dir),
        edge_evaluator_llm=_EdgeEvaluationModelAdapter(model) if model is not None else None,
        submit_evolution=submit_evolution,
    )


def _parse_recipe_reference(recipe_id: Any, raw_version: Any) -> tuple[str, int]:
    """Normalize a candidate reference, preserving the Host error reasons."""
    recipe_id = str(recipe_id or "").strip()
    if isinstance(raw_version, bool) or not isinstance(raw_version, (int, str)):
        raise ValueError("invalid_recipe_version")
    try:
        version = int(raw_version)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_recipe_version") from exc
    if not recipe_id or version < 1:
        raise ValueError("invalid_recipe")
    return recipe_id, version

