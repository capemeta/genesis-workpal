"""DOM observation contracts must not authorize verified scope."""

from copy import deepcopy

import pytest

from jiuwenswarm.genesis_workbench.task_planning import BrowserRead
from jiuwenswarm.genesis_workbench.workbench_toolset import _dom_limit_notice

LAYOUT = {
    "region": {"by": "id", "value": "orders"},
    "samples": [{"by": "id", "value": "first"}, {"by": "id", "value": "last"}],
    "fields": [
        {"by": "class", "value": "code", "name": "code", "cardinality": "one"},
        {"by": "class", "value": "note", "name": "note", "cardinality": "optional"},
        {"by": "class", "value": "tags", "name": "tags", "cardinality": "many"},
    ],
}
PLAN = {"kind": "dom", "tab_id": "tab_" + "a" * 32, "all_pages": True, "record_layout": LAYOUT,
        "record_key": "code", "required_headers": ["code", "note", "tags"]}


def test_bind_dom_read():
    source = BrowserRead.model_validate(PLAN)
    assert source.dom_plan().model_dump(exclude_none=True)["record_layout"] == LAYOUT
    for patch in ({"kind": "api", "req_id": "x", "required_headers": []}, {"record_key": "note"},
                  {"table_index": 1}, {"record_key": None}, {"record_key": ["code", "code"]},
                  {"record_layout": {**LAYOUT, "row": {"by": "tag", "value": "div"}}},
                  {"record_layout": {**LAYOUT, "samples": LAYOUT["samples"][:1] * 2}},
                  {"required_headers": ["unknown"]}):
        with pytest.raises(ValueError):
            BrowserRead.model_validate({**PLAN, **patch})


def test_check_receipt():
    plan = BrowserRead.model_validate(PLAN).dom_plan()
    receipt = {"mode": "detail", "records": [{"code": "A", "note": None, "tags": []}], "pages_fetched": 1,
               "columns": ["code", "note", "tags"], "record_evidence": {"matched": 1, "excluded": 2, "examined": 3},
               "coverage": {"status": "unknown", "captured_rows": 1, "captured_pages": 1, "distinct_keys": 1,
                            "duplicate_keys": 0, "missing_keys": 0, "reason": "FULL_SCOPE_UNVERIFIED"}}
    plan.check_receipt(receipt, "detail", None)
    for k, v in (("record_evidence", {}), ("coverage", {"status": "complete"}), ("columns", ["code"]),
                 ("records", [{"code": "A", "note": None, "tags": "B"}]), ("records", [])):
        with pytest.raises(ValueError):
            plan.check_receipt({**receipt, k: v}, "detail", None)
    duplicate = deepcopy(receipt)
    duplicate["records"] *= 2
    duplicate["record_evidence"].update(matched=2, examined=4)
    duplicate["coverage"].update(captured_rows=2, distinct_keys=2)
    with pytest.raises(ValueError):
        plan.check_receipt(duplicate, "detail", None)


def test_host_rechecks_predicted_and_actual_limits():
    args = {"mode": "detail", "max_pages": 200, "max_records": 10000}
    for key, n in (("expected_pages", 200), ("expected_rows", 10000)):
        response = {"coverage": {"status": "complete", key: n}}
        assert _dom_limit_notice(response, args)["reason"] == "DOM_LIMIT_PREDICTED"
    assert _dom_limit_notice({"error": "COLLECTION_TIMEOUT"}, args)["reason"] == "COLLECTION_TIMEOUT"
    assert _dom_limit_notice({"records": ["量" * 1048576]}, args)["reason"] == "API_CAPTURE_LIMIT"


async def test_dom_tool_validates_before_publishing_and_shows_bounded_preview(tmp_path):
    import json

    from jiuwenswarm.genesis_workbench.datasets import list_datasets
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    origin = "https://orders.example.test"
    events = []
    rows = [{"code": str(i), "note": None, "tags": []} for i in range(5)]
    data = {"source_url": origin + "/list", "columns": ["code", "note", "tags"], "records": rows,
            "record_evidence": {"examined": 6, "matched": 5, "excluded": 1}}

    async def browser(name, args):
        assert name == "workbench_read_visible_table" and args["record_layout"] == LAYOUT
        return "error" not in data, json.dumps(data)

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
        allowed_origins=[origin], browser_snapshot_available=True, read_registered_browser=browser,
        read_targets={"orders": [origin]}, emit=lambda event, detail: events.append((event, detail)),
    )
    tool = next(x for x in build_workbench_host_tools(collector) if x.card.name == "workbench_capture_visible_table")
    args = {"dataset_name": "Orders", "record_layout": LAYOUT, "record_key": "code"}
    result = json.loads(await tool.invoke(args))
    assert result["sample_records"] == [rows[0], rows[2], rows[4]]
    assert result["record_evidence"] == data["record_evidence"]
    data["record_evidence"]["matched"] = 4
    rejected = json.loads(await tool.invoke(args))
    assert not rejected["ok"] and rejected["code"] == "CAPTURE_METADATA_CONFLICT"
    data.clear()
    data.update(error="TABLE_ROWS_UNSUPPORTED", position=3, text="irrelevant")
    assert not json.loads(await tool.invoke(args))["ok"]
    assert events[-1][1]["coverage"]["issue"] == {"page": 1, "position": 3}
    assert "irrelevant" not in str(events)
    assert len(list_datasets(tmp_path)) == 1 and collector.full_scope_unverified


def test_plain_dom_observations_bind_keys_headers_and_frame():
    plain = {k: v for k, v in PLAN.items() if k != "record_layout"}
    plan = BrowserRead.model_validate({
        **plain, "all_pages": False, "frame_id": "frame_1", "required_headers": ["code"],
    }).dom_plan()
    assert plan.browser_args()["record_key"] == "code"
    receipt = {"frame_id": "frame_1", "records": [{"code": "A"}]}
    plan.check_receipt(receipt, "detail", None)
    for patch in ({"frame_id": "frame_2"}, {"records": []}, {"records": [{"x": "A"}]},
                  {"records": [{"code": ""}]}, {"records": receipt["records"] * 2}):
        with pytest.raises(ValueError):
            plan.check_receipt({**receipt, **patch}, "detail", None)


def test_counts_without_empty_state_evidence_cannot_report_zero_or_hide_duplicates():
    from jiuwenswarm.genesis_workbench.errors import WorkbenchError
    from jiuwenswarm.genesis_workbench.workbench_toolset import _count_observation

    limits = {"max_records": 10000, "max_pages": 200}
    for counts in ({"captured_rows": 0}, {"captured_rows": 5, "duplicate_keys": 1,
                                           "missing_keys": 0, "distinct_keys": 4}):
        reply = {"records": [], "pages_fetched": 1, "mode": "count", "coverage": {
            **counts, "status": "complete", "reason": "FULL_SCOPE_UNVERIFIED",
        }}
        with pytest.raises(WorkbenchError) as error:
            _count_observation(None, reply, "count", "orders", limits)
        assert error.value.code == "CAPTURE_METADATA_CONFLICT"
