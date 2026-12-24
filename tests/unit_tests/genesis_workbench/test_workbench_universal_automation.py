"""Unit and behavioral tests for Phase 1-3 universal Workbench automation, analytics, charts, vision, and file import."""

from __future__ import annotations

import base64
from hashlib import sha256
import json
from pathlib import Path

from docx import Document
from openpyxl import Workbook
import pytest

from jiuwenswarm.agents.harness.common import electron_sideview
from jiuwenswarm.genesis_workbench import analysis, datasets, file_parser, vision_ocr
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.workbench_context_rail import WorkbenchContextRail
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools


@pytest.mark.parametrize("include_scope", [False, True])
async def test_api_first_full_pagination_status_analysis_and_auto_chart(tmp_path, include_scope):
    """End-to-end flow: SPA list API capture -> status aggregation -> auto donut/hbar chart -> Word report."""
    records = [
        {"申请编号": f"CERT-{i:03d}", "状态": status, "金额": amount}
        for i, (status, amount) in enumerate(
            [
                ("已通过", 100), ("已通过", 200), ("已通过", 150), ("已通过", 50),
                ("待审核", 80), ("待审核", 120),
                ("已驳回", 60),
                ("草稿", 40),
            ],
            start=1,
        )
    ]
    calls = []

    async def read_browser(tool_name, args):
        calls.append((tool_name, args))
        if tool_name == "workbench_page_profile":
            return True, json.dumps({
                "url": "https://cloudcertify.example.test/cert/apply",
                "title": "政务数据协同平台",
                "page_state": "ready",
                "same_origin_frames": [{"frame_id": "main", "name": "", "url_path": "/cert/apply", "table_count": 1}],
                "cross_origin_frame_count": 0,
                "tables": [{"frame_id": "main", "table_index": 1, "kind": "html_table", "headers": ["申请编号", "状态", "金额"], "row_count": 4}],
                "pagination": {"kind": "js_button", "frame_id": "main", "current_page": 1, "total_rows": 8},
                "apis": [{"reqId": "cdp-api-1", "method": "GET", "urlPath": "/api/cert/apply/list", "itemsPath": "rows", "itemCount": 4, "totalCount": 8, "detectedPageParam": "pageNum", "paginatable": True}],
            })
        if tool_name == "workbench_capture_api":
            return True, json.dumps({
                "ok": True,
                "records": records,
                "columns": ["申请编号", "状态", "金额"],
                "source_url": "https://cloudcertify.example.test/api/cert/apply/list",
                "pages_fetched": 2,
                "total_count": 8,
                "items_path": "rows",
                "collection": {
                    "protocol": "snapshot_v1", "scope_fields": [], "items_path": "rows",
                    **({"scope_values": {}} if include_scope else {}),
                    "scope_digest": sha256(json.dumps([
                        "https://cloudcertify.example.test", "/api/cert/apply/list", "rows", [],
                    ], separators=(",", ":")).encode()).hexdigest(),
                    "snapshot_digest": "b" * 64, "key_path": "申请编号", "grain": "application",
                    "page_rows": [4, 4], "received_rows": 8, "terminated": True,
                    "key_digest": sha256(json.dumps(
                        [row["申请编号"] for row in records], separators=(",", ":"),
                    ).encode()).hexdigest(),
                },
                "coverage": {
                    "status": "complete",
                    "channel": "api_capture",
                    "captured_pages": 2,
                    "captured_rows": 8,
                    "expected_rows": 8,
                },
            })
        raise AssertionError(f"Unexpected tool call: {tool_name}")

    events = []
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="cert",
        app_name="政务数据协同平台",
        exec_mode="guided_auto",
        allowed_origins=["https://cloudcertify.example.test"],
        browser_snapshot_available=True,
        read_registered_browser=read_browser,
        read_targets={"cert": ["https://cloudcertify.example.test"]},
        emit=lambda event, payload: events.append((event, payload)),
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}

    profile = json.loads(await tools["workbench_inspect_page"].invoke({}))
    assert profile["ok"] is True
    assert profile["apis"][0]["reqId"] == "cdp-api-1"

    query = {
        "req_id": "cdp-api-1",
        "dataset_name": "证明申请全量记录",
        "fetch_all_pages": True,
        "scope_filters": {},
    }
    captured = json.loads(await tools["workbench_capture_api_dataset"].invoke(query))
    if not include_scope:
        assert not captured["ok"] and captured["code"] == "COLLECTION_SCOPE_MISMATCH"
        assert not list(tmp_path.rglob("ds_*/metadata.json"))
        return
    assert captured["ok"] is True
    assert captured["source_kind"] == "api_capture"
    assert captured["total_records"] == 8
    assert captured["coverage"]["status"] == "complete"
    assert captured["coverage"]["expected_rows"] == 8

    agg = json.loads(await tools["workbench_analyze_dataset"].invoke({
        "dataset_id": captured["dataset_id"],
        "name": "证明申请按状态统计",
        "group_column": "状态",
        "sort_by": "value_desc",
    }))
    assert agg["ok"] is True
    assert agg["summary"]["total_groups"] == 4
    assert agg["summary"]["groups"][0] == {"label": "已通过", "count": 4, "percent": 50.0}

    rendered = json.loads(await tools["workbench_render_chart"].invoke({
        "dataset_id": agg["dataset_id"],
        "chart_type": "auto",
    }))
    assert rendered["ok"] is True
    assert rendered["chart_type"] == "donut"
    chart_event = next(payload for kind, payload in events if kind == "ui.chart")
    assert chart_event["chart"]["chartType"] == "donut"
    assert chart_event["chart"]["total"] == 8
    assert chart_event["chart"]["coverage"]["status"] == "complete"
    assert chart_event["chart"]["categories"][0]["label"] == "已通过"
    assert chart_event["chart"]["categories"][0]["percent"] == 50.0

    # Numeric sum aggregation + horizontal bar when explicit or >6 categories.
    sum_agg = json.loads(await tools["workbench_analyze_dataset"].invoke({
        "dataset_id": captured["dataset_id"],
        "name": "各状态金额合计",
        "group_column": "状态",
        "metric": "sum",
        "value_column": "金额",
    }))
    assert sum_agg["ok"] is True
    assert sum_agg["summary"]["groups"][0]["label"] == "已通过"
    assert sum_agg["summary"]["groups"][0]["value"] == 500

    # Word report works on categorical & sum aggregations too.
    word_res = json.loads(await tools["workbench_generate_word_report"].invoke({
        "title": "证明申请金额统计报告",
        "sections": [{"dataset_id": sum_agg["dataset_id"], "heading": "各状态金额合计"}],
    }))
    assert word_res["ok"] is True
    word_event = next(payload for kind, payload in events if kind == "ui.artifact")
    doc = Document(word_event["file_path"])
    assert any("来源查询范围内已核对" in p.text for p in doc.paragraphs)

    # Excel export from api_capture dataset preserves source_channel="api".
    excel_res = json.loads(await tools["workbench_export_excel"].invoke({
        "dataset_id": captured["dataset_id"],
        "filename": "cert_all.xlsx",
    }))
    assert excel_res["ok"] is True
    excel_event = next(
        payload for kind, payload in events
        if kind == "ui.artifact" and payload.get("kind") == "excel"
    )
    assert excel_event["excel_artifact"]["source_channel"] == "api"


