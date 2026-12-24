import json
from hashlib import sha256
from pathlib import Path

from openpyxl import load_workbook
import pytest

from jiuwenswarm.genesis_workbench import datasets
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools


def _build_tools(session_dir, events=None):
    collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="orders",
        app_name="订单系统",
        exec_mode="read_only",
        allowed_origins=["https://orders.example.test"],
    )
    if events is not None:
        collector.emit = lambda event, payload: events.append((event, payload))
    return {tool.card.name: tool.func for tool in build_workbench_host_tools(collector)}


def test_verified_pagination_requires_all_pages_same_query_and_matching_total(tmp_path):
    def capture(page, row_count, *, scope="a" * 64, total_rows=5):
        saved, _, _ = datasets.save_dataset(
            tmp_path, json.dumps([{"id": f"{page}-{i}"} for i in range(row_count)]),
            name=f"page {page}", source_app_id="orders", source_url="https://example.com/orders.jsp",
            pages_fetched=1, source_kind="visible_table", source_tab_id="tab_" + "a" * 32,
            page_evidence={"page": page, "total_pages": 3, "total_rows": total_rows, "scope": scope},
        )
        return saved["dataset_id"]

    first, second, third = capture(1, 2), capture(2, 2), capture(3, 1)
    for batches, code in [
        ([first, second], "PAGINATION_INCOMPLETE"),
        ([first, second, capture(2, 1)], "PAGINATION_INCOMPLETE"),
        ([first, second, capture(3, 1, scope="b" * 64)], "PAGINATION_SCOPE_MISMATCH"),
        ([first, second, capture(3, 0)], "PAGINATION_ROW_COUNT_MISMATCH"),
    ]:
        with pytest.raises(WorkbenchError) as exc:
            datasets.combine_datasets(tmp_path, batches, name="All", verify_pagination=True)
        assert exc.value.code == code
    verified = datasets.combine_datasets(tmp_path, [third, first, second], name="All", verify_pagination=True)
    saved, rows = datasets.load_dataset(tmp_path, verified["dataset_id"])
    assert saved["coverage"] == {
        "status": "unknown", "captured_pages": 3, "captured_rows": 5, "reason": "PAGE_COUNTS_ONLY",
    }
    assert [row["id"] for row in rows] == ["1-0", "1-1", "2-0", "2-1", "3-0"]


async def test_named_datasets_remain_distinct_across_tool_lifetimes_and_export_preserves_source(tmp_path):
    tools = _build_tools(tmp_path / "current")
    capture = tools["workbench_register_records"]
    first = json.loads(await capture(
        '[{"id": "A1", "customer": "=1+1", "amount": 12, "nested": [{"api_key": "placeholder"}]}]',
        "https://orders.example.test/list?token=fake#ignored",
        3,
        dataset_name="订单",
    ))
    second = json.loads(await capture(
        '[{"id": "A2", "amount": 20, "shipping_status": "sent", "accessToken": "placeholder"}]',
        dataset_name="订单",
    ))
    assert first["ok"] and second["ok"]
    assert first["dataset_id"] != second["dataset_id"]
    assert Path(first["raw_json_path"]) != Path(second["raw_json_path"])
    records = json.loads(Path(first["raw_json_path"]).read_text(encoding="utf-8"))
    assert records == [{"id": "A1", "customer": "=1+1", "amount": 12, "nested": [{}]}]
    assert second["sample_records"] == [{"id": "A2", "amount": 20, "shipping_status": "sent"}]
    assert first["source_url"] == "https://orders.example.test/list"

    events = []
    tools = _build_tools(tmp_path / "current", events)
    listing = json.loads(await tools["workbench_list_datasets"](query="订单"))
    assert {item["dataset_id"] for item in listing["datasets"]} == {first["dataset_id"], second["dataset_id"]}
    assert all("sample_records" not in item and "raw_json_path" not in item for item in listing["datasets"])
    assert json.loads(await tools["workbench_export_excel"]())["code"] == "EXPORT_INPUT_REQUIRED"

    blocked = json.loads(await tools["workbench_export_excel"](
        records_json='[{"dept":"A","amount":10,"unit":"USD"},{"dept":"A","amount":20,"unit":"CNY"}]',
        group_by="dept", sum_fields=["amount"],
    ))
    assert blocked["code"] == "AGGREGATION_REQUIRES_DATASET" and not events
    result = json.loads(await tools["workbench_export_excel"](
        dataset_id=first["dataset_id"], title="=4+4",
    ))
    assert result["ok"] and result["dataset_id"] == first["dataset_id"]
    assert [payload["dataset_id"] for event, payload in events if event == "ui.artifact"] == [first["dataset_id"]]
    workbook = load_workbook(result["file_path"])
    try:
        detail = workbook["明细数据"]
        assert detail["A2"].value == "A1"
        assert detail["B2"].value == "=1+1" and detail["B2"].data_type == "s"
        assert detail["C2"].value == 12 and detail["C2"].data_type == "n"
        summary = dict((row[0], row[1]) for row in workbook["汇总统计"].values if row[0] is not None)
        assert summary["工作台数据集 ID"] == first["dataset_id"]
        assert summary["抓取页数"] == 3
        assert summary["来源地址"] == "https://orders.example.test/list"
        assert workbook["汇总统计"]["B1"].data_type == "s"
        assert all(cell.data_type != "f" for row in workbook["汇总统计"] for cell in row)
    finally:
        workbook.close()


