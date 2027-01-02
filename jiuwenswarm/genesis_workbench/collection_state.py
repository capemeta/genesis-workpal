"""Turn-local ownership for Workbench reads. Only the host creates positions and attempts."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from .datasets import INTERRUPTIONS, VALID_SOURCE_KINDS, ReadResult, is_exhausted_observed_api_capture
from .errors import WorkbenchError

_WARNINGS = frozenset({
    "", "VISIBLE_VIEW_ONLY", "VIRTUAL_VIEWPORT_ONLY", "FULL_SCOPE_UNVERIFIED", "PAGE_COUNTS_ONLY", "FILE_SCOPE_ONLY",
})


@dataclass(eq=False)
class ReadTask:
    """An opaque position in one execution. Equal tabs, aliases or arguments never imply identity."""

    tab: str | None = None
    app: str | None = None
    alias: str = ""
    source: Any = None
    attempts: list[Attempt] = field(default_factory=list)
    ids: list[str] = field(default_factory=list)
    predecessor: str = ""
    successor: str = ""
    limits: tuple[int, int] = (50, 10000)
    active: bool = False
    settled: bool = False
    reason: str = ""
    hard: bool = False
    fatal: bool = False
    unverified: bool = False
    snapshot: bool = False
    permanent: bool = False

    def accepts(self, meta: dict) -> bool:
        if self.tab is not None and meta.get("source_tab_id") != self.tab:
            return False
        if self.app is not None and meta.get("source_app_id") != self.app:
            return False
        proof = meta.get("collection")
        src = self.source
        return not proof or src is None or (
            (src.scope_filters is None or proof.get("scope_values") == src.scope_filters)
            and (not src.items_path or proof.get("items_path") == src.items_path)
            and (not src.record_key or proof.get("key_path") == src.record_key)
        )

    def block(self, reason: str, *, permanent: bool = True) -> None:
        if not self.reason or permanent and not self.permanent:
            self.reason = reason or "FULL_SCOPE_UNVERIFIED"
        self.hard = self.fatal = self.unverified = True
        self.permanent |= permanent


@dataclass(eq=False)
class Attempt:
    state: CollectionState
    task: ReadTask
    retry: str
    outcome: tuple | None = None

    def check(self, state: CollectionState) -> None:
        if state is not self.state or state.sealed or self.task.attempts[-1] is not self:
            raise WorkbenchError(409, "WORKBENCH_IDENTITY_CHANGED", "采集回合已变化")

    def _finish(self, outcome: tuple) -> bool:
        self.check(self.state)
        if self.outcome is not None:
            if self.outcome != outcome:
                self.task.block("CAPTURE_METADATA_CONFLICT")
            return False
        self.outcome = outcome
        self.task.active = False
        self.task.settled = True
        return True

    def fail(self, reason: str) -> bool:
        if not self._finish(("failed", reason)):
            return False
        self.task.block(reason, permanent=not self.retry or reason not in INTERRUPTIONS)
        return True

    def no_dispatch(self) -> None:
        """The pager was already stopped. Preserve its original failure and recovery target."""
        self._finish(("not_dispatched",))

    def count(self, coverage: dict) -> None:
        if self._finish(("count", coverage)) and (
            coverage["status"] == "partial" or coverage["reason"] != "FULL_SCOPE_UNVERIFIED"
        ):
            self.task.block(coverage["reason"])

    def publish(self, meta: dict, full: bool) -> bool:
        """Commit once, after all asynchronous permission, storage and source checks."""
        key = meta["dataset_id"]
        task = self.task
        if not task.accepts(meta):
            self.fail("PLAN_SOURCE_CHANGED")
            raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "来源已变化")
        if not self._finish(("dataset", deepcopy(meta), full)):
            return False
        if key in self.state.owners:
            task.block("CAPTURE_METADATA_CONFLICT")
            raise WorkbenchError(409, "CAPTURE_METADATA_CONFLICT", "数据集标识冲突")
        self.state.owners[key] = task
        task.ids.append(key)
        cov = meta.get("coverage") or {}
        reason = str(cov.get("reason") or "")
        snapshot = ReadResult.from_dataset(meta).scope == "snapshot"
        exhausted = is_exhausted_observed_api_capture(meta)
        if self.retry:
            if (not task.permanent and exhausted and cov.get("consistency") == "matched"
                    and cov.get("previous_rows") == "matched" and cov.get("passes") == 2
                    and cov.get("missing_keys") == cov.get("duplicate_keys") == 0
                    and cov.get("distinct_keys") == meta.get("total_records")):
                task.successor = key
                task.reason = ""
                task.hard = task.fatal = False
                self.state.excluded.update([self.retry, *task.ids[:-1]])
            else:
                task.block(reason, permanent=reason not in INTERRUPTIONS)
            task.unverified = True
        elif snapshot:
            task.snapshot = True
        elif full or cov.get("status") == "partial" and reason not in _WARNINGS:
            task.unverified = True
            if not exhausted:
                if reason in _WARNINGS:
                    task.reason = reason or "FULL_SCOPE_UNVERIFIED"
                    task.fatal = True
                else:
                    task.block(reason, permanent=reason not in INTERRUPTIONS)
                    if not task.permanent and meta.get("source_kind") == "api_capture":
                        task.predecessor = key
        return True

    def __enter__(self) -> Attempt:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.outcome is None and not self.state.sealed:
            self.fail(exc.code if isinstance(exc, WorkbenchError) else "COLLECTION_ABORTED")


@dataclass
class CollectionState:
    """Owned by one turn's event loop. No awaits between checking and reserving a predecessor."""

    tasks: set[ReadTask] = field(default_factory=set)
    order: list[ReadTask] = field(default_factory=list)
    owners: dict[str, ReadTask] = field(default_factory=dict)
    excluded: set[str] = field(default_factory=set)
    sealed: bool = False
    dom_resume_started: bool = False
    retry_errors: dict[int, str] = field(default_factory=dict, repr=False)

    def remember_retry_error(self, attempt: Attempt, result: str) -> None:
        """Keep the exact host result object, never a model-supplied string or call name."""
        if attempt.retry and attempt.outcome and attempt.outcome[0] == "failed" and not attempt.task.permanent:
            self.retry_errors[id(result)] = result

    def owns_retry_error(self, raw: Any) -> bool:
        """A copied, reordered or unlinked error remains an independent tool failure."""
        return isinstance(raw, str) and self.retry_errors.pop(id(raw), None) is raw

    def plan(self, tab: str | None = None, app: str | None = None, alias: str = "") -> ReadTask:
        if self.sealed:
            raise WorkbenchError(409, "WORKBENCH_IDENTITY_CHANGED", "采集回合已变化")
        task = ReadTask(tab, app, alias)
        self.order.append(task)
        self.tasks.add(task)
        return task

    def begin(self, task: ReadTask | None = None, retry: str = "") -> Attempt | None:
        """Resolve only explicit predecessors. A competing call cannot acquire another slot."""
        if self.sealed or task is not None and task not in self.tasks:
            raise WorkbenchError(409, "WORKBENCH_IDENTITY_CHANGED", "采集回合已变化")
        owner = self.owners.get(retry) if retry else None
        if owner is not None:
            if (task is not None and task is not owner or owner.predecessor != retry
                    or owner.active or owner.successor or owner.permanent):
                return None
            task = owner
        elif task and (task.active or task.settled):
            return None
        task = task or self.plan()
        if retry:
            self.owners[retry] = task
            task.predecessor = retry
        attempt = Attempt(self, task, retry)
        task.active = True
        task.attempts.append(attempt)
        return attempt

    def bind(self, task: ReadTask, sources: list[dict]) -> None:
        """Bind already verified reuse, delegation or MCP results without emitting a second card."""
        if (self.sealed or task not in self.tasks or task.active or task.settled or not sources
                or any(not task.accepts(meta) or meta["dataset_id"] in self.excluded for meta in sources)):
            raise WorkbenchError(409, "PLAN_SOURCE_CHANGED", "来源已变化")
        task.ids = [meta["dataset_id"] for meta in sources]
        task.settled = True

    @property
    def blocked(self) -> bool:
        return any(not t.settled or t.active or t.hard for t in self.order)

    def seal(self) -> None:
        self.sealed = True
        self.retry_errors.clear()
        for task in self.order:
            if task.active:
                task.active = False
                task.block("COLLECTION_ABORTED")


