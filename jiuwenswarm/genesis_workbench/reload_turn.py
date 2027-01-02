"""One protected current-list operation per admitted turn and tab.

No production browser implements the private binding. The scheduler owns
admission, deadlines and settlement independently of the transport.
"""

from __future__ import annotations

import asyncio
import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Literal, Protocol
from uuid import uuid4

from .errors import WorkbenchError
from .recovery_policy import RecoveryBudget
from .reload_operations import MAX_REQUEST_OPERATIONS, UNVERIFIED, Locator, ReloadIncomplete, ReloadOperations
from .runtime_execution import await_claimed_work
from .tab_opening import TAB_ID_PATTERN

if TYPE_CHECKING:
    from .workbench_toolset import WorkbenchTurnEventCollector

Outcome = Literal["completed", "blocked", "skipped"]
_RESERVE = 2.0


@dataclass(frozen=True)
class ReloadRequest:
    entry: Literal["recipe", "discovery", "rebind"]
    turn_id: str
    context_tab_id: str
    tab_id: str
    app_id: str
    url: str
    mode: str
    trial: bool
    scope: Literal["current_list", "unknown", "paginated"]


@dataclass(frozen=True)
class ReloadResult:
    state: Literal["skipped", "blocked", "completed", "unverified"]
    reason: Literal[
        "unavailable", "timeout", "stopped", "not_dispatched", "uncertain", "request_blocked",
        "no_source", "delivery_failed", "delivered",
    ]
    operation_id: str | None = None
    can_reuse: bool = False

    def incomplete(self) -> ReloadIncomplete:
        """Map a non-continuable result at the single turn exit."""
        return ReloadIncomplete(self.reason if self.reason in ("timeout", "delivery_failed") else self.state)


class Channel(Protocol):
    """A single pinned reader. Staged data lives only in this local object."""

    def check(self) -> None: ...
    async def observe(self) -> bool: ...
    async def prepare(self, budget_ms: int) -> None: ...
    async def execute(self, budget_ms: int) -> Outcome: ...
    async def stage(self, budget_ms: int) -> bool: ...
    async def close(self, mode: str, budget_ms: int) -> bool: ...
    async def deliver(self) -> None: ...


@dataclass(frozen=True)
class CurrentListBinding:
    """Server-owned, pre-bound single GET with fixed query and fields."""

    app_id: str
    tab_id: str
    origin: str
    url: str
    pin: Callable[[Locator], Channel]
    permissions: frozenset[str] = frozenset()


@dataclass
class Attempt:
    ref: Locator
    phase: Literal["reserved", "prepared", "registered", "sending", "settled"] = "reserved"
    result: ReloadResult | None = None


@dataclass
class ReloadTurn:
    collector: WorkbenchTurnEventCollector
    service: ReloadOperations
    session_id: str
    request_stem: str
    owner_key: str
    active: Callable[[], bool]
    bindings: tuple[CurrentListBinding, ...] = ()
    attempts: dict[str, Attempt] = field(default_factory=dict, init=False)
    stop_reason: ReloadResult | None = field(default=None, init=False)
    closed: bool = field(default=False, init=False)
    turn_id: str = field(init=False)
    context_tab_id: str = field(init=False)
    budget: RecoveryBudget = field(init=False)

    def __post_init__(self) -> None:
        self.turn_id = self.collector.turn_id
        self.context_tab_id = self.collector.context_tab_id
        self.budget = self.collector.recovery_budget

    def current(self) -> bool:
        c = self.collector
        return (
            not self.closed and self.active() and c.turn_id == self.turn_id
            and c.context_tab_id == self.context_tab_id and c.recovery_budget is self.budget
            and c.owner_key == self.owner_key and not self.budget.is_cancelled()
        )

    def guard(self, tab_id: str | None = None) -> ReloadResult | None:
        if not self.current():
            return ReloadResult("skipped", "stopped")
        if self.stop_reason is not None:
            if self.stop_reason.state == "unverified":
                return self.stop_reason
            return ReloadResult("skipped", "stopped")
        if isinstance(tab_id, str) and tab_id in self.attempts:
            # Even a revoked preparation destroys the dedicated view. Other
            # tabs retain their own eligibility and share the remaining quota.
            return ReloadResult("skipped", "stopped")
        return None

    def binding(self, request: ReloadRequest) -> CurrentListBinding | None:
        c = self.collector
        if (
            request.entry != "discovery" or request.scope != "current_list"
            or request.trial is not False or request.mode != "guided_auto" or c.exec_mode != request.mode
            or request.turn_id != self.turn_id or not self.turn_id or request.context_tab_id != self.context_tab_id
            or not isinstance(request.context_tab_id, str) or not re.fullmatch(TAB_ID_PATTERN, request.context_tab_id)
            or not isinstance(request.tab_id, str) or not re.fullmatch(TAB_ID_PATTERN, request.tab_id)
            or not isinstance(request.app_id, str) or not request.app_id
            or c.read_target_tabs.get(request.tab_id) != request.app_id
            or (request.tab_id == self.context_tab_id and request.app_id != c.app_id)
            or c.requested_full_scope or c.evidence.contract is not None or c.evidence.intent is not None
            or c.pending_effects or c.evidence.pending_operations or c.resume_dom_dataset_id
            or c.unverified_full_capture or c.unverified_page_reads or c.requested_reconciliation
            or c.paused_pager or c.fill_plan or c.requires_human_submit or c.hard_collection_failure
        ):
            return None
        matches = [item for item in self.bindings if item.tab_id == request.tab_id]
        if len(matches) != 1:
            return None
        target = matches[0]
        if (
            target.app_id == request.app_id and target.url == request.url
            and target.url.startswith(target.origin + "/")
            and target.origin in c.origins_for_tab(target.app_id, target.tab_id)
            and {"navigate", "read_api_data"} | target.permissions <= c.runtime_permissions
        ):
            return target
        return None