async def test_dataset_tools_reject_invalid_source_input_and_foreign_ids_without_fallback(tmp_path):
    tools = _build_tools(tmp_path / "current")
    capture = tools["workbench_register_records"]
    assert json.loads(await capture("[1]"))["code"] == "INVALID_DATASET_RECORDS"
    assert json.loads(await capture('[{"amount": NaN}]'))["code"] == "INVALID_DATASET_RECORDS"
    assert json.loads(await capture("[]", "https://another.example.test"))["code"] == "DATASET_SOURCE_NOT_ALLOWED"
    assert json.loads(await capture("[]", "file:///tmp/list"))["code"] == "DATASET_SOURCE_NOT_ALLOWED"
    assert json.loads(await capture("[]", pages_fetched=0))["code"] == "INVALID_DATASET_PAGES"
    assert json.loads(await tools["workbench_list_datasets"]())["datasets"] == []

    foreign_capture = _build_tools(tmp_path / "another")["workbench_register_records"]
    foreign = json.loads(await foreign_capture('[{"id": "B"}]'))["dataset_id"]
    local = json.loads(await capture('[{"id": "A"}]'))["dataset_id"]
    export = tools["workbench_export_excel"]
    assert json.loads(await export(dataset_id=foreign))["code"] == "DATASET_UNAVAILABLE"
    assert json.loads(await export(dataset_id=f"../{foreign}"))["code"] == "INVALID_DATASET_ID"
    assert json.loads(await export(records_json="[]", dataset_id=local))["code"] == "AMBIGUOUS_EXPORT_INPUT"
    assert json.loads(await export(records_json="bad"))["code"] == "INVALID_EXPORT_RECORDS"
    assert json.loads(await export(records_json="[]"))["total_records"] == 0
    assert json.loads(await export())["code"] == "EXPORT_INPUT_REQUIRED"


async def test_combining_saved_pages_preserves_rows_exactly_and_persists_lineage(tmp_path):
    tools = _build_tools(tmp_path)
    register = tools["workbench_register_records"]
    first = json.loads(await register('[{"id":"A","count":1}]', dataset_name="第1页"))["dataset_id"]
    second = json.loads(await register('[{"id":"A","count":1},{"id":"B","count":2}]', dataset_name="第2页"))["dataset_id"]
    other = json.loads(await register('[{"different":"C"}]'))["dataset_id"]
    combine = tools["workbench_combine_datasets"]
    assert json.loads(await combine([first, first], "重复输入"))["code"] == "INVALID_COMBINE_INPUTS"
    assert json.loads(await combine([first, other], "列不一致"))["code"] == "DATASET_COLUMNS_MISMATCH"

    collector = WorkbenchTurnEventCollector(session_dir=tmp_path, app_id="orders", app_name="订单", exec_mode="read_only")
    combine_tool = next(tool for tool in build_workbench_host_tools(collector) if tool.card.name == "workbench_combine_datasets")
    combined = json.loads(await combine_tool.invoke({"dataset_ids": [first, second], "name": "两页汇总"}))
    metadata, records = datasets.load_dataset(tmp_path, combined["dataset_id"])
    assert metadata["input_dataset_ids"] == [first, second]
    assert metadata["pages_fetched"] == 2
    assert [row["id"] for row in records] == ["A", "A", "B"]
    assert json.loads(await combine([combined["dataset_id"], first], "重复第一页"))["code"] == "DATASET_INPUTS_OVERLAP"
    assert json.loads(await tools["workbench_analyze_dataset"](combined["dataset_id"], "计数"))["aggregation"]["row_count"] == 3