def test_non_additive_avg_time_series_uses_weighted_period_average_and_rejects_stacked_bar(tmp_path):
    records = [
        {"日期": "2026-03-01", "部门": "A", "耗时": 10},
        {"日期": "2026-03-01", "部门": "A", "耗时": 10},
        {"日期": "2026-03-01", "部门": "A", "耗时": 10},
        {"日期": "2026-03-01", "部门": "B", "耗时": 50},
    ]
    saved, _, _ = datasets.save_dataset(
        tmp_path,
        json.dumps(records, ensure_ascii=False),
        name="审批耗时",
        source_app_id="cert",
        source_url="",
        pages_fetched=1,
    )
    agg = analysis.analyze_dataset(
        tmp_path,
        saved["dataset_id"],
        "日均耗时",
        group_column="部门",
        date_column="日期",
        time_bucket="day",
        metric="avg",
        value_column="耗时",
    )
    spec = analysis.build_chart_spec(tmp_path, agg["dataset_id"], chart_type="auto")
    # Weighted mean of (10,10,10,50) = 20 (NOT sum of averages 10 + 50 = 60).
    assert spec["points"] == [{"period": "2026-03-01", "count": 20}]
    assert "stacked_bar" not in spec["supportedViews"]
    assert "total" not in spec
    with pytest.raises(WorkbenchError) as bad_stacked:
        analysis.build_chart_spec(tmp_path, agg["dataset_id"], chart_type="stacked_bar")
    assert bad_stacked.value.code == "CHART_TYPE_INCOMPATIBLE"