@dataclass
class _Operation:
    turn: ReloadTurn
    request: ReloadRequest
    target: CurrentListBinding
    ref: Locator
    deadline: float
    channel: Channel | None = None
    last_ms: int = 25000
    ready_to_deliver: bool = False

    def check(self) -> None:
        # A transport can catch CancelledError and still return a valid-looking
        # receipt. Check the owning task before the next irreversible step.
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError
        if not self.turn.current() or self.turn.binding(self.request) is not self.target:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Reload authority changed")
        if self.channel is not None:
            self.channel.check()

    def remaining(self, *, closing: bool = False) -> int:
        now = asyncio.get_running_loop().time()
        parent = self.turn.budget.remaining_seconds()
        if parent is not None:
            if not math.isfinite(parent):
                raise TimeoutError
            self.deadline = min(self.deadline, now + parent)
        left = int(1000 * (self.deadline - now - (0 if closing else _RESERVE)))
        if left <= (0 if closing else 2400):
            raise TimeoutError
        return min(left, self.last_ms)

    async def authorize(self, *, finished: bool = False) -> None:
        self.check()
        access = self.turn.collector.check_runtime_access
        if access is None:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Missing reload authority")
        origins = await access()
        self.check()
        if self.request.tab_id == self.turn.context_tab_id and (
            not isinstance(origins, list) or self.target.origin not in origins
        ):
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Reload origin changed")
        if not finished:
            self.remaining()

    async def release(self, mode: str) -> bool:
        try:
            async with asyncio.timeout_at(self.deadline):
                released = await self.channel.close(mode, self.remaining(closing=True))
                self.remaining(closing=True)
                return released is True
        except Exception:
            return False

    async def run(self, attempt: Attempt) -> ReloadResult:
        service = self.turn.service
        registration = None
        mode = "stop"
        staged = False
        outcome = None
        denied = None
        try:
            async with asyncio.timeout_at(self.deadline - _RESERVE):
                expires = asyncio.get_running_loop().time() + 5.0
                self.last_ms = self.remaining()
                await self.channel.prepare(self.last_ms)
                attempt.phase = "prepared"
                await self.authorize()
                if asyncio.get_running_loop().time() >= expires:
                    raise TimeoutError
                registration = asyncio.create_task(asyncio.to_thread(service.register, self.ref))
                await await_claimed_work(registration)
                attempt.phase = "registered"
                await self.authorize()
                if asyncio.get_running_loop().time() >= expires:
                    raise TimeoutError
                self.last_ms = self.remaining()
                attempt.phase = "sending"
                reply = await self.channel.execute(self.last_ms)
                self.check()
                if reply == "completed":
                    await self.authorize()
                    self.last_ms = self.remaining()
                    staged = await self.channel.stage(self.last_ms)
                    self.check()
                if reply in ("skipped", "completed", "blocked"):
                    if asyncio.get_running_loop().time() >= self.deadline - _RESERVE:
                        raise TimeoutError
                    outcome = reply
                    mode = "close"
        except WorkbenchError as exc:
            denied = exc
        except Exception:
            pass
        finally:
            # Keep the reservation visible, but never publish a provisional
            # failure to another caller while release is still in progress.
            cleanup = asyncio.create_task(self._cleanup(attempt, registration, mode, outcome, staged))
            try:
                await await_claimed_work(cleanup)
            finally:
                if attempt.result is None:
                    attempt.result = ReloadResult("unverified", "uncertain", self.ref.operation_id)
                if attempt.result.state != "skipped":
                    self.turn.stop_reason = attempt.result
        if denied and attempt.result.state == "skipped":
            raise denied
        return attempt.result

    async def _cleanup(
        self, attempt: Attempt, registration: asyncio.Task | None, mode: str, outcome: Outcome | None, staged: bool,
    ) -> None:
        if not await self.release(mode):
            return
        service = self.turn.service
        operation_id = self.ref.operation_id
        try:
            if attempt.phase != "sending":
                if registration is not None:
                    if registration.cancelled() or registration.exception() is not None:
                        return
                    await asyncio.to_thread(service.cancelled_before_send, self.ref)
                outcome = "skipped"
            elif outcome is not None:
                async with asyncio.timeout_at(self.deadline):
                    await self.authorize(finished=True)
                    self.remaining(closing=True)
                await asyncio.to_thread(service.finish, self.ref, outcome)
            else:
                return
        except Exception:
            return
        attempt.phase = "settled"
        if outcome == "skipped":
            attempt.result = ReloadResult("skipped", "not_dispatched", operation_id)
        elif outcome == "blocked":
            attempt.result = ReloadResult("blocked", "request_blocked", operation_id)
        else:
            self.ready_to_deliver = staged
            attempt.result = ReloadResult("completed", "delivery_failed" if staged else "no_source", operation_id)

    async def deliver(self, attempt: Attempt) -> ReloadResult:
        self.ready_to_deliver = False
        try:
            async with asyncio.timeout_at(self.deadline):
                self.remaining(closing=True)
                await self.authorize(finished=True)
                await asyncio.to_thread(self.turn.service.check_delivery, self.ref)
                self.check()
                self.remaining(closing=True)
            await self.channel.deliver()
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
        except WorkbenchError as exc:
            if exc.status in (401, 403):
                raise
            return attempt.result
        except Exception:
            return attempt.result
        attempt.result = ReloadResult("completed", "delivered", self.ref.operation_id)
        self.turn.stop_reason = attempt.result
        return attempt.result


