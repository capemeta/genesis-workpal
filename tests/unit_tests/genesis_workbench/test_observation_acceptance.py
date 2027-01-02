"""Cross-version and turn-level acceptance for browser observations."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from jiuwenswarm.genesis_workbench.automation_flow import validate_automation_document
from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.flow_contract import FlowError, fingerprint
from jiuwenswarm.genesis_workbench.page_observation import (
    CAPTURE, LIST, PROFILE, InvalidObservation, PageReader,
)
from jiuwenswarm.genesis_workbench.skills_recorder import TeachingStep
from jiuwenswarm.genesis_workbench.source_binding import SourceRead
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

from tests.unit_tests.genesis_workbench.test_automation_m2_m3 import _compile_single_submit_doc
from tests.unit_tests.genesis_workbench.test_page_observation import candidate, header


_ORIGIN = "https://example.test"
_TAB = "tab_" + "a" * 32


def _card(name: str, properties: dict) -> SimpleNamespace:
    return SimpleNamespace(name=name, input_params={"properties": properties})


class _Endpoint:
    """A client with independently switchable discovery and capture generations."""

    def __init__(self):
        self.calls = []
        self.hints = set()
        self.sent = []
        self.head = header()
        self.capability = {
            **{key: {"type": "string"} for key in (
                "bindingId", "routeKey", "expected_query_scope_digest", "expected_path", "expected_method",
                "req_id", "stream_id", "continuation",
            )},
            **{key: {"type": "integer"} for key in (
                "expected_document_generation", "expected_query_generation", "expected_start_seq",
            )},
            **{key: {"type": "boolean"} for key in (
                "fetch_all_pages", "stream_pages", "verify_only", "release_stream",
            )},
            "scope_filters": {"type": "object"}, "observation_version": {"type": "integer", "enum": [1]},
        }
        self.fail_listing = False
        self.legacy = False

    async def list_tools(self, *, timeout):
        self.calls.append("cards")
        if self.legacy:
            return [_card(name, {}) for name in (PROFILE, LIST, CAPTURE)]
        observe = {
            "observation_version": {"type": "integer", "enum": [1]}, "since_seq": {"type": "integer"},
            "since_start_seq": {"type": "integer"}, "bindingId": {"type": "string"},
            "baseline_only": {"type": "boolean"}, "observation_id": {"type": "string"},
        }
        cards = []
        for name in (PROFILE, LIST):
            props = dict(observe)
            if name in self.hints:
                props["preferred_get_path"] = {"type": "string", "maxLength": 240, "description": "Exact GET"}
            cards.append(_card(name, props))
        return [*cards, _card(CAPTURE, self.capability)]

    async def call_tool(self, name, args, *, timeout):
        self.calls.append(name)
        self.sent.append(args)
        if name == CAPTURE:
            return SimpleNamespace(success=False, error="invalid", data={"result": '{"ok":true}'})
        if name == LIST and self.fail_listing:
            return SimpleNamespace(success=False, error="disconnected")
        api = dict(candidate(), queryScopeDigest="1" * 32, fixedFiltersDigest="2" * 64, source="cdp",
                   documentGeneration=self.head["documentGeneration"])
        return json.dumps({
            "ok": True, "observation_version": 1, "observation": self.head,
            "url": _ORIGIN + "/orders", "page_state": "ready", "tables": [], "apis": [api], "candidates": [api],
        })


def _setup(tmp_path: Path):
    client = _Endpoint()
    collector = WorkbenchTurnEventCollector(
        tmp_path, "orders", "Orders", "guided_auto", context_tab_id=_TAB, turn_id="one",
        allowed_origins=[_ORIGIN], read_targets={"orders": [_ORIGIN]}, read_target_tabs={_TAB: "orders"},
        runtime_permissions=frozenset({"read_api_data", "fetch_paginated"}),
    )
    pool = WorkbenchBrowserPool(client, collector, lambda *_: None)
    collector.read_observation = pool.read_tab_unlocked
    return client, collector, pool


@pytest.mark.parametrize("hints", [set(), {PROFILE}, {LIST}, {PROFILE, LIST}])
async def test_optional_projection_negotiated_for_the_whole_pair(tmp_path, hints):
    client, c, _ = _setup(tmp_path)
    client.hints = hints
    async with c.browser_read_lock:
        await PageReader(c, _TAB, preferred_get_path="/orders").pair({}, lambda: None)
    expected = "/orders" if len(hints) == 2 else None
    assert [payload.get("preferred_get_path") for payload in client.sent] == [expected, expected]


@pytest.mark.parametrize("missing", ["req_id", "routeKey", "scope_filters", "fetch_all_pages", "continuation"])
async def test_no_first_stream_read_without_the_whole_call_contract(tmp_path, missing):
    client, c, _ = _setup(tmp_path)
    del client.capability[missing]
    async with c.browser_read_lock:
        await PageReader(c, _TAB).pair({}, lambda: None)
        with pytest.raises(WorkbenchError):
            await SourceRead(c, _TAB).read_unlocked(CAPTURE, {
                "req_id": "cdp-api-1", "fetch_all_pages": True, "stream_pages": True, "scope_filters": {},
            })
    assert client.calls == ["cards", PROFILE, LIST]


@pytest.mark.parametrize("with_window", [False, True])
@pytest.mark.parametrize("prior_success", [False, True])
async def test_failed_pair_cannot_reset_the_wait_to_another_page(tmp_path, with_window, prior_success):
    client, c, _ = _setup(tmp_path)
    window = {}
    if with_window:
        client.head.update(since_seq=1, since_start_seq=1)
        window = {"nav_binding_id": client.head["bindingId"], "nav_start_seq": 1, "nav_start_request_seq": 1}
    reader = PageReader(c, _TAB)
    async with c.browser_read_lock:
        if prior_success:
            await reader.pair(window, lambda: None)
        client.fail_listing = True
        with pytest.raises(InvalidObservation):
            await reader.pair(window, lambda: None)
        assert reader.last is None and _TAB not in c.source_observations
        client.fail_listing = False
        client.head["routeKey"] = "f" * 32
        for _ in range(2):
            with pytest.raises(InvalidObservation):
                await reader.pair(window, lambda: None)
            assert reader.last is None and _TAB not in c.source_observations


async def test_capture_reconnect_to_legacy_cannot_borrow_previous_cards_or_read_cached_rows(tmp_path):
    first, c, pool = _setup(tmp_path)
    async with c.browser_read_lock:
        await PageReader(c, _TAB).pair({}, lambda: None)
        source = SourceRead(c, _TAB)
        replacement = _Endpoint()
        replacement.legacy = True
        pool.primary = replacement
        with pytest.raises(WorkbenchError):
            await source.read_unlocked(CAPTURE, {"req_id": "cdp-api-1"})
    assert first.calls == ["cards", PROFILE, LIST]
    assert replacement.calls == ["cards"]


async def test_explicit_mcp_failure_cannot_trigger_legacy_retry(tmp_path):
    client, c, _ = _setup(tmp_path)
    async with c.browser_read_lock:
        await PageReader(c, _TAB).pair({}, lambda: None)
        with pytest.raises(WorkbenchError):
            await SourceRead(c, _TAB).read_unlocked(CAPTURE, {"req_id": "cdp-api-1"})
    assert client.calls == ["cards", PROFILE, LIST, CAPTURE]


@pytest.mark.parametrize("field", [
    "observation_version", "bindingId", "routeKey", "nav_binding_id", "nav_start_request_seq",
    "preferred_get_path", "observation_id", "observation", "candidates",
])
async def test_turn_evidence_cannot_enter_tools_recordings_or_resealed_steps(tmp_path, field):
    client, _, pool = _setup(tmp_path)
    injected = {field: "a" * 32}
    result = await pool.call_tool(PROFILE, injected)
    assert result.success is False and not client.calls
    with pytest.raises(ValidationError):
        TeachingStep.model_validate({"kind": "click", "frame": 1, "frame_origin": "main", "control": 1, **injected})

    doc = _compile_single_submit_doc()
    validate_automation_document(doc, "b" * 64)
    revision = doc["revision"]
    body = revision["definition"]
    body["steps"][0].update(injected)
    revision["flow_ref"]["definition_digest"] = fingerprint(body, revision["lock"])
    with pytest.raises(FlowError, match="invalid_automation_document"):
        validate_automation_document(doc, "b" * 64)


def test_automation_structural_controls_do_not_reserve_business_input_names():
    doc = _compile_single_submit_doc()
    revision = doc["revision"]
    body = revision["definition"]
    body["inputs"] = {"stream_id": {"type": "string"}}
    revision["flow_ref"]["definition_digest"] = fingerprint(body, revision["lock"])
    validate_automation_document(doc, "b" * 64)
    doc["edit_meta"] = {"observation": {"bindingId": "a" * 32}}
    with pytest.raises(FlowError, match="invalid_automation_document"):
        validate_automation_document(doc, "b" * 64)