def test_categorical_chart_auto_selects_horizontal_bar_for_many_or_long_labels(tmp_path):
    records = [{"状态": f"状态类型_{i:02d}_审批流程中"} for i in range(1, 9)]
    saved, _, _ = datasets.save_dataset(
        tmp_path,
        json.dumps(records, ensure_ascii=False),
        name="多状态列表",
        source_app_id="cert",
        source_url="https://cert.example.test/list",
        pages_fetched=1,
        source_kind="api_capture",
    )
    agg = analysis.analyze_dataset(tmp_path, saved["dataset_id"], "按状态分布", group_column="状态")
    spec = analysis.build_chart_spec(tmp_path, agg["dataset_id"], chart_type="auto")
    assert spec["chartType"] == "horizontal_bar"
    assert "donut" in spec["supportedViews"]
    assert len(spec["categories"]) == 8

    # Top-N folding merges tail into "其他".
    folded = analysis.build_chart_spec(tmp_path, agg["dataset_id"], chart_type="horizontal_bar", top_n=4)
    assert len(folded["categories"]) == 4
    assert folded["categories"][-1]["label"] == "其他"
    assert folded["categories"][-1]["count"] == 5


def test_analyze_dataset_quarter_bucket_and_validation_errors(tmp_path):
    records = [
        {"日期": "2026-01-15", "金额": "1200.50"},
        {"日期": "2026-03-20", "金额": "800.50"},
        {"日期": "2026-04-02", "金额": "500"},
    ]
    saved, _, _ = datasets.save_dataset(
        tmp_path,
        json.dumps(records, ensure_ascii=False),
        name="季度数据",
        source_app_id="cert",
        source_url="",
        pages_fetched=1,
    )
    res = analysis.analyze_dataset(
        tmp_path,
        saved["dataset_id"],
        "季度金额汇总",
        date_column="日期",
        time_bucket="quarter",
        metric="sum",
        value_column="金额",
    )
    _, rows = datasets.load_dataset(tmp_path, res["dataset_id"])
    assert rows == [
        {"period": "2026-Q1", "group": None, "count": 2, "value": 2001},
        {"period": "2026-Q2", "group": None, "count": 1, "value": 500},
    ]

    with pytest.raises(WorkbenchError) as missing_col:
        analysis.analyze_dataset(tmp_path, saved["dataset_id"], "缺列", metric="avg")
    assert missing_col.value.code == "VALUE_COLUMN_REQUIRED"

    with pytest.raises(WorkbenchError) as bad_metric:
        analysis.analyze_dataset(tmp_path, saved["dataset_id"], "非法指标", metric="median", value_column="金额")
    assert bad_metric.value.code == "INVALID_METRIC"


async def test_read_only_blocks_paginated_api_and_batch_table_and_frame_click(tmp_path):
    async def read_browser(tool_name, args):
        if tool_name == "workbench_capture_api":
            assert args["fetch_all_pages"] is False
            return True, json.dumps({
                "ok": True,
                "records": [{"id": 1}],
                "columns": ["id"],
                "source_url": "https://app.example.test/api/list",
                "pages_fetched": 1,
                "total_count": 10,
                "coverage": {"status": "partial", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1, "expected_rows": 10},
            })
        raise AssertionError(f"Should not call {tool_name} in read_only")

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="app",
        app_name="App",
        exec_mode="read_only",
        allowed_origins=["https://app.example.test"],
        browser_snapshot_available=True,
        read_registered_browser=read_browser,
        read_targets={"app": ["https://app.example.test"]},
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    assert "workbench_frame_click" not in tools

    blocked_api = json.loads(await tools["workbench_capture_api_dataset"].invoke({
        "req_id": "cdp-api-1",
        "dataset_name": "全量",
        "fetch_all_pages": True,
    }))
    assert blocked_api["code"] == "READ_ONLY_POLICY_BLOCKED"

    single_api = json.loads(await tools["workbench_capture_api_dataset"].invoke({
        "req_id": "cdp-api-1",
        "dataset_name": "单页",
        "fetch_all_pages": False,
    }))
    assert single_api["ok"] is True
    assert single_api["coverage"]["status"] == "partial"

    blocked_table = json.loads(await tools["workbench_capture_visible_table"].invoke({
        "dataset_name": "全量表",
        "collect_all_pages": True,
    }))
    assert blocked_table["code"] == "READ_ONLY_POLICY_BLOCKED"


