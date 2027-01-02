"""Observation evidence must survive reloading without granting snapshot authority."""

import asyncio
import json

import pytest

from jiuwenswarm.genesis_workbench.analysis import analyze_dataset
from jiuwenswarm.genesis_workbench.datasets import load_dataset, save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError


def _observed(tmp_path, size=3, changes=None):
    coverage = {
        "channel": "api_capture", "scope_digest": "a" * 64,
        "traversal": "exhausted", "passes": 2, "status": "unknown",
        "consistency": "matched", "distinct_keys": size, "missing_keys": 0,
        "duplicate_keys": 0, "reason": "FULL_SCOPE_UNVERIFIED", "issues": [],
    }
    coverage.update(changes or {})
    return save_dataset(
        tmp_path, json.dumps([{"id": n} for n in range(size)]), name="fixture",
        source_app_id="orders", source_url="https://fixture.test/orders",
        pages_fetched=3, source_kind="api_capture", coverage=coverage,
    )


def test_repeat_observation_is_not_a_snapshot(tmp_path):
    meta, _, _ = _observed(tmp_path)
    saved, _ = load_dataset(tmp_path, meta["dataset_id"])
    assert saved["coverage"]["consistency"] == "matched"
    assert saved["coverage"]["status"] == "unknown"
    assert analyze_dataset(tmp_path, meta["dataset_id"], "Rows")["derivation"]["status"] == "unverified"


@pytest.mark.parametrize("changes", [
    {"duplicate_keys": 1, "distinct_keys": 2}, {"scope_digest": None}, {"passes": 1},
    {"traversal": "interrupted"}, {"issues": ["COLLECTION_AUTH_EXPIRED"]}, {"expected_rows": 1},
])
def test_contradictory_observation_cannot_claim_match(tmp_path, changes):
    meta, _, _ = _observed(tmp_path, changes=changes)
    assert meta["coverage"].get("consistency") != "matched"


def test_partial_chunks_are_recoverable_but_never_published_as_complete(tmp_path):
    meta, path, _ = _observed(tmp_path, 3001, {
        "status": "partial", "traversal": "interrupted", "consistency": "unchecked", "passes": 1,
        "issues": ["COLLECTION_INTERRUPTED"], "reason": "COLLECTION_INTERRUPTED",
    })
    saved, records = load_dataset(tmp_path, meta["dataset_id"])
    assert len(records) == 3001 and saved["coverage"]["issues"] == ["COLLECTION_INTERRUPTED"]
    assert saved["coverage"]["status"] == "partial"
    chunks = sorted(path.parent.glob("batch-*.json"))
    assert len(chunks) > 1
    chunks[1].write_bytes(chunks[0].read_bytes())
    with pytest.raises(WorkbenchError, match=".*"):
        load_dataset(tmp_path, meta["dataset_id"])


@pytest.mark.parametrize("changed,numeric_ids", [(False, False), (True, False), (False, True)])
async def test_export_comparison_has_observed_verdict_without_granting_full_scope(tmp_path, changed, numeric_ids):
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    events = []
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
        emit=lambda event, payload: events.append((event, payload)), requested_full_scope=True,
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    rows = [{"id": 1 if numeric_ids else "1", "name": "Book"}, {"id": 2 if numeric_ids else "2", "name": "Pen"}]
    source, _, _ = save_dataset(
        tmp_path, json.dumps(rows), name="Orders", source_app_id="orders",
        source_url="https://fixture.test/orders", pages_fetched=1, source_kind="api_capture",
    )
    collector.emit_collection(source, required_full=True)
    path = tmp_path / "export.csv"
    path.write_text("id,item\n2,Pen\n1," + ("Box" if changed else "Book"))
    file = json.loads(await tools["workbench_import_downloaded_file"].invoke({
        "file_path": str(path), "dataset_name": "File",
    }))
    comparison = json.loads(await tools["workbench_reconcile_datasets"].invoke({
        "left_id": source["dataset_id"], "right_id": file["dataset_id"], "left_key": "id", "right_key": "id",
        "value_fields": [{"left": "name", "right": "item", "type": "text"}],
    }))
    assert comparison["derivation"]["status"] == "unverified"
    assert events[-1][1]["coverage"]["reason"] == (
        "OBSERVED_DIFFERENCES" if changed or numeric_ids else "OBSERVED_AGREEMENT"
    )
    assert collector.full_scope_unverified and collector.calculation_pending
    assert load_dataset(tmp_path, file["dataset_id"])[0]["coverage"]["file_digest"]


