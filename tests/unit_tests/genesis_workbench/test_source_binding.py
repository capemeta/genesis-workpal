"""Source selection is local to the authenticated tab, owner and turn."""

from dataclasses import replace
import json
from pathlib import Path

import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.live_source_hydration import hydrate_page_tap_api_sources
from jiuwenswarm.genesis_workbench.page_observation import CAPTURE, InvalidObservation, PageReader, classify
from jiuwenswarm.genesis_workbench.source_binding import SourceRead, project_sequences, select_record
from jiuwenswarm.genesis_workbench.task_execution import validate_sources
from jiuwenswarm.genesis_workbench.task_planning import BrowserRead, SourceContractError, TaskIntent, api_catalog
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

from tests.unit_tests.genesis_workbench.test_page_observation import candidate, header

_TAB = "tab_" + "a" * 32
_OTHER = "tab_" + "c" * 32
_ORIGIN = "https://example.test"


def record(n: int = 1) -> dict:
    return {**candidate(n), "queryScopeDigest": "1" * 32, "fixedFiltersDigest": "2" * 64}


def setup(tmp_path: Path, rows: list[dict], *, override: dict | None = None):
    calls = []

    async def read(tab, name, args):
        assert c.browser_read_lock.locked()
        args.check()
        calls.append((tab, name, dict(args)))
        data = {
            "ok": True, "observation_version": 1, "reqId": args["req_id"], "bindingId": args["bindingId"],
            "routeKey": args["routeKey"], "documentGeneration": args["expected_document_generation"],
            "queryGeneration": args["expected_query_generation"], "startSeq": args["expected_start_seq"],
            "records": [{"id": 1}], "source_url": _ORIGIN + "/orders", **(override or {}),
        }
        return True, json.dumps(data)

    c = WorkbenchTurnEventCollector(
        tmp_path, "app", "App", "guided_auto", context_tab_id=_TAB, allowed_origins=[_ORIGIN],
        read_targets={"app": [_ORIGIN]}, read_target_tabs={_TAB: "app", _OTHER: "app"},
        runtime_permissions=frozenset(("read_api_data", "fetch_paginated")), read_observation=read,
        turn_id="turn", owner_key="a" * 64,
    )
    for tab in (_TAB, _OTHER):
        proof = classify(PageReader(c, tab).scope, header(), rows)
        c.source_observations[tab] = replace(proof, taps=("api-1",), origin=_ORIGIN)
    return c, calls


def sequence() -> list[dict]:
    rows = [{**record(i), "method": "POST", "currentQuery": i == 2} for i in (3, 1, 2)]
    for n, row in enumerate(rows):
        row["startSeq"] = n + 1
    rows[-1]["observed_ids"] = [item["reqId"] for item in rows]
    return rows


def test_ordered_sequence_cannot_be_read_as_a_single_page_or_shortened(tmp_path):
    rows = sequence()
    c, _ = setup(tmp_path, rows)
    catalog = api_catalog(_TAB, rows, [])
    assert len(project_sequences(c, _TAB, catalog, full=False)) == 1
    catalog = project_sequences(c, _TAB, catalog, full=True)
    assert len(catalog) == 2
    chain = catalog[1]
    assert chain["observationOnly"] and not chain["paginatable"] and chain["reqId"] == "cdp-api-3"
    read = BrowserRead(kind="api", tab_id=_TAB, req_id=chain["reqId"], all_pages=False,
                       observed_page_ids=chain["observed_page_ids"], scope_filters={})
    plan = TaskIntent.model_construct(route="data", goals=[], sources=[read], full_scope=True)
    validate_sources(plan, c, [], catalog)
    for ids in ([], ["cdp-api-1"], ["cdp-api-2", "cdp-api-1"], ["cdp-api-1", "cdp-api-1"]):
        bad = read.model_copy(update={"observed_page_ids": ids})
        with pytest.raises(SourceContractError):
            validate_sources(plan.model_copy(update={"sources": [bad]}), c, [], catalog)
    with pytest.raises(WorkbenchError):
        select_record(c.source_observations[_TAB], {"req_id": chain["reqId"]})


@pytest.mark.parametrize("patch", [
    {"queryGeneration": 5}, {"startSeq": 4}, {"urlPath": "/other"}, {"currentQuery": True},
    {"truncated": True}, {"observed_ids": []}, {"queryScopeDigest": "q" * 32},
])
def test_malformed_chains_fail_as_a_unit(patch):
    rows = sequence()
    rows[0].update(patch)
    with pytest.raises(InvalidObservation):
        classify((), header(), rows)