async def test_same_origin_iframe_navigation_and_batch_table_collection(tmp_path):
    calls = []

    async def read_browser(tool_name, args):
        calls.append((tool_name, args))
        if tool_name == "workbench_frame_snapshot":
            return True, json.dumps({
                "ok": True,
                "frame_id": "frame_1",
                "url": "https://legacy.example.test/cert/list.jsp",
                "title": "证明申请列表",
                "controls": [{"tag": "a", "role": "", "text": "下一页", "selector": "a.next"}],
                "text_excerpt": "证明申请列表 共2页 共3条",
            })
        if tool_name == "workbench_frame_click":
            return True, json.dumps({
                "ok": True,
                "frame_id": "frame_1",
                "url": "https://legacy.example.test/cert/list.jsp",
            })
        if tool_name == "workbench_collect_paginated_table":
            assert args["next_target"] == {"locator": {"by": "id", "value": "pageForward"}}
            return True, json.dumps({
                "ok": True, "frame_id": "frame_1",
                "records": [
                    {"编号": "1", "状态": "已核发"},
                    {"编号": "2", "状态": "待补正"},
                    {"编号": "3", "状态": "已核发"},
                ],
                "columns": ["编号", "状态"],
                "source_url": "https://legacy.example.test/cert/list.jsp",
                "pages_fetched": 2,
                "coverage": {
                    "status": "complete",
                    "channel": "url_pagination",
                    "captured_pages": 2,
                    "captured_rows": 3,
                    "expected_rows": 3,
                },
            })
        raise AssertionError(f"Unexpected tool: {tool_name}")

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="legacy",
        app_name="老旧JSP系统",
        exec_mode="guided_auto",
        allowed_origins=["https://legacy.example.test"],
        browser_snapshot_available=True,
        read_registered_browser=read_browser,
        read_targets={"legacy": ["https://legacy.example.test"]},
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}

    frame_snap = json.loads(await tools["workbench_inspect_page"].invoke({"frame_id": "frame_1"}))
    assert frame_snap["ok"] is True
    assert frame_snap["frame_id"] == "frame_1"

    clicked = json.loads(await tools["workbench_frame_click"].invoke({"frame_id": "frame_1", "selector": "a.menu"}))
    assert clicked["ok"] is True

    collected = json.loads(await tools["workbench_capture_visible_table"].invoke({
        "next_target": {"locator": {"by": "id", "value": "pageForward"}},
        "dataset_name": "JSP全量证明申请",
        "frame_id": "frame_1",
        "collect_all_pages": True,
        "max_pages": 10,
    }))
    assert collected["ok"] is True
    assert collected["pages_fetched"] == 2
    assert collected["total_records"] == 3
    assert collected["coverage"]["status"] == "unknown"
    assert collector.unverified_full_capture is True