async def test_page_traversal_requires_additional_permission(tmp_path):
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    calls = []

    async def check():
        return None

    async def read(tool, args):
        calls.append(tool)
        return False, ""

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
        check_runtime_access=check, runtime_permissions=frozenset(["read_api_data"]),
        browser_snapshot_available=True, allowed_origins=["https://fixture.test"], read_registered_browser=read,
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    result = json.loads(await tools["workbench_capture_api_dataset"].invoke({
        "req_id": "r1", "dataset_name": "Orders", "fetch_all_pages": True,
    }))
    assert calls == []
    assert result["code"] == "WORKBENCH_REPLAY_NOT_ALLOWED"


def _bind_native(collector, read, *, method="GET"):
    from jiuwenswarm.genesis_workbench.page_observation import NativeRecord, PageReader, TargetObservation

    async def observe(tab, name, args):
        assert tab == collector.context_tab_id
        if args.get("verify_only"):
            data = {"ok": True}
        else:
            ok, raw = await read(name, args)
            if not ok:
                return False, raw
            data = json.loads(raw)
        return True, json.dumps({
            **data, "observation_version": 1, "bindingId": "binding", "routeKey": "route",
            "reqId": "fresh", "documentGeneration": 1, "queryGeneration": 2, "startSeq": 3,
        })

    collector.read_observation = observe
    collector.runtime_permissions = frozenset({"read_api_data", "fetch_paginated"})
    tab = collector.context_tab_id
    collector.source_observations[tab] = TargetObservation(
        PageReader(collector, tab).scope, "binding", "route", 1, 2, 1, True, True, ("fresh",),
        (NativeRecord("fresh", 3, 2, "a" * 64, "b" * 64, method, "/orders", "rows", True, True, ()),),
        origin="https://fixture.test",
    )