@pytest.mark.parametrize("override", [
    {"bindingId": "0" * 32}, {"routeKey": "z"}, {"documentGeneration": False}, {"queryGeneration": True},
    {"source_url": _ORIGIN + "/wrong"}, {"reqId": "cdp-api-999"}, {"ok": False}, {"startSeq": True},
])
async def test_receipt_cannot_replace_the_original_source(tmp_path, override):
    c, calls = setup(tmp_path, [record()], override=override)
    async with c.browser_read_lock:
        with pytest.raises(WorkbenchError):
            await SourceRead(c, _OTHER).read_unlocked(CAPTURE, {"req_id": "cdp-api-1"})
    assert len(calls) == 1 and calls[0][:2] == (_OTHER, CAPTURE)


async def test_evicted_slot_cannot_be_reopened_for_publication(tmp_path):
    c, calls = setup(tmp_path, [record()])
    bound = SourceRead(c, _OTHER)
    async with c.browser_read_lock:
        await bound.read_unlocked(CAPTURE, {"req_id": "cdp-api-1"})
        c.source_observations.pop(_OTHER)
    with pytest.raises(WorkbenchError):
        await bound.verify()
    assert len(calls) == 1


async def test_secondary_replacement_uses_its_own_page_and_does_not_mutate_first_source_on_failure(tmp_path):
    c, calls = setup(tmp_path, [record()])
    sources = [BrowserRead(kind="api", tab_id=tab, all_pages=True, req_id="api-1", scope_filters={})
               for tab in (_TAB, _OTHER)]
    entries = [{**record(), "source": "page_tap", "reqId": "api-1", "tab_id": s.tab_id} for s in sources]
    intent = TaskIntent.model_construct(route="data", goals=[], sources=sources, full_scope=True)

    async def bind(url):
        return await hydrate_page_tap_api_sources(
            intent, entries, c, context_tab_id=_TAB, allowed_origins=[_ORIGIN], live_url=_ORIGIN + "/main",
            trial_requested=False, allow_reload=True, reference_urls={_OTHER: url},
        )

    with pytest.raises(WorkbenchError):
        await bind("https://other.test/main")
    assert all(src.req_id == "api-1" for src in sources)
    assert all(item["reqId"] == "api-1" for item in entries)
    updated, _, _ = await bind(_ORIGIN + "/other")
    assert [r.tab_id for r in updated.sources] == [_TAB, _OTHER]
    assert [call[2]["expected_url"] for call in calls[-2:]] == [_ORIGIN + "/main", _ORIGIN + "/other"]


@pytest.mark.parametrize("key", ["turn_id", "owner_key", "source_guard", "read_observation", "runtime_permissions"])
async def test_cannot_inherit_a_new_turn_or_replaced_authority(tmp_path, key):
    c, calls = setup(tmp_path, [record()])
    bound = SourceRead(c, _TAB)
    async with c.browser_read_lock:
        await bound.read_unlocked(CAPTURE, {"req_id": "cdp-api-1"})
    setattr(c, key, (lambda _tab: None) if key == "source_guard" else "changed")
    with pytest.raises(WorkbenchError):
        await bound.verify()
    assert len(calls) == 1


async def test_rebind_needs_explicit_filters_and_complete_unique_native_match(tmp_path):
    c, calls = setup(tmp_path, [record()])
    source = BrowserRead(kind="api", tab_id=_TAB, all_pages=True, req_id="api-1", scope_filters={})
    entry = {**record(), "source": "page_tap", "reqId": "api-1", "tab_id": _TAB}

    async def bind(read, trial=False):
        intent = TaskIntent.model_construct(route="data", goals=[], sources=[read], full_scope=True)
        return await hydrate_page_tap_api_sources(
            intent, [entry], c, context_tab_id=_TAB, allowed_origins=[_ORIGIN], live_url=_ORIGIN + "/page",
            trial_requested=trial, allow_reload=True,
        )

    updated, catalog, result = await bind(source)
    assert not result and updated.sources[0].req_id == catalog[0]["reqId"] == "cdp-api-1"
    assert source.req_id == entry["reqId"] == "api-1"
    assert calls[0][2]["verify_only"] and calls[0][2]["scope_filters"] == {}
    with pytest.raises(WorkbenchError):
        await bind(source, True)
    with pytest.raises(WorkbenchError):
        await bind(source.model_copy(update={"scope_filters": None}))
    proof = c.source_observations[_TAB]
    c.source_observations[_TAB] = replace(proof, complete=False)
    with pytest.raises(WorkbenchError):
        await bind(source)
    c.source_observations[_TAB] = replace(proof, records=proof.records * 2)
    with pytest.raises(WorkbenchError):
        await bind(source)
    assert len(calls) == 1
