"""Observation evidence must survive reloading without granting snapshot authority."""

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


@pytest.mark.parametrize("fault", ["different_tab", "different_scope", "changed", "stable"])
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
            "coverage": {"channel": "api_capture", "status": "unknown", "consistency": "matched",
                         "passes": 2, "issues": [], "traversal": "exhausted", "reason": "FULL_SCOPE_UNVERIFIED",
                         "distinct_keys": 2, "missing_keys": 0, "duplicate_keys": 0,
                         "scope_digest": "b" * 64 if fault == "different_scope" else scope},
        })

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
        context_tab_id="tab_" + "c" * 32 if fault == "different_tab" else tab,
        allowed_origins=["https://fixture.test"], browser_snapshot_available=True, read_registered_browser=read,
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    result = json.loads(await tools["workbench_capture_api_dataset"].invoke({
        "req_id": "fresh", "dataset_name": "Orders", "fetch_all_pages": True, "record_key": "id",
        "scope_filters": {}, "retry_dataset_id": previous["dataset_id"],
    }))
    assert collector.full_scope_unverified
    if fault == "different_tab":
        assert not calls and result["code"] == "COLLECTION_SCOPE_MISMATCH"
        return
    assert calls[0]["expected_scope_digest"] == scope
    if fault == "different_scope":
        assert result["code"] == "COLLECTION_SCOPE_MISMATCH"
        return
    saved, rows = load_dataset(tmp_path, result["dataset_id"])
    assert len(rows) == 2 and saved["dataset_id"] != previous["dataset_id"]
    assert saved["coverage"]["previous_rows"] == ("changed" if fault == "changed" else "matched")
    assert saved["coverage"]["status"] != "complete"
    assert len(load_dataset(tmp_path, previous["dataset_id"])[1]) == 1


def test_bulk_registered_rows_preserve_raw_json_path(tmp_path):
    rows = [{"i": n} for n in range(2001)]
    _, path, _ = save_dataset(
        tmp_path, json.dumps(rows), name="registered", source_app_id="local", source_url="", pages_fetched=1,
    )
    assert json.loads(path.read_bytes()) == rows