@pytest.mark.parametrize("fault", [
    "different_tab", "different_scope", "changed", "stable", "unchecked", "post", "implicit", "legacy",
    "missing_filters", "large", "duplicate_key", "same_turn", "stale_sql", "denied", "other_failure",
])
async def test_recovery_restarts_from_origin_and_checks_previous_observations(tmp_path, fault):
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    tab = "tab_" + "a" * 32
    url = "https://fixture.test/orders"
    scope = "d" * 64
    previous, _, _ = save_dataset(
        tmp_path, '[{"id":1,"name":"Book"}]', name="Interrupted", source_app_id="orders",
        source_url=url, pages_fetched=1, source_kind="api_capture", source_tab_id=tab,
        coverage={"status": "partial", "channel": "api_capture", "scope_digest": scope,
                  "issues": ["COLLECTION_INTERRUPTED"], "reason": "COLLECTION_INTERRUPTED"},
    )
    calls = []

    async def read(tool, args):
        calls.append(args)
        return True, json.dumps({
            "ok": True, "source_url": url, "pages_fetched": 2,
            "records": [{"id": 2}, {"id": 1, "name": "Pen" if fault == "changed" else "Book"}],
            "coverage": {"channel": "api_capture", "status": "unknown", "consistency": "unchecked" if fault == "unchecked" else "matched",
                         "passes": 2, "issues": [], "traversal": "exhausted", "reason": "FULL_SCOPE_UNVERIFIED",
                         "distinct_keys": 2, "missing_keys": 0, "duplicate_keys": 0,
                         "scope_digest": "b" * 64 if fault == "different_scope" else scope},
        })

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
        context_tab_id="tab_" + "c" * 32 if fault == "different_tab" else tab,
        allowed_origins=["https://fixture.test"], browser_snapshot_available=True, read_registered_browser=read,
    )
    old_id = previous["dataset_id"]
    if fault in {"same_turn", "stale_sql", "other_failure"}:
        collector.emit_collection(previous, required_full=True)
        if fault == "stale_sql":
            collector.evidence.results["old"] = {
                "source_kind": "sql_query", "dataset_id": "old", "input_dataset_ids": [old_id],
            }
        if fault == "other_failure":
            collector.fail_collection("COLLECTION_TIMEOUT", required_full=True)
    elif fault != "implicit":
        collector.user_turn_prompt = f"重采 {old_id}"
    if fault != "legacy":
        _bind_native(collector, read, method="POST" if fault == "post" else "GET")
    if fault == "denied":
        async def deny(ids):
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "denied")

        collector.authorize_dataset_sources = deny
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    args = {
        "req_id": "fresh", "dataset_name": "Orders", "fetch_all_pages": True,
        "record_key": ["id", "id"] if fault == "duplicate_key" else "id",
        "retry_dataset_id": old_id, "max_pages": 51 if fault == "large" else 50,
    }
    if fault != "missing_filters":
        args["scope_filters"] = {}
    result = json.loads(await tools["workbench_capture_api_dataset"].invoke(args))
    assert collector.full_scope_unverified
    if fault in {"different_tab", "implicit", "post", "legacy", "large", "missing_filters", "duplicate_key", "denied"}:
        assert not calls and not result["ok"] and collector.hard_collection_failure
        return
    assert calls[0]["expected_scope_digest"] == scope
    if fault == "different_scope":
        assert result["code"] == "COLLECTION_SCOPE_MISMATCH"
        return
    saved, rows = load_dataset(tmp_path, result["dataset_id"])
    assert len(rows) == 2 and saved["dataset_id"] != previous["dataset_id"]
    expected = {"changed": "changed", "unchecked": "unchecked"}.get(fault, "matched")
    assert saved["coverage"]["previous_rows"] == expected
    assert collector.can_deliver_observed_review is (fault in {"stable", "same_turn"})
    if fault == "same_turn":
        assert set(collector.effective_sources) == {result["dataset_id"]}
        assert old_id in collector.evidence.sources
        assert set(collector.delivery_sources) == {result["dataset_id"]}
        assert not collector.collection_failure_reason
    assert saved["coverage"]["status"] != "complete"
    assert len(load_dataset(tmp_path, previous["dataset_id"])[1]) == 1

