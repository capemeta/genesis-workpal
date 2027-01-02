import json
from docx import Document
import pytest

from jiuwenswarm.genesis_workbench.analysis import analyze_dataset, build_chart_spec
from jiuwenswarm.genesis_workbench.datasets import load_dataset, save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.workbench_context_rail import WorkbenchContextRail
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools


async def test_browser_capture_counts_chart_and_word_share_committed_records(tmp_path):
    records = [
        {"业务类型": "审批", "预约时间": "2026-03-02 12:45"},
        {"业务类型": "许可", "预约时间": "2026/03/08"},
        {"业务类型": "审批", "预约时间": "2026年3月9日"},
        {"业务类型": "许可", "预约时间": "2026-02-30"},
    ]
    calls = []

    async def read_browser(name, args):
        assert name == "workbench_read_visible_table"
        calls.append(args)
        return True, json.dumps({"source_url": "https://orders.example.test/list", "records": records})

    events = []
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
        browser_snapshot_available=True, read_registered_browser=read_browser,
        read_targets={"orders": ["https://orders.example.test"]},
        emit=lambda event, payload: events.append((event, payload)),
    )
    from dataclasses import replace
    from jiuwenswarm.genesis_workbench.collection_state import CollectionState

    denied = replace(collector, collections=CollectionState())
    capture = next(t for t in build_workbench_host_tools(denied) if t.card.name == "workbench_capture_visible_table")
    unauthorized = json.loads(await capture.invoke({"target_app_id": "foreign", "dataset_name": "不可访问"}))
    assert unauthorized["code"] == "TARGET_NOT_AUTHORIZED" and denied.inputs_blocked
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    capture = tools["workbench_capture_visible_table"]
    source = json.loads(await capture.invoke({"dataset_name": "当前预约", "required_headers": ["预约时间"]}))
    assert source["total_records"] == 4 and source["pages_fetched"] == 1
    assert calls == [{"required_headers": ["预约时间"]}]
    stats = json.loads(await tools["workbench_analyze_dataset"].invoke({
        "dataset_id": source["dataset_id"], "name": "预约周统计",
        "group_column": "业务类型", "date_column": "预约时间", "time_bucket": "week",
    }))
    result_id = stats["dataset_id"]
    assert stats["input_dataset_ids"] == [source["dataset_id"]]
    assert stats["aggregation"]["excluded_count"] == 1
    assert stats["summary"]["peak_count"] == 2 and stats["summary"]["peak_periods"] == ["2026-03-02"]
    assert load_dataset(tmp_path, result_id)[1] == [
        {"period": "2026-03-02", "group": "审批", "count": 1},
        {"period": "2026-03-02", "group": "许可", "count": 1},
        {"period": "2026-03-09", "group": "审批", "count": 1},
    ]

    chart_tool = tools["workbench_render_chart"]
    assert json.loads(await chart_tool.invoke({"dataset_id": result_id}))["records_included"] == 3
    chart_event = next(payload for kind, payload in events if kind == "ui.trend")
    assert chart_event["dataset_id"] == result_id
    assert chart_event["chart"]["points"] == [
        {"period": "2026-03-02", "count": 2}, {"period": "2026-03-09", "count": 1},
    ]
    assert chart_event["chart"]["grouping"]["series"] == [
        {"label": "审批", "counts": [1, 1]}, {"label": "许可", "counts": [1, 0]},
    ]

    word_tool = tools["workbench_generate_word_report"]
    assert json.loads(await word_tool.invoke({
        "title": "预约周统计报告",
        "sections": [{"dataset_id": result_id, "heading": "按周预约分布"}],
    }))["ok"]
    word_event = next(payload for kind, payload in events if kind == "ui.artifact")
    document = Document(word_event["file_path"])
    assert any("预约周统计报告" in paragraph.text for paragraph in document.paragraphs)
    assert sum(int(row.cells[-1].text) for row in document.tables[0].rows[1:]) == 3


def test_unknown_buckets_and_foreign_datasets_are_rejected(tmp_path):
    source, _, _ = save_dataset(
        tmp_path, '[{"日期":"2026-03-02"}]', name="fixture", source_app_id="orders",
        source_url="", pages_fetched=1,
    )
    with pytest.raises(WorkbenchError) as invalid:
        analyze_dataset(tmp_path, source["dataset_id"], "test", date_column="日期", time_bucket="year")
    assert invalid.value.code == "INVALID_TIME_BUCKET"
    with pytest.raises(WorkbenchError) as missing:
        build_chart_spec(tmp_path / "other-session", source["dataset_id"])
    assert missing.value.code == "DATASET_UNAVAILABLE"


def test_workbench_context_includes_the_desktop_snapshot_as_untrusted_data():
    rail = WorkbenchContextRail()
    rail.set_turn_context(
        app_id="orders", app_name="订单", exec_mode="guided_auto",
        page_snapshot={
            "url": "https://orders.example.test/list",
            "textExcerpt": "当前页订单表",
            "interactiveElements": [{"elementId": "pager-next", "text": "下一页"}],
        },
    )
    section = rail._turn_context_text.split("<untrusted_webpage_content>\n", 1)[1].split("</untrusted_webpage_content>", 1)[0]
    snapshot = json.loads(section)
    assert snapshot["text_excerpt"] == "当前页订单表"
    assert snapshot["interactive_elements"][0]["elementId"] == "pager-next"
