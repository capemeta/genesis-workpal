"""A1b-3a contract probe. Only the synthetic test peer may be used with this consumer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Literal
from unittest.mock import Mock

from mcp import ClientSession, types
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from jiuwenswarm.genesis_workbench.reload_operations import Locator, ReloadOperations
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.reload_turn import (
    CurrentListBinding, ReloadRequest, ReloadTurn, safe_reload_current_page,
)
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

if TYPE_CHECKING:
    from .reload_turn_capture import CurrentList

PROFILE = "workbench_page_profile"
APIS = "workbench_list_apis"
PREPARE = "workbench_prepare_reload"
EXECUTE = "workbench_reload_current_page"
CLOSE = "workbench_close_reload"
_IDENTIFIER = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
_COUNTER = Annotated[int, Field(ge=0, le=2**53 - 1)]
ORIGIN = "https://fixture.invalid"
TAB = "tab_" + "a" * 32
OTHER = "tab_" + "b" * 32


class InvalidReceipt(ValueError):
    """Missing evidence cannot be reconstructed from display text."""


class _Envelope(types.CallToolResult):
    isError: StrictBool


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Observation(_Strict):
    observation_id: _IDENTIFIER
    documentGeneration: _COUNTER
    queryGeneration: _COUNTER
    routeKey: Literal["list"]
    truncated: bool
    hasCurrentBusinessApi: bool


class Success(_Strict):
    ok: bool
    dispatch: Literal["dispatched"]
    unsafe_effect: bool
    reloaded: bool
    nav_start_seq: _COUNTER
    url: str
    new_list_apis: _COUNTER
    document_generation: _COUNTER
    observation_id: _IDENTIFIER


class Release(_Strict):
    destroyed: bool
    guard_settled: bool
    unsafe_effect: bool
    pending_count: _COUNTER


def _require(condition: bool) -> None:
    if not condition:
        raise InvalidReceipt()


def _discover(tools: types.ListToolsResult) -> None:
    _require(tools.nextCursor is None)
    by_name = {tool.name: tool.inputSchema for tool in tools.tools}
    _require(len(by_name) == len(tools.tools) and {PROFILE, APIS, PREPARE, EXECUTE, CLOSE} <= by_name.keys())
    common = {"protocol": "integer", "operation_id": "string", "budget_ms": "integer"}
    observe = {"observation_id": "string", "expected_document_generation": "integer"}
    for name in (PROFILE, APIS, PREPARE, EXECUTE, CLOSE):
        schema = by_name[name]
        if name in (PROFILE, APIS):
            fields = {} if name == PROFILE else {"observation_id": "string"}
        else:
            fields = {**common, **({"mode": "string"} if name == CLOSE else observe)}
        required = schema.get("required")
        _require(schema.get("type") == "object" and schema.get("additionalProperties") is False)
        _require(isinstance(required, list) and len(required) == len(fields) and set(required) == fields.keys())
        if name == EXECUTE:
            fields["wait_ms"] = "integer"
        properties = schema.get("properties")
        _require(isinstance(properties, dict) and properties.keys() == fields.keys())
        for key, kind in fields.items():
            _require(isinstance(properties[key], dict) and properties[key].get("type") == kind)
        if name in (PROFILE, APIS):
            continue
        protocol = properties["protocol"].get("const")
        _require(type(protocol) is int and protocol == 1)
        if name == CLOSE:
            modes = properties["mode"].get("enum")
            _require(isinstance(modes, list) and len(modes) == 2 and set(modes) == {"close", "stop"})


async def _raw(session: ClientSession, name: str, args: dict) -> dict:
    # A typed public request keeps the wire error flag strict and never refreshes the tool list.
    request = types.CallToolRequest(params=types.CallToolRequestParams(name=name, arguments=args))
    response = await session.send_request(types.ClientRequest(request), _Envelope)
    _require(not response.isError and not response.content and isinstance(response.structuredContent, dict))
    return dict(response.structuredContent)


def _correlate(data: dict, operation: str) -> dict:
    version = data.pop("protocol", None)
    _require(type(version) is int and version == 1 and data.pop("operation_id", None) == operation)
    return data


def _outcome(data: dict, before: Observation, expected_url: str) -> str:
    if data.get("ok") is False:
        _require(data.keys() == {"ok", "unsafe_effect", "dispatch", "error"} and data["unsafe_effect"] is False)
        if data["dispatch"] == "not_dispatched" and data["error"] in {
            "READ_ONLY_POLICY_BLOCKED", "RELOAD_STALE_OBSERVATION", "RELOAD_BUDGET_EXHAUSTED",
        }:
            return "skipped"
        if data["dispatch"] == "dispatched" and data["error"] == "RELOAD_REQUEST_BLOCKED":
            return "blocked"
        raise InvalidReceipt()
    receipt = Success.model_validate(data)
    _require(receipt.url == expected_url)
    _require(receipt.ok and receipt.reloaded and not receipt.unsafe_effect and receipt.nav_start_seq > 0)
    _require(receipt.observation_id != before.observation_id)
    _require(receipt.document_generation == before.documentGeneration + 1)
    return "completed"


@dataclass
class Reader:
    collector: WorkbenchTurnEventCollector
    slots: dict[str, ClientSession]
    capture: CurrentList | None = None

    def binding(self, tab: str) -> CurrentListBinding:
        source = self.capture
        if source:
            _require(source.tab == tab)
        return CurrentListBinding(
            source.app if source else "fixture", tab, source.origin if source else ORIGIN,
            source.url if source else ORIGIN + "/list", self.pin,
        )

    def pin(self, ref: Locator) -> _Attempt:
        return _Attempt(self, ref.tab_id, self.slots[ref.tab_id], ref.operation_id)

    @property
    def turn_id(self) -> str:
        return self.collector.turn_id


@dataclass
class _Attempt:
    turn: Reader
    tab: str
    session: ClientSession
    operation: str
    budget_ms: int = 0
    before: Observation | None = None
    receipt: Success | None = None
    staged: object | None = None

    def check(self) -> None:
        _require(self.turn.slots.get(self.tab) is self.session)
        _require(sum(slot is self.session for slot in self.turn.slots.values()) == 1)

    async def _call(self, name: str, args: dict) -> dict:
        # Even after slot removal stop the original session, never its replacement.
        if name != CLOSE:
            self.check()
        params = {**args, "protocol": 1, "operation_id": self.operation, "budget_ms": self.budget_ms}
        result = await _raw(self.session, name, params)
        if name != CLOSE:
            self.check()
        return _correlate(result, self.operation)

    async def observe(self) -> bool:
        capabilities = await self.session.list_tools()
        _discover(capabilities)
        if self.turn.capture:
            self.turn.capture.discover(capabilities)
        self.check()
        before = Observation.model_validate(await _raw(self.session, PROFILE, {}))
        self.check()
        if before.hasCurrentBusinessApi or before.truncated:
            return False
        paired = await _raw(self.session, APIS, {"observation_id": before.observation_id})
        _require(Observation.model_validate(paired) == before)
        self.before = before
        return True

    def _observed(self) -> dict:
        return {"expected_document_generation": self.before.documentGeneration, "observation_id": self.before.observation_id}

    async def prepare(self, budget_ms: int) -> None:
        self.budget_ms = budget_ms
        prepared = await self._call(PREPARE, self._observed())
        _require(prepared.keys() == {"prepared"} and prepared["prepared"] is True)

    async def execute(self, budget_ms: int) -> str:
        self.budget_ms = budget_ms
        data = await self._call(EXECUTE, self._observed())
        status = _outcome(data, self.before, self.turn.binding(self.tab).url)
        if status == "completed":
            self.receipt = Success.model_validate(data)
        return status

    async def stage(self, budget_ms: int) -> bool:
        self.budget_ms = budget_ms
        if self.turn.capture:
            self.staged = await self.turn.capture.stage(self, self.receipt, self.before)
        return self.staged is not None

    async def close(self, mode: str, budget_ms: int) -> bool:
        self.budget_ms = budget_ms
        receipt = Release.model_validate(await self._call(CLOSE, {"mode": mode}))
        return receipt.destroyed and receipt.guard_settled and not receipt.unsafe_effect and not receipt.pending_count

    async def deliver(self) -> None:
        staged, self.staged = self.staged, None
        _require(staged is not None and not self.turn.collector.browser_read_lock.locked())
        await self.turn.capture.deliver(self, staged, self.receipt)


@dataclass
class TurnProbe:
    """Protocol fixture. Only standalone wire tests stub the journal."""

    collector: WorkbenchTurnEventCollector
    slots: dict[str, ClientSession]
    admission: tuple[ReloadOperations, str, str] | None = None
    turn: ReloadTurn = field(init=False)

    def __post_init__(self) -> None:
        service, session, stem = self.admission or (Mock(spec=ReloadOperations), "wb_wire", "f" * 32)
        reader = Reader(self.collector, self.slots)
        self.turn = ReloadTurn(
            self.collector, service, session, stem, self.collector.owner_key, lambda: True,
            tuple(reader.binding(tab) for tab in self.slots),
        )

    @property
    def attempted(self) -> set[str]:
        return set(self.turn.attempts)

    @property
    def pending(self) -> dict[str, str]:
        return {tab: a.ref.operation_id for tab, a in self.turn.attempts.items() if a.phase != "settled"}

    async def run(self, tab: str, timeout: float = 25.0) -> str:
        request = ReloadRequest(
            "discovery", self.turn.turn_id, self.turn.context_tab_id, tab, "fixture",
            ORIGIN + "/list", "guided_auto", False, "current_list",
        )
        try:
            result = await safe_reload_current_page(self.turn, request, timeout=timeout)
        except WorkbenchError:
            return "unverified" if self.pending else "skipped"
        return result.state if result else "skipped"