@pytest.mark.parametrize("stop", ["complete", "cancel", "seal", "revoke", "second_interruption"])
async def test_retry_reserves_predecessor_across_awaits(tmp_path, stop):
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    tab = "tab_" + "a" * 32
    events, calls = [], []
    started, release = asyncio.Event(), asyncio.Event()
    collector = WorkbenchTurnEventCollector(
        tmp_path, "orders", "Orders", "guided_auto", context_tab_id=tab,
        allowed_origins=["https://fixture.test"], browser_snapshot_available=True,
        emit=lambda name, payload: events.append((name, payload)),
    )
    scope = "c" * 64
    source = "https://fixture.test/orders"

    async def read(name, args):
        calls.append(args)
        if len(calls) == 2:
            started.set()
            await release.wait()
        partial = len(calls) == 1 or stop == "second_interruption" and len(calls) == 2
        return True, json.dumps({
            "ok": True, "source_url": source, "pages_fetched": 1, "records": [{"id": 1}],
            "coverage": {
                "channel": "api_capture", "scope_digest": scope, "distinct_keys": 1, "missing_keys": 0,
                "duplicate_keys": 0, "status": "partial" if partial else "unknown",
                "traversal": "interrupted" if partial else "exhausted", "passes": 1 if partial else 2,
                "consistency": "unchecked" if partial else "matched",
                "issues": ["COLLECTION_INTERRUPTED"] if partial else [],
                "reason": "COLLECTION_INTERRUPTED" if partial else "FULL_SCOPE_UNVERIFIED",
            },
        })

    collector.read_registered_browser = read
    _bind_native(collector, read)
    tool = next(t for t in build_workbench_host_tools(collector) if t.card.name == "workbench_capture_api_dataset")
    args = {"req_id": "fresh", "dataset_name": "Orders", "fetch_all_pages": True, "record_key": "id",
            "scope_filters": {}}
    first = json.loads(await tool.invoke({**args, "max_pages": 3, "max_records": 20}))
    previous = first["dataset_id"]
    assert collector.hard_collection_failure
    retry = {**args, "retry_dataset_id": previous}
    if stop == "second_interruption":
        retry["max_pages"] = 2
    winner = asyncio.create_task(tool.invoke(retry))
    try:
        await asyncio.wait_for(started.wait(), 3)
        rival = json.loads(await asyncio.wait_for(tool.invoke(retry), 2))
        assert rival["code"] == "DATASET_BUSY" and len(calls) == 2
        assert calls[-1]["max_pages"] == (2 if stop == "second_interruption" else 3)
        assert calls[-1]["max_records"] == 20
        if stop == "cancel":
            winner.cancel()
        if stop == "seal":
            from jiuwenswarm.genesis_workbench.collection_state import CollectionState

            collector.collections.seal()
            collector.collections = CollectionState()
        if stop == "revoke":
            async def revoke(ids):
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "denied")

            collector.authorize_dataset_sources = revoke
    finally:
        release.set()
    if stop in {"cancel", "seal"}:
        with pytest.raises(asyncio.CancelledError if stop == "cancel" else WorkbenchError):
            await winner
    else:
        result = json.loads(await winner)
        if stop == "revoke":
            assert not result["ok"] and collector.dataset_access_denied
        elif stop == "second_interruption":
            assert collector.hard_collection_failure
            intermediate = result["dataset_id"]
            assert not json.loads(await tool.invoke({**retry, "retry_dataset_id": intermediate}))["ok"]
            retry["max_pages"] = 50
            result = json.loads(await tool.invoke(retry))
            assert calls[-1]["max_pages"] == 2
        if stop != "revoke":
            assert collector.can_deliver_observed_review
            assert set(collector.effective_sources) == {result["dataset_id"]}
            assert not json.loads(await tool.invoke(retry))["ok"]
            assert len(calls) == (3 if stop == "second_interruption" else 2)
            return
    assert set(collector.evidence.sources) == {previous}
    assert len([1 for name, data in events if name == "ui.collection" and data.get("dataset_id")]) == 1
    assert not collector.collections.order if stop == "seal" else collector.collections.blocked


@pytest.mark.parametrize("old,new,key,expected", [
    ([{"id": 1}], [{"id": "1"}], "id", "changed"),
    ([{"id": 1}], [{"id": 1}, {"id": 1}], "id", "unchecked"),
    ([{"id": 1}], [{"id": True}], "id", "unchecked"),
    ([{"id": 1}], [{"id": "[REDACTED]"}], "id", "unchecked"),
    ([{"id": 1}], [{"id": 1}], ["id", "id"], "unchecked"),
    ([{"id": 1, "v": 2}], [{"id": 1, "v": 3}], "id", "changed"),
    ([{"id": 1, "k": 2}], [{"k": 2, "id": 1}, {"id": 1, "k": 3}], ["id", "k"], "matched"),
    ([], [{"id": 1}], "id", "unchecked"),
])
def test_retry_compares_every_observed_field(old, new, key, expected):
    from jiuwenswarm.genesis_workbench.datasets import compare_recovered_rows

    assert compare_recovered_rows(old, new, key) == expected


def test_retry_rejects_ambiguous_key_identity():
    from jiuwenswarm.genesis_workbench.datasets import compare_recovered_rows

    with pytest.raises(WorkbenchError, match=".*") as failure:
        compare_recovered_rows([{"a.b": 1}], [{"a": {"b": 1}}], "a.b")
    assert failure.value.code == "AMBIGUOUS_FIELD_PATH"



def test_bulk_registered_rows_preserve_raw_json_path(tmp_path):
    rows = [{"i": n} for n in range(2001)]
    _, path, _ = save_dataset(
        tmp_path, json.dumps(rows), name="registered", source_app_id="local", source_url="", pages_fetched=1,
    )
    assert json.loads(path.read_bytes()) == rows