def test_combining_two_independent_captures_detects_the_same_visible_page(tmp_path):
    inputs = [
        datasets.save_dataset(
            tmp_path, '[{"id":"A"}]', name=name, source_app_id="orders",
            source_url="https://orders.example.test/list", pages_fetched=1, source_kind="visible_table",
            page_fingerprint=fingerprint,
        )[0]["dataset_id"]
        for name, fingerprint in [("第一页", "a" * 64), ("未完成翻页", "a" * 64), ("第二页", "b" * 64)]
    ]
    with pytest.raises(WorkbenchError) as exc:
        datasets.combine_datasets(tmp_path, inputs[:2], name="错误合并")
    assert exc.value.code == "DATASET_PAGE_REPEATED"
    combined = datasets.combine_datasets(tmp_path, [inputs[0], inputs[2]], name="独立页面")
    assert combined["total_records"] == 2


async def test_interrupted_dataset_publication_keeps_previous_records(tmp_path, monkeypatch):
    tools = _build_tools(tmp_path / "current")
    capture = tools["workbench_register_records"]
    saved = json.loads(await capture('[{"id": "A"}]', dataset_name="first"))
    original_rename = Path.rename

    def fail_dataset_publish(path, target):
        if path.name.startswith("ds_"):
            raise OSError("fixture failure while publishing dataset")
        return original_rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail_dataset_publish)
        assert json.loads(await capture('[{"id": "B"}]', dataset_name="incomplete"))["code"] == "DATASET_SAVE_FAILED"

    listing = json.loads(await tools["workbench_list_datasets"]())
    assert [item["dataset_id"] for item in listing["datasets"]] == [saved["dataset_id"]]
    assert not list(Path(saved["raw_json_path"]).parents[1].glob(".pending-*"))
    assert json.loads(await tools["workbench_export_excel"](dataset_id=saved["dataset_id"]))["dataset_id"] == saved["dataset_id"]


async def test_registered_tools_accept_omitted_optional_parameters(tmp_path):
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="订单系统", exec_mode="read_only",
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    capture = await tools["workbench_register_records"].invoke({"records_json": '[{"id": "A"}]'})
    saved = json.loads(capture)
    assert saved["ok"] and saved["pages_fetched"] == 1
    listing = await tools["workbench_list_datasets"].invoke({})
    assert json.loads(listing)["datasets"][0]["dataset_id"] == saved["dataset_id"]
    result = await tools["workbench_export_excel"].invoke({"dataset_id": saved["dataset_id"]})
    assert json.loads(result)["total_records"] == 1


async def test_dataset_size_limit_also_applies_after_json_normalization(tmp_path, monkeypatch):
    records = '[{"a":1e15}]'
    monkeypatch.setattr(datasets, "_MAX_BYTES", len(records))
    tools = _build_tools(tmp_path)
    assert json.loads(await tools["workbench_register_records"](records))["code"] == "DATASET_TOO_LARGE"
    assert json.loads(await tools["workbench_list_datasets"]())["datasets"] == []
def test_snapshot_evidence_and_saved_digest_survive_round_trip(tmp_path):
    proof = {
        "protocol": "snapshot_v1", "scope_digest": "a" * 64, "scope_fields": ["department"],
        "snapshot_digest": "b" * 64, "key_path": "record.key", "grain": "case",
        "page_rows": [1, 1], "received_rows": 2, "terminated": True,
        "key_digest": sha256(b'["001","002"]').hexdigest(),
    }

    def save(records, collection):
        return datasets.save_dataset(
            tmp_path, json.dumps(records), name="Cases", source_app_id="cases", source_url="https://cases.example/api",
            pages_fetched=2, source_kind="api_capture",
            coverage={"status": "complete", "channel": "api_capture", "captured_rows": 2},
            collection=collection,
        )

    rows = [{"record": {"key": "001"}}, {"record": {"key": "002"}}]
    meta, path, _ = save(rows, proof)
    assert meta["coverage"]["status"] == "complete"
    persisted, data = datasets.load_dataset(tmp_path, meta["dataset_id"])
    assert persisted["collection"] == proof and data == rows
    assert save([rows[0], rows[0]], proof)[0]["coverage"]["status"] == "unknown"
    assert save(rows, {**proof, "page_rows": [0, 2]})[0]["coverage"]["status"] == "unknown"
    assert save(rows, {**proof, "terminated": False})[0]["coverage"]["status"] == "unknown"
    path.write_text(json.dumps([rows[0], {"record": {"key": "003"}}]), encoding="utf-8")
    with pytest.raises(WorkbenchError, match="损坏"):
        datasets.load_dataset(tmp_path, meta["dataset_id"])
    assert meta["dataset_id"] not in {item["dataset_id"] for item in datasets.list_datasets(tmp_path)}