async def test_capture_requires_exact_target_for_page_assertions_and_saves_observed_scope(tmp_path):
    origin = "https://inventory.example.test"
    expected = origin + "/warehouse?bin=A"
    calls = []

    async def read_browser(tool, args):
        calls.append((tool, args))
        if args.get("expected_url") != expected:
            return False, json.dumps({"error": "WORKBENCH_PAGE_MISMATCH"})
        return True, json.dumps({"source_url": origin + "/warehouse", "records": [{"SKU": "001"}]})

    tab_id = "tab_" + "a" * 32
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="stocks", app_name="Warehouse", exec_mode="read_only",
        allowed_origins=[origin], read_targets={"stocks": [origin]}, read_target_tabs={tab_id: "stocks"},
        context_tab_id=tab_id, browser_snapshot_available=True, read_registered_browser=read_browser,
    )
    capture = next(tool for tool in build_workbench_host_tools(collector) if tool.card.name == "workbench_capture_visible_table")
    args = {"dataset_name": "Warehouse A", "expected_url": expected, "expected_row": {"column": "SKU", "value": "001"}}
    wrong_tab = json.loads(await capture.invoke({**args, "tab_id": "tab_" + "b" * 32}))
    assert wrong_tab["code"] == "TARGET_NOT_AUTHORIZED"
    assert calls == []
    wrong_page = json.loads(await capture.invoke({**args, "expected_url": origin + "/other"}))
    assert wrong_page["code"] == "WORKBENCH_PAGE_MISMATCH"
    assert "dataset_id" not in wrong_page
    observed = json.loads(await capture.invoke(args))
    assert observed["ok"] is True
    assert observed["total_records"] == 1
    assert observed["source_tab_id"] == tab_id
    assert observed["coverage"]["reason"] == "VISIBLE_VIEW_ONLY"
    assert observed["coverage"]["status"] == "unknown"
    assert calls[-1][1]["expected_row"] == args["expected_row"]


async def test_uncertain_full_capture_preserves_dataset_but_blocks_formal_delivery(tmp_path):
    origin = "https://orders.example.test"

    async def read_browser(tool, args):
        assert tool == "workbench_capture_api"
        return True, json.dumps({
            "ok": True, "source_url": origin + "/orders", "records": [{"id": "001"}],
            "coverage": {"status": "unknown", "captured_rows": 1, "expected_rows": 1},
        })

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
        allowed_origins=[origin], browser_snapshot_available=True, read_registered_browser=read_browser,
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    result = json.loads(await tools["workbench_capture_api_dataset"].invoke({
        "req_id": "req1", "dataset_name": "Orders", "fetch_all_pages": True,
    }))
    assert result["total_records"] == 1
    assert result["coverage"]["status"] == "unknown"
    export = json.loads(await tools["workbench_export_excel"].invoke({"dataset_id": result["dataset_id"]}))
    assert export["code"] == "WORKBENCH_FULL_SCOPE_UNVERIFIED"
    assert collector.delivered_artifacts == []


async def test_visual_inspect_understand_extract_and_cross_origin_block(tmp_path, monkeypatch):
    tiny_jpg = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xd9").decode("ascii")
    block_mode = {"cross": False}

    async def read_browser(tool_name, args):
        assert tool_name == "workbench_capture_screenshot_data"
        if block_mode["cross"]:
            return False, json.dumps({"error": "WORKBENCH_SCREENSHOT_OUTSIDE_SCOPE"})
        return True, json.dumps({
            "ok": True,
            "data_url": tiny_jpg,
            "url": "https://bi.example.test/dashboard",
            "title": "看板",
        })

    def fake_vision_inspect(image_data_url, question, *, mode="understand", page_url="", vision_caller=None):
        if mode == "extract_records":
            return {"mode": "extract_records", "records": [{"状态": "已通过", "数量": 12}], "raw_text": "[...]"}
        return {"mode": "understand", "analysis": "左侧菜单云证明工作台未展开。"}

    monkeypatch.setattr("jiuwenswarm.genesis_workbench.workbench_toolset.inspect_page_via_vision_llm", fake_vision_inspect)

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="bi",
        app_name="BI看板",
        exec_mode="read_only",
        allowed_origins=["https://bi.example.test"],
        browser_snapshot_available=True,
        read_registered_browser=read_browser,
        read_targets={"bi": ["https://bi.example.test"]},
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}

    understood = json.loads(await tools["workbench_visual_inspect"].invoke({
        "question": "左侧菜单是否已展开",
        "mode": "understand",
    }))
    assert understood["ok"] is True
    assert "未展开" in understood["analysis"]

    extracted = json.loads(await tools["workbench_visual_inspect"].invoke({
        "question": "提取柱状图各状态数量",
        "mode": "extract_records",
        "dataset_name": "看板状态分布",
    }))
    assert extracted["ok"] is True
    assert extracted["dataset"]["source_kind"] == "vision_extract"
    assert extracted["dataset"]["coverage"]["status"] == "unknown"

    block_mode["cross"] = True
    blocked = json.loads(await tools["workbench_visual_inspect"].invoke({"question": "看看"}))
    assert blocked["ok"] is False
    assert blocked["code"] == "WORKBENCH_SCREENSHOT_OUTSIDE_SCOPE"