async def _reload_locked(op: _Operation) -> ReloadResult:
    turn = op.turn
    stopped = turn.guard(op.ref.tab_id)
    if stopped:
        return stopped
    async with asyncio.timeout_at(op.deadline - _RESERVE):
        op.remaining()
        available = turn.budget.remaining("readonly_retry")
        await op.authorize()
        if not available or len(turn.attempts) >= MAX_REQUEST_OPERATIONS:
            return ReloadResult("skipped", "unavailable", can_reuse=True)
        try:
            await asyncio.to_thread(turn.service.preflight, op.ref, turn.owner_key)
        except WorkbenchError as exc:
            if exc.code == UNVERIFIED:
                raise ReloadIncomplete("unverified") from exc
            raise
        op.check()
        op.remaining()
        op.channel = op.target.pin(op.ref)
        op.check()
        cold = await op.channel.observe()
        op.check()
        if cold is not True:
            return ReloadResult("skipped", "unavailable")
        await op.authorize()
        if not turn.budget.acquire("readonly_retry", caller="reload_" + op.request.entry)["granted"]:
            return ReloadResult("skipped", "unavailable", can_reuse=True)
        attempt = Attempt(op.ref)
        turn.attempts[op.ref.tab_id] = attempt
    return await op.run(attempt)


async def safe_reload_current_page(
    turn: ReloadTurn | None, request: ReloadRequest, *, timeout: float = 25.0,
) -> ReloadResult | None:
    """Schedule only a pre-bound operation. Waiting never transfers delivery rights."""
    if turn is None:
        return None
    stopped = turn.guard(request.tab_id)
    if stopped:
        return stopped
    target = turn.binding(request)
    if target is None:
        return None
    if type(timeout) not in (float, int) or (type(timeout) is float and not math.isfinite(timeout)) or timeout <= 0:
        return ReloadResult("skipped", "unavailable")
    now = asyncio.get_running_loop().time()
    ref = Locator(
        wb_session_id=turn.session_id, request_stem=turn.request_stem, turn_id=turn.turn_id,
        app_id=request.app_id, tab_id=request.tab_id, operation_id=uuid4().hex,
    )
    op = _Operation(turn, request, target, ref, now + min(timeout, 25.0))
    lock = turn.collector.browser_read_lock
    try:
        op.remaining()
        async with asyncio.timeout_at(op.deadline - _RESERVE):
            await lock.acquire()
    except TimeoutError:
        return ReloadResult("skipped", "timeout")
    try:
        result = await _reload_locked(op)
    except WorkbenchError:
        raise
    except TimeoutError:
        return ReloadResult("skipped", "timeout")
    except Exception:
        return turn.guard() or ReloadResult("skipped", "unavailable")
    finally:
        lock.release()
    if op.ready_to_deliver:
        return await op.deliver(turn.attempts[ref.tab_id])
    return result