def dependency_order(sources: dict, results: dict) -> list[str] | None:
    """Return parents before children, rejecting ambiguous identities and broken edges."""
    if sources.keys() & results.keys():
        return None
    nodes = sources | results
    if any(not isinstance(key, str) or not key for key in nodes):
        return None
    done: dict[str, None] = {}
    visiting: set[str] = set()
    stack = [(key, False) for key in nodes]
    while stack:
        key, leaving = stack.pop()
        if leaving:
            visiting.remove(key)
            done[key] = None
            continue
        if key in done:
            continue
        meta = nodes.get(key)
        if (key in visiting or not isinstance(meta, dict) or meta.get("dataset_id") != key
                or not isinstance(meta.get("source_kind"), str) or meta["source_kind"] not in VALID_SOURCE_KINDS):
            return None
        parents = meta.get("input_dataset_ids")
        if (parents is None or parents == []) and key in sources and meta["source_kind"] not in {
            "combined", "sql_query", "aggregation", "reconciliation",
        }:
            done[key] = None
            continue
        if not isinstance(parents, list) or not parents or not all(isinstance(p, str) and p for p in parents):
            return None
        visiting.add(key)
        stack.append((key, True))
        stack.extend((parent, False) for parent in parents)
    return list(done)


def valid_inputs(sources: dict, results: dict, excluded: set[str], required: set[str]) -> bool:
    """Validate an already selected graph."""
    order = dependency_order(sources, results)
    return order is not None and required.issubset(order) and excluded.isdisjoint(order)