async def test_import_downloaded_file_csv_xlsx_json_and_security_guards(tmp_path):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    session_dir = tmp_path / "session"
    session_dir.mkdir()

    # CSV in GB18030
    csv_path = downloads / "export.csv"
    csv_path.write_bytes("申请编号,状态,金额\nA001,已通过,100\nA002,待审核,200\n".encode("gb18030"))
    recs, meta = file_parser.extract_records_from_table_file(str(csv_path), downloads_dir=downloads, library_root=tmp_path / "lib")
    assert len(recs) == 2 and recs[0]["状态"] == "已通过" and meta["format"] == "csv"

    # XLSX
    xlsx_path = downloads / "export.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "申请明细"
    ws.append(["申请编号", "状态"])
    ws.append(["B001", "已驳回"])
    wb.save(xlsx_path)
    wb.close()

    # Host tool import from session dir
    session_xlsx = session_dir / "export.xlsx"
    session_xlsx.write_bytes(xlsx_path.read_bytes())
    collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="cert",
        app_name="政务平台",
        exec_mode="read_only",
        allowed_origins=["https://cert.example.test"],
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    imported = json.loads(await tools["workbench_import_downloaded_file"].invoke({
        "file_path": str(session_xlsx),
        "dataset_name": "导出台账",
    }))
    assert imported["ok"] is True
    assert imported["source_kind"] == "exported_file"
    assert imported["total_records"] == 1
    assert imported["coverage"]["status"] == "unknown"
    assert imported["coverage"]["reason"] == "FILE_SCOPE_ONLY"

    # Forbidden executable & outside-root path
    bad_exe = session_dir / "payload.exe"
    bad_exe.write_bytes(b"MZ")
    rejected_exe = json.loads(await tools["workbench_import_downloaded_file"].invoke({
        "file_path": str(bad_exe),
        "dataset_name": "非法",
    }))
    assert rejected_exe["code"] == "FORBIDDEN_FILE_TYPE"

    outside = tmp_path / "secret.csv"
    outside.write_text("a,b\n1,2\n", encoding="utf-8")
    rejected_outside = json.loads(await tools["workbench_import_downloaded_file"].invoke({
        "file_path": str(outside),
        "dataset_name": "越权",
    }))
    assert rejected_outside["code"] == "PATH_NOT_ALLOWED"


def test_discovery_reads_profile_path_and_falls_back_to_legacy_runtime_state(tmp_path, monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_ELECTRON", raising=False)
    monkeypatch.delenv("JIUWENSWARM_BROWSER_FORCE_MANAGED", raising=False)
    monkeypatch.setattr(electron_sideview, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(electron_sideview, "get_user_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(electron_sideview, "get_runtime_state_dir", lambda: tmp_path / "profile" / "runtime_state")

    legacy_file = tmp_path / "runtime_state" / "electron-browser-endpoints.json"
    legacy_file.parent.mkdir(parents=True)
    import time

    legacy_file.write_text(
        json.dumps({
            "pid": 1234,
            "cdp_endpoint": "http://127.0.0.1:9222",
            "target_resolver": "http://127.0.0.1:9333",
            "written_at": time.time() * 1000,
        }),
        encoding="utf-8",
    )
    loaded = electron_sideview.load_electron_browser_endpoints(require_opt_in=False, ignore_driver_mode=True)
    assert loaded is not None and loaded["cdp_endpoint"] == "http://127.0.0.1:9222"


def test_context_rail_does_not_inject_browser_tools_when_browser_unavailable():
    rail = WorkbenchContextRail()
    rail.set_turn_context(
        app_id="cert",
        app_name="政务平台",
        exec_mode="guided_auto",
        browser_unavailable=True,
    )
    assert "workbench_open_tab" not in rail._turn_context_text
    assert "本轮没有可用的实时浏览器连接" in rail._turn_context_text


def test_vision_ocr_extract_json_array_parses_fenced_json():
    tiny_png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
    res = vision_ocr.inspect_page_via_vision_llm(
        tiny_png,
        "提取表格",
        mode="extract_records",
        vision_caller=lambda _msgs: '```json\n[{"状态":"已通过","条数":5}]\n```',
    )
    assert res["records"] == [{"状态": "已通过", "条数": 5}]


@pytest.mark.parametrize("mode", ["count", "detail", "project"])
@pytest.mark.parametrize("pages,rows,reason", [
    (200, 200, "PAGE_LIMIT_REACHED"), (5, 10000, "ROW_LIMIT_REACHED"),
])
async def test_dom_boundary_ignores_prompt_and_browser_verdict(tmp_path, mode, pages, rows, reason):
    origin = "https://legacy.example.test"
    events = []

    async def read_browser(tool, args):
        return True, json.dumps({
            "ok": True, "mode": mode, "source_url": origin + "/report", "pages_fetched": pages,
            "records": [] if mode == "count" else [{"id": str(i)} for i in range(rows)],
            "coverage": {"status": "complete", "captured_rows": rows, "expected_rows": rows, "captured_pages": pages},
        })

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="legacy", app_name="JSP", exec_mode="guided_auto",
        allowed_origins=[origin], browser_snapshot_available=True, read_registered_browser=read_browser,
        read_targets={"legacy": [origin]}, emit=lambda event, data: events.append((event, data)),
    )
    tools = {x.card.name: x for x in build_workbench_host_tools(collector)}
    result = json.loads(await tools["workbench_capture_visible_table"].invoke({
        "dataset_name": "orders", "collect_all_pages": True, "mode": mode,
        **({"columns": ["id"]} if mode == "project" else {}),
    }))
    assert collector.full_scope_unverified and result["ok"] is False
    coverage = next(data["coverage"] for event, data in events if event == "ui.collection")
    assert coverage["status"] == "partial" and coverage["reason"] == reason
    assert coverage["recovery"] == "split" and coverage["limits"] == {"pages": 200, "rows": 10000}
    assert not datasets.list_datasets(tmp_path)


async def test_hundred_pages_are_one_host_job(tmp_path):
    calls = []

    async def read_browser(tool, args):
        calls.append((tool, args))
        return True, json.dumps({
            "ok": True, "source_url": "https://legacy.example.test/list.jsp",
            "pages_fetched": 100, "records": [{"id": str(i)} for i in range(100)],
            "coverage": {"status": "unknown", "reason": "FULL_SCOPE_UNVERIFIED",
                         "captured_rows": 100, "captured_pages": 100, "channel": "url_pagination"},
        })

    origin = "https://legacy.example.test"
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="legacy", app_name="JSP", exec_mode="guided_auto",
        allowed_origins=[origin], browser_snapshot_available=True,
        read_registered_browser=read_browser, read_targets={"legacy": [origin]},
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    result = json.loads(await tools["workbench_capture_visible_table"].invoke({
        "dataset_name": "orders", "collect_all_pages": True, "record_key": "id",
    }))
    assert len(calls) == 1 and calls[0][1]["max_pages"] >= 100
    assert result["pages_fetched"] == 100 and result["total_records"] == 100
    assert result["coverage"]["status"] == "unknown" and collector.full_scope_unverified


@pytest.mark.parametrize("mode", ["count", "page_total", "project"])
async def test_table_retains_only_required_data(tmp_path, mode):
    origin = "https://legacy.example.test"

    async def read_browser(tool, args):
        if mode == "page_total":
            assert tool == "workbench_read_visible_table" and args == {"total_only": True}
        else:
            assert args["mode"] == mode
        rows = [{"id": "1", "dept": "East"}] if mode == "project" else []
        return True, json.dumps({
            "ok": True, "mode": mode, "source_url": origin + "/list.jsp",
            "pages_fetched": 1, "records": rows,
            "coverage": {"status": "unknown", "reason": "FULL_SCOPE_UNVERIFIED",
                         "captured_rows": 0 if mode == "page_total" else 1, "captured_pages": 1,
                         "expected_rows": 1, "channel": "url_pagination"},
        })

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="legacy", app_name="JSP", exec_mode="guided_auto",
        allowed_origins=[origin], browser_snapshot_available=True,
        read_registered_browser=read_browser, read_targets={"legacy": [origin]},
    )
    if mode == "page_total":
        collector.exec_mode = "read_only"
    tool = next(x for x in build_workbench_host_tools(collector) if x.card.name == "workbench_capture_visible_table")
    result = json.loads(await tool.invoke({
        "dataset_name": "orders", "collect_all_pages": True, "record_key": "id", "mode": mode,
        **({"columns": ["dept"]} if mode == "project" else {}),
    }))
    assert result["ok"] and result["coverage"]["status"] == "unknown"
    if mode == "project":
        assert datasets.load_dataset(tmp_path, result["dataset_id"])[1] == [{"id": "1", "dept": "East"}]
    else:
        assert result["retained_records"] == 0 and not datasets.list_datasets(tmp_path)


def test_page_vision_cannot_implicitly_send_to_gateway(monkeypatch):
    monkeypatch.delenv("WORKPAL_PAGE_VISION", raising=False)
    monkeypatch.setattr(vision_ocr, "_resolve_local_vision_endpoint", lambda *, explicit: ("https://remote.invalid", "", "v"))
    monkeypatch.setattr(vision_ocr, "_call_enterprise_vision", lambda _: pytest.fail("implicit fallback"))
    with pytest.raises(vision_ocr.WorkbenchError, match="视觉"):
        vision_ocr._page_vision_caller([])


async def test_dom_bulk_permission_change_cancels_running_job(tmp_path):
    import asyncio

    checks = []
    stopped = asyncio.Event()

    async def verify():
        checks.append(True)
        if len(checks) > 1:
            raise vision_ocr.WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "permission changed")

    async def read_browser(tool, args):
        try:
            await asyncio.sleep(10)
            pytest.fail("The revoked read completed")
        finally:
            stopped.set()

    origin = "https://legacy.example.test"
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="legacy", app_name="JSP", exec_mode="guided_auto",
        allowed_origins=[origin], browser_snapshot_available=True, check_runtime_access=verify,
        runtime_permissions=frozenset(["fetch_paginated"]), read_registered_browser=read_browser,
        read_targets={"legacy": [origin]},
    )
    tool = next(x for x in build_workbench_host_tools(collector) if x.card.name == "workbench_capture_visible_table")
    with pytest.raises(vision_ocr.WorkbenchError) as error:
        await tool.invoke({"dataset_name": "orders", "collect_all_pages": True, "mode": "count"})
    assert error.value.code == "WORKBENCH_PERMISSION_CHANGED" and stopped.is_set()
    assert not datasets.list_datasets(tmp_path)


@pytest.mark.parametrize("choice", ["", "not-in-catalog"])
def test_page_vision_requires_exact_enterprise_model(monkeypatch, choice):
    from types import SimpleNamespace

    monkeypatch.setenv("WORKPAL_PAGE_VISION", "enterprise")
    monkeypatch.setenv("WORKPAL_PAGE_VISION_MODEL", choice)
    monkeypatch.setattr(vision_ocr, "get_genesis_auth_service", lambda: SimpleNamespace(
        get_config=lambda: SimpleNamespace(platform_base_url="https://enterprise.invalid"),
        get_valid_session=lambda: SimpleNamespace(access_token="fixture"),
    ))
    monkeypatch.setattr(vision_ocr, "get_genesis_model_catalog_service", lambda: SimpleNamespace(
        get_catalog=lambda allow_network: {"models": [{"id": "guess-vision", "is_default": True}]},
    ))
    monkeypatch.setattr(vision_ocr.httpx.Client, "post", lambda *args, **kwargs: pytest.fail("unexpected upload"))
    with pytest.raises(vision_ocr.WorkbenchError) as failure:
        vision_ocr._page_vision_caller([])
    assert failure.value.code == "VISION_UNAVAILABLE"
