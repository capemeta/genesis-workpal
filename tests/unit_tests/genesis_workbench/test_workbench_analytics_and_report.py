"""Tests for dataset inspection, nested analytics, ephemeral SQLite queries, and multi-chart Word reports."""

from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from jiuwenswarm.genesis_workbench import analysis, datasets, sql_query, word_report
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools


def _save_cloud_certify_fixture(session_dir: Path) -> tuple[str, str]:
    """Build a realistic RuoYi/government cloud-certify fixture (applications + status dict)."""
    depts = [f"部门{i:02d}" for i in range(1, 37)]
    records = []
    status_cycle = ["2", "2", "2", "5", "5", "3", "4", "0"]
    for idx in range(160):
        dept_name = depts[idx % len(depts)] if idx % 17 != 0 else None
        records.append(
            {
                "applicationId": 1000 + idx,
                "userName": f"申请人{idx}",
                "status": status_cycle[idx % len(status_cycle)],
                "createTime": f"2026-0{(idx % 6) + 1}-{(idx % 20) + 1:02d} 10:00:00",
                "infoItem": {"itemId": 105, "itemName": "证明事项"},
                "dept": {"deptId": 200 + (idx % 5), "deptName": f"申请部门{idx % 5}"} if idx % 2 == 0 else None,
                "certification": {
                    "certificationId": 2000 + idx,
                    "cert": {
                        "certId": 110 + (idx % 3),
                        "certName": ["测试证明", "无房证明", "清税证明"][idx % 3],
                        "cerUser": [{"userId": 168, "deptId": 100 + (idx % 4)}],
                    },
                    "dept": {"deptId": 300 + (idx % len(depts)), "deptName": dept_name} if dept_name else None,
                },
            },
        )
    app_meta, _, _ = datasets.save_dataset(
        session_dir,
        json.dumps(records, ensure_ascii=False),
        name="证明申请全量列表",
        source_app_id="cloudcertify",
        source_url="https://cloudcertify.example.test/cloudcertify/cert/application/list",
        pages_fetched=16,
        source_kind="api_capture",
        coverage={
            "status": "complete",
            "channel": "api_capture",
            "captured_pages": 16,
            "captured_rows": len(records),
            "expected_rows": len(records),
        },
    )
    status_dict = [
        {"dictValue": "0", "dictLabel": "待提交"},
        {"dictValue": "2", "dictLabel": "已回执"},
        {"dictValue": "3", "dictLabel": "已驳回"},
        {"dictValue": "4", "dictLabel": "已超时"},
        {"dictValue": "5", "dictLabel": "已重新申请"},
    ]
    dict_meta, _, _ = datasets.save_dataset(
        session_dir,
        json.dumps(status_dict, ensure_ascii=False),
        name="证明状态字典",
        source_app_id="cloudcertify",
        source_url="https://cloudcertify.example.test/system/dict/data/type/sys_cert_status",
        pages_fetched=1,
        source_kind="api_capture",
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 5},
    )
    return app_meta["dataset_id"], dict_meta["dataset_id"]


def test_resolve_field_path_and_dataset_inspection(tmp_path: Path) -> None:
    row = {
        "a.b": "literal_wins",
        "a": {"b": "nested_loses"},
        "certification": {"dept": {"deptName": "自然资源局"}, "cert": {"cerUser": [{"deptId": 142}]}},
    }
    with pytest.raises(WorkbenchError) as ambiguous:
        datasets.resolve_field_path(row, "a.b")
    assert ambiguous.value.code == "AMBIGUOUS_FIELD_PATH"
    assert datasets.resolve_field_path(row, "certification.dept.deptName") == (True, "自然资源局")
    assert datasets.resolve_field_path(row, "certification.cert.cerUser.0.deptId") == (True, 142)
    assert datasets.resolve_field_path(row, "certification.missing.x") == (False, None)

    app_id, _ = _save_cloud_certify_fixture(tmp_path)
    inspected = datasets.inspect_dataset(tmp_path, app_id, offset=0, limit=5)
    assert inspected["total_records"] == 160
    assert inspected["returned_records"] == 5
    assert inspected["has_more"] is True
    paths = {item["path"]: item for item in inspected["field_catalog"]}
    assert "certification.dept.deptName" in paths
    assert paths["certification.dept.deptName"]["sql_column"] == "certification__dept__deptName"
    assert paths["certification.dept.deptName"]["nested"] is True
    assert "certification.cert.cerUser.0.deptId" in paths


def test_analyze_dataset_nested_path_value_labels_and_full_36_groups(tmp_path: Path) -> None:
    app_id, _ = _save_cloud_certify_fixture(tmp_path)

    # Nested dot-path grouping across 36+ groups returns all groups (not truncated at 12).
    dept_agg = analysis.analyze_dataset(
        tmp_path,
        app_id,
        "按颁证部门统计",
        group_column="certification.dept.deptName",
        sort_by="value_desc",
    )
    assert dept_agg["summary"]["total_groups"] == 37  # 36 named departments + None
    assert len(dept_agg["summary"]["groups"]) == 37
    assert dept_agg["coverage"]["status"] == "unknown"

    # Value label translation directly on coded status column.
    status_agg = analysis.analyze_dataset(
        tmp_path,
        app_id,
        "按状态统计",
        group_column="status",
        value_labels={"0": "待提交", "2": "已回执", "3": "已驳回", "4": "已超时", "5": "已重新申请"},
    )
    labels = {item["label"]: item["count"] for item in status_agg["summary"]["groups"]}
    assert labels == {"已回执": 60, "已重新申请": 40, "已驳回": 20, "已超时": 20, "待提交": 20}

    # Passing a nested dict container yields a helpful dot-path guidance error.
    with pytest.raises(WorkbenchError) as exc_info:
        analysis.analyze_dataset(tmp_path, app_id, "错误分组", group_column="certification")
    assert exc_info.value.code == "INVALID_GROUP_VALUE"
    assert "workbench_inspect_dataset" in exc_info.value.message


def test_sql_query_join_nested_columns_cte_and_json_extract(tmp_path: Path) -> None:
    app_id, dict_id = _save_cloud_certify_fixture(tmp_path)

    # Multi-table LEFT JOIN with status dictionary + CTE + exact percent calculation.
    res = sql_query.query_datasets(
        tmp_path,
        {"apps": app_id, "sd": dict_id},
        """
        WITH joined AS (
            SELECT COALESCE(sd.dictLabel, apps.status) AS 状态,
                   apps.certification__dept__deptName AS dept_name,
                   json_extract(apps._raw_json, '$.certification.cert.certName') AS cert_name
            FROM apps
            LEFT JOIN sd ON apps.status = sd.dictValue
        )
        SELECT 状态, COUNT(*) AS 记录数, ROUND(COUNT(*) * 100.0 / 160, 2) AS 占比
        FROM joined
        GROUP BY 状态
        ORDER BY 记录数 DESC
        """,
        "按状态统计(SQL关联字典)",
    )
    assert res["total_records"] == 5
    assert res["dataset_id"].startswith("ds_")
    assert res["coverage"]["status"] == "unknown"
    assert res["coverage"]["captured_rows"] == 160
    by_status = {row["状态"]: row["记录数"] for row in res["preview_rows"]}
    assert by_status == {"已回执": 60, "已重新申请": 40, "已驳回": 20, "已超时": 20, "待提交": 20}

    # SQL query result feeds seamlessly into build_chart_spec!
    spec = analysis.build_chart_spec(tmp_path, res["dataset_id"], chart_type="auto")
    assert spec["chartType"] == "donut"
    assert spec["total"] == 160
    assert spec["rowCount"] == 5
    assert spec["coverage"]["status"] == "unknown"
    assert spec["coverage"]["capturedRows"] == 160
    assert len(spec["categories"]) == 5

    # json_each works on nested arrays inside _raw_json.
    arr_res = sql_query.query_datasets(
        tmp_path,
        {"apps": app_id},
        """
        SELECT json_extract(u.value, '$.deptId') AS handler_dept, COUNT(*) AS cnt
        FROM apps, json_each(apps._raw_json, '$.certification.cert.cerUser') AS u
        GROUP BY handler_dept
        ORDER BY cnt DESC
        """,
        "经办人部门分布",
    )
    assert arr_res["total_records"] == 4
    assert sum(row["cnt"] for row in arr_res["preview_rows"]) == 160


@pytest.mark.parametrize(
    "bad_sql,expected_codes",
    [
        ("DELETE FROM apps", {"READONLY_SQL_ONLY"}),
        ("DROP TABLE apps", {"READONLY_SQL_ONLY"}),
        ("PRAGMA table_info(apps)", {"READONLY_SQL_ONLY"}),
        ("ATTACH DATABASE ':memory:' AS other", {"READONLY_SQL_ONLY"}),
        ("SELECT 1; DROP TABLE apps", {"SQL_EXECUTION_ERROR", "SQL_NOT_AUTHORIZED"}),
        ("SELECT * FROM sqlite_master", {"SQL_NOT_AUTHORIZED"}),
        ("SELECT * FROM sqlite_schema", {"SQL_NOT_AUTHORIZED"}),
        ("SELECT randomblob(1000000)", {"SQL_NOT_AUTHORIZED"}),
        ("SELECT zeroblob(1000000)", {"SQL_NOT_AUTHORIZED"}),
        ("SELECT load_extension('evil')", {"SQL_NOT_AUTHORIZED"}),
        ("SELECT printf('%200000000s', 'x')", {"SQL_NOT_AUTHORIZED"}),
        ("SELECT format('%200000000s', 'x')", {"SQL_NOT_AUTHORIZED"}),
        ("SELECT fts5_source_id()", {"SQL_NOT_AUTHORIZED"}),
        ("SELECT sqlite_log(1, 'hi')", {"SQL_NOT_AUTHORIZED"}),
        ("WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM cnt) SELECT x FROM cnt LIMIT 10", {"SQL_NOT_AUTHORIZED"}),
    ],
)
def test_sql_query_security_guardrails(tmp_path: Path, bad_sql: str, expected_codes: set[str]) -> None:
    app_id, _ = _save_cloud_certify_fixture(tmp_path)
    with pytest.raises(WorkbenchError) as exc_info:
        sql_query.query_datasets(tmp_path, {"apps": app_id}, bad_sql, "非法查询")
    assert exc_info.value.code in expected_codes


def test_chart_png_renderer_and_multi_section_word_report(tmp_path: Path) -> None:
    app_id, dict_id = _save_cloud_certify_fixture(tmp_path)

    # 1. Status distribution via SQL JOIN
    status_sql = sql_query.query_datasets(
        tmp_path,
        {"apps": app_id, "sd": dict_id},
        """
        SELECT COALESCE(sd.dictLabel, apps.status) AS 状态, COUNT(*) AS 记录数
        FROM apps LEFT JOIN sd ON apps.status = sd.dictValue
        GROUP BY 状态 ORDER BY 记录数 DESC
        """,
        "按状态分布",
    )
    # 2. Issuing department distribution via nested dot-path L1 analyze
    dept_agg = analysis.analyze_dataset(
        tmp_path,
        app_id,
        "按颁证部门分布",
        group_column="certification.dept.deptName",
        sort_by="value_desc",
    )
    # 3. Monthly trend via L1 analyze
    trend_agg = analysis.analyze_dataset(
        tmp_path,
        app_id,
        "按月申请趋势",
        date_column="createTime",
        time_bucket="month",
    )

    # Verify PNG rendering for multiple chart types.
    for ds_id, chart_type in [
        (status_sql["dataset_id"], "donut"),
        (dept_agg["dataset_id"], "horizontal_bar"),
        (dept_agg["dataset_id"], "bar"),
        (trend_agg["dataset_id"], "line"),
    ]:
        spec = analysis.build_chart_spec(tmp_path, ds_id, chart_type=chart_type, top_n=10)
        png_bytes = word_report.render_chart_spec_to_png(spec)
        assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
        assert len(png_bytes) > 5_000

    # Generate multi-section Word report with 2 charts + full tables.
    report = word_report.generate_word_report(
        tmp_path,
        title="证明申请全量统计分析报告",
        overview_dataset_id=app_id,
        summary_points=[
            "证明申请共 160 条全量记录，完整覆盖 16 页。",
            "状态维度中“已回执”占比最高（60 条，37.50%）。",
            "颁证部门共涉及 36 个部门及少量未分类记录。",
        ],
        sections=[
            {
                "dataset_id": status_sql["dataset_id"],
                "heading": "按状态维度统计",
                "narrative": "各状态分布均衡，已回执与已重新申请合计占比 62.50%。",
                "chart_type": "auto",
            },
            {
                "dataset_id": dept_agg["dataset_id"],
                "heading": "按颁证部门维度统计",
                "narrative": "展示前 10 个核心颁证部门图形对比，并在下表保留全部 37 项明细。",
                "chart_type": "horizontal_bar",
                "top_n": 10,
            },
        ],
        filename="证明申请全量统计分析报告.docx",
    )
    out_path = Path(report["file_path"])
    assert out_path.is_file()
    assert report["sections_count"] == 2
    assert report["charts_embedded"] == 2
    assert report["chart_types"] == ["donut", "horizontal_bar"]
    with ZipFile(out_path) as zf:
        names = zf.namelist()
        assert "word/document.xml" in names
        media = [n for n in names if n.startswith("word/media/") and n.endswith(".png")]
        assert len(media) == 2
        xml_text = zf.read("word/document.xml").decode("utf-8")
        assert "证明申请全量统计分析报告" in xml_text
        assert "已回执" in xml_text
        assert "部门36" in xml_text  # All 36 departments preserved in full Word table!


@pytest.mark.asyncio
async def test_toolset_end_to_end_delivers_only_word_report_no_excel(tmp_path: Path) -> None:
    app_id, dict_id = _save_cloud_certify_fixture(tmp_path)
    events: list[tuple[str, dict]] = []
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="cloudcertify",
        app_name="政务数据协同平台",
        exec_mode="guided_auto",
        allowed_origins=["https://cloudcertify.example.test"],
        emit=lambda kind, payload: events.append((kind, payload)),
    )
    tools = {fn.card.name: fn.func for fn in build_workbench_host_tools(collector)}
    assert {"workbench_inspect_dataset", "workbench_query_datasets", "workbench_generate_word_report"}.issubset(tools)

    inspect_out = json.loads(await tools["workbench_inspect_dataset"](dataset_id=app_id, limit=3))
    assert inspect_out["ok"] is True
    assert any(f["path"] == "certification.dept.deptName" for f in inspect_out["field_catalog"])

    sql_out = json.loads(
        await tools["workbench_query_datasets"](
            datasets={"apps": app_id, "sd": dict_id},
            sql="SELECT COALESCE(sd.dictLabel, apps.status) AS 状态, COUNT(*) AS 记录数 FROM apps LEFT JOIN sd ON apps.status = sd.dictValue GROUP BY 状态 ORDER BY 记录数 DESC",
            name="状态统计",
        ),
    )
    assert sql_out["ok"] is True

    dept_out = json.loads(
        await tools["workbench_analyze_dataset"](
            dataset_id=app_id,
            name="颁证部门统计",
            group_column="certification.dept.deptName",
            sort_by="value_desc",
        ),
    )
    assert dept_out["ok"] is True

    chart1 = json.loads(await tools["workbench_render_chart"](dataset_id=sql_out["dataset_id"], chart_type="auto"))
    chart2 = json.loads(await tools["workbench_render_chart"](dataset_id=dept_out["dataset_id"], chart_type="auto"))
    assert chart1["ok"] is True and chart1["chart_type"] == "donut"
    assert chart2["ok"] is True and chart2["chart_type"] == "horizontal_bar"

    word_out = json.loads(
        await tools["workbench_generate_word_report"](
            title="云证明申请统计报告",
            overview_dataset_id=app_id,
            summary_points=["共 160 条记录"],
            sections=[
                {"dataset_id": sql_out["dataset_id"], "heading": "状态分布"},
                {"dataset_id": dept_out["dataset_id"], "heading": "颁证部门分布", "top_n": 10},
            ],
        ),
    )
    assert word_out["ok"] is True
    assert word_out["charts_embedded"] == 2

    # Delivered artifacts MUST contain ONLY the Word report — ZERO intermediate Excel files!
    assert len(collector.delivered_artifacts) == 1
    assert collector.delivered_artifacts[0]["kind"] == "docx"
    assert collector.delivered_artifacts[0]["filename"].endswith(".docx")
    chart_events = [p for k, p in events if k == "ui.chart"]
    assert len(chart_events) == 2


def test_review_regressions_schema_parity_limits_zero_negative_xml_and_filenames(tmp_path: Path) -> None:
    # 1. Schema parity: >60 top-level columns + case collision + dict container collision + big int64 + unicode superscript
    wide_row: dict = {f"col_{i:02d}": i for i in range(70)}
    wide_row["Status"] = None
    wide_row["status"] = "ok"
    wide_row["a__b"] = {"raw": 1}
    wide_row["a"] = {"b": "nested_val"}
    wide_row["huge_id"] = (1 << 63) + 123
    wide_row["arr"] = [{"v": 1}]
    wide_meta, _, _ = datasets.save_dataset(
        tmp_path,
        json.dumps([wide_row], ensure_ascii=False),
        name="宽表与冲突测试",
        source_app_id="test",
        source_url="",
        pages_fetched=1,
    )
    assert datasets.resolve_field_path(wide_row, "arr.².v") == (False, None)
    inspected = datasets.inspect_dataset(tmp_path, wide_meta["dataset_id"], limit=5)
    catalog_by_path = {f["path"]: f["sql_column"] for f in inspected["field_catalog"]}
    assert "col_65" in catalog_by_path
    assert catalog_by_path["status"] == "status_2"
    assert catalog_by_path["a.b"] == "a__b_2"

    q_parity = sql_query.query_datasets(
        tmp_path,
        {"w": wide_meta["dataset_id"]},
        f'SELECT "{catalog_by_path["col_65"]}" AS c65, "{catalog_by_path["status"]}" AS st, "{catalog_by_path["a.b"]}" AS ab, huge_id FROM w',
        "一致性核验",
    )
    assert q_parity["preview_rows"][0] == {"c65": 65, "st": "ok", "ab": "nested_val", "huge_id": str((1 << 63) + 123)}

    # 2. SQLite C-level SQLITE_LIMIT_LENGTH blocks string expansion DoS bomb
    with pytest.raises(WorkbenchError) as exc_bomb:
        sql_query.query_datasets(
            tmp_path,
            {"w": wide_meta["dataset_id"]},
            "SELECT replace(replace(replace(replace(replace(replace('aaaaaaaaaa','a','aaaaaaaaaa'),'a','aaaaaaaaaa'),'a','aaaaaaaaaa'),'a','aaaaaaaaaa'),'a','aaaaaaaaaa'),'a','aaaaaaaaaa') AS boom FROM w",
            "字符串炸弹",
        )
    assert exc_bomb.value.code == "SQL_LIMIT_EXCEEDED"

    # 3. All-zero values degrade donut -> horizontal_bar cleanly (never crashes matplotlib)
    zero_q = sql_query.query_datasets(
        tmp_path,
        {"w": wide_meta["dataset_id"]},
        "SELECT '部门A' AS dept, 0 AS cnt UNION ALL SELECT '部门B', 0",
        "全零统计",
    )
    zero_spec = analysis.build_chart_spec(tmp_path, zero_q["dataset_id"], chart_type="donut")
    assert zero_spec["chartType"] == "horizontal_bar"
    assert "donut" not in zero_spec["supportedViews"]
    assert word_report.render_chart_spec_to_png(zero_spec).startswith(b"\x89PNG\r\n\x1a\n")

    # 4. Negative values in count-named column are preserved (never overwritten to +1) and render cleanly
    neg_q = sql_query.query_datasets(
        tmp_path,
        {"w": wide_meta["dataset_id"]},
        "SELECT '净增A' AS label, -5 AS count UNION ALL SELECT '净增B', 12",
        "负值统计",
    )
    neg_spec = analysis.build_chart_spec(tmp_path, neg_q["dataset_id"], chart_type="auto")
    assert neg_spec["chartType"] == "horizontal_bar"
    vals_by_lbl = {c["label"]: c["value"] for c in neg_spec["categories"]}
    assert vals_by_lbl == {"净增B": 12, "净增A": -5}
    assert word_report.render_chart_spec_to_png(neg_spec).startswith(b"\x89PNG\r\n\x1a\n")

    # 5. Duplicate SQL keys raise DUPLICATE_CHART_KEYS; percentage column treated as non-additive
    dup_q = sql_query.query_datasets(
        tmp_path,
        {"w": wide_meta["dataset_id"]},
        "SELECT '已回执' AS status, 10 AS cnt UNION ALL SELECT '已回执', 20",
        "重复键",
    )
    with pytest.raises(WorkbenchError) as exc_dup:
        analysis.build_chart_spec(tmp_path, dup_q["dataset_id"])
    assert exc_dup.value.code == "DUPLICATE_CHART_KEYS"

    pct_q = sql_query.query_datasets(
        tmp_path,
        {"w": wide_meta["dataset_id"]},
        "SELECT '部门A' AS dept, '41.35%' AS 完成率 UNION ALL SELECT '部门B', '58.65%'",
        "完成率统计",
    )
    pct_spec = analysis.build_chart_spec(tmp_path, pct_q["dataset_id"], chart_type="auto")
    assert pct_spec["metric"] == "avg"
    assert pct_spec["chartType"] == "horizontal_bar"

    # 6. XML illegal control chars stripped + Windows reserved filename prefixed + no overwrite across two reports
    dirty_meta, _, _ = datasets.save_dataset(
        tmp_path,
        json.dumps([{"dept": "正常\x00\x0b\x0c部门", "val": 10}], ensure_ascii=False),
        name="脏字符数据",
        source_app_id="test",
        source_url="",
        pages_fetched=1,
    )
    xml_agg = analysis.analyze_dataset(tmp_path, dirty_meta["dataset_id"], "脏字符\x0b统计", group_column="dept")
    rpt1 = word_report.generate_word_report(
        tmp_path,
        title="报告\x00标题",
        summary_points="单条字符串摘要\x0b不拆字",  # type: ignore[arg-type]
        sections=[{"dataset_id": xml_agg["dataset_id"], "heading": "章节\x0c一"}],
        filename="CON.docx",
    )
    rpt2 = word_report.generate_word_report(
        tmp_path,
        title="报告标题",
        sections=[{"dataset_id": xml_agg["dataset_id"], "heading": "章节一"}],
        filename="CON.docx",
    )
    assert rpt1["filename"] == "report_CON.docx"
    assert rpt1["file_path"] != rpt2["file_path"]
    assert Path(rpt1["file_path"]).is_file() and Path(rpt2["file_path"]).is_file()

    # 7. Coverage propagation picks largest fact table regardless of dict order
    app_id, dict_id = _save_cloud_certify_fixture(tmp_path)
    ordered_dict_first = sql_query.query_datasets(
        tmp_path,
        {"sd": dict_id, "apps": app_id},
        "SELECT COALESCE(sd.dictLabel, apps.status) AS 状态, COUNT(*) AS 记录数 FROM apps LEFT JOIN sd ON apps.status = sd.dictValue GROUP BY 状态",
        "字典在前测试",
    )
    assert ordered_dict_first["coverage"]["captured_rows"] == 160


@pytest.mark.asyncio
async def test_retired_tools_removed_and_inspect_page_supports_include_snapshot(tmp_path: Path) -> None:
    from jiuwenswarm.genesis_workbench.runtime_bridge import _INTERNAL_BROWSER_TOOLS

    assert "workbench_list_apis" in _INTERNAL_BROWSER_TOOLS

    async def fake_browser(tool_name: str, args: dict) -> tuple[bool, str]:
        if tool_name == "workbench_page_profile":
            return True, json.dumps({"url": "https://oa.example.test/list", "same_origin_frames": [], "tables": [], "apis": []})
        if tool_name == "browser_snapshot":
            return True, "- main\n  - button '查询'"
        return False, ""

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="oa",
        app_name="OA",
        exec_mode="read_only",
        browser_snapshot_available=True,
        read_registered_browser=fake_browser,
        read_targets={"oa": ["https://oa.example.test"]},
    )
    tools = {fn.card.name: fn.func for fn in build_workbench_host_tools(collector)}
    for retired in (
        "workbench_count_dataset",
        "workbench_render_count_chart",
        "workbench_generate_word_summary",
        "workbench_browser_snapshot",
    ):
        assert retired not in tools

    inspected = json.loads(await tools["workbench_inspect_page"](include_snapshot=True))
    assert inspected["ok"] is True
    assert "button '查询'" in inspected["snapshot"]


def test_multi_sheet_excel_embeds_native_charts_and_excludes_total_row(tmp_path: Path) -> None:
    from zipfile import ZipFile
    from openpyxl import load_workbook
    from openpyxl.chart import BarChart, LineChart, PieChart
    from jiuwenswarm.genesis_workbench.report_generators import generate_multi_sheet_excel_report

    rows = []
    depts = [f"部门{i:02d}" for i in range(1, 11)]
    statuses = ["已超时", "已办结", "待审核"]
    months = ["2026-01-10", "2026-02-12", "2026-03-15"]
    for idx in range(30):
        rows.append({
            "id": idx + 1,
            "deptName": depts[idx % len(depts)],
            "status": statuses[idx % len(statuses)],
            "createdAt": months[idx % len(months)],
        })
    raw_meta, _, _ = datasets.save_dataset(
        tmp_path,
        json.dumps(rows, ensure_ascii=False),
        name="证明申请明细",
        source_app_id="cloudcertify",
        source_url="https://cloudcertify.example.test/api/list",
        pages_fetched=3,
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 3, "captured_rows": 30, "expected_rows": 30, "traversal": "exhausted"},
    )
    raw_id = raw_meta["dataset_id"]

    total_res = analysis.analyze_dataset(tmp_path, raw_id, "总记录数", metric="count")
    dept_res = analysis.analyze_dataset(tmp_path, raw_id, "按颁证部门分组统计", metric="count", group_column="deptName")
    status_res = analysis.analyze_dataset(tmp_path, raw_id, "按状态分组统计", metric="count", group_column="status")
    month_res = analysis.analyze_dataset(tmp_path, raw_id, "按月趋势统计", metric="count", date_column="createdAt", time_bucket="month")

    ds_ids = [total_res["dataset_id"], dept_res["dataset_id"], status_res["dataset_id"], month_res["dataset_id"]]

    # 1. With embed_charts=True: native BarChart (10 depts) + PieChart (3 statuses) + LineChart (3 months)
    info = generate_multi_sheet_excel_report(
        tmp_path,
        title="政务数据协同平台数据统计分析报表",
        dataset_ids=ds_ids,
        overview_dataset_id=raw_id,
        field_labels={"deptName": "颁证部门", "status": "状态"},
        embed_charts=True,
    )
    assert info["charts_embedded"] == 3
    assert info["embedded_dataset_ids"] == [dept_res["dataset_id"], status_res["dataset_id"], month_res["dataset_id"]]
    assert total_res["dataset_id"] not in info["embedded_dataset_ids"]

    xlsx_path = Path(info["file_path"])
    with ZipFile(xlsx_path) as zf:
        chart_xmls = [n for n in zf.namelist() if n.startswith("xl/charts/chart") and n.endswith(".xml")]
        assert len(chart_xmls) == 3

    wb = load_workbook(xlsx_path)
    assert len(wb.sheetnames) == 4  # 统计总览 + 3 grouped/time sheets
    dept_ws = wb[wb.sheetnames[1]]
    status_ws = wb[wb.sheetnames[2]]
    month_ws = wb[wb.sheetnames[3]]

    assert len(dept_ws._charts) == 1 and isinstance(dept_ws._charts[0], BarChart)
    assert dept_ws._charts[0].type == "bar"  # >8 categories -> horizontal bar for readability
    # 10 departments occupy rows 5..14; row 15 is "合计" and MUST NOT be included in chart range!
    assert dept_ws.cell(row=15, column=1).value == "合计"
    assert "$B$5:$B$14" in str(dept_ws._charts[0].series[0].val.numRef.f)
    assert "$B$15" not in str(dept_ws._charts[0].series[0].val.numRef.f)

    assert len(status_ws._charts) == 1 and isinstance(status_ws._charts[0], PieChart)
    assert status_ws.cell(row=8, column=1).value == "合计"
    assert "$B$5:$B$7" in str(status_ws._charts[0].series[0].val.numRef.f)
    assert "$B$8" not in str(status_ws._charts[0].series[0].val.numRef.f)

    assert len(month_ws._charts) == 1 and isinstance(month_ws._charts[0], LineChart)

    # 2. With embed_charts=False: zero embedded charts in workbook
    info_no_chart = generate_multi_sheet_excel_report(
        tmp_path,
        title="无图表报表",
        dataset_ids=ds_ids,
        overview_dataset_id=raw_id,
        embed_charts=False,
    )
    assert info_no_chart["charts_embedded"] == 0
    assert info_no_chart["embedded_dataset_ids"] == []
    with ZipFile(Path(info_no_chart["file_path"])) as zf:
        assert not [n for n in zf.namelist() if n.startswith("xl/charts/")]


@pytest.mark.asyncio
async def test_execute_data_excel_with_charts_skips_scalar_total_and_delivers_native_chart_xlsx(
    tmp_path: Path,
) -> None:
    """Exact end-to-end regression for wb_ee7808ed: scalar total + 2 grouped dims + chart + xlsx."""
    import asyncio
    from zipfile import ZipFile
    from jiuwenswarm.genesis_workbench.task_execution import execute_data
    from jiuwenswarm.genesis_workbench.task_planning import BrowserRead, Goal, TaskIntent
    from jiuwenswarm.genesis_workbench.verification import Metric

    tab_id = "tab_17235a79a77b4bc57615e3c5149c7639"
    origin = "https://cloudcertify.example.test"
    api_records = [
        {"id": 1, "certification": {"dept": {"deptName": "上犹县"}}, "status": "已超时"},
        {"id": 2, "certification": {"dept": {"deptName": "自然资源局"}}, "status": "已办结"},
        {"id": 3, "certification": {"dept": {"deptName": "上犹县"}}, "status": "已超时"},
    ]

    async def fake_browser(tool_name: str, args: dict) -> tuple[bool, str]:
        if tool_name == "workbench_capture_api":
            return True, json.dumps({
                "ok": True,
                "records": api_records,
                "pages_fetched": 1,
                "source_url": f"{origin}/cloudcertify/cert/application/list",
                "coverage": {
                    "status": "complete",
                    "channel": "api_capture",
                    "captured_pages": 1,
                    "captured_rows": 3,
                    "expected_rows": 3,
                    "traversal": "exhausted",
                },
            }, ensure_ascii=False)
        return True, json.dumps({"ok": True})

    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，并且颁证部门统计、状态这两个维度统计，生成一份excel 并且利用数据生成excel图表"
    intent = TaskIntent(
        route="data",
        full_scope=True,
        sources=[BrowserRead(kind="api", tab_id=tab_id, req_id="req_list_1", all_pages=True)],
        goals=[
            Goal(quote="统计下证明申请的所有记录数", kind="metric", metric=Metric(metric="count")),
            Goal(quote="颁证部门统计", kind="metric", metric=Metric(metric="count", group_column="certification.dept.deptName")),
            Goal(quote="状态这两个维度统计", kind="metric", metric=Metric(metric="count", group_column="status")),
            Goal(quote="生成一份excel", kind="xlsx"),
            Goal(quote="生成excel图表", kind="chart"),
        ],
    )
    from jiuwenswarm.genesis_workbench.history_store import snapshot_artifact_evidence

    events: list[tuple[str, dict]] = []
    collector_box: list[WorkbenchTurnEventCollector] = []

    def _emit_with_receipt(kind: str, payload: dict) -> None:
        if kind == "ui.artifact" and payload.get("checked_output") and collector_box:
            ds_ids = payload.pop("source_dataset_ids", None) or []
            ev = snapshot_artifact_evidence(tmp_path, [payload])
            assert len(ev) == 1
            ref, digest = next(iter(ev.items()))
            payload["delivery_sha256"] = digest
            payload["checked_artifact_ref"] = ref
            collector_box[0].evidence.record_output(payload, ds_ids)
        events.append((kind, payload))

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id="cloudcertify",
        app_name="政务数据协同平台",
        exec_mode="guided_auto",
        allowed_origins=[origin],
        context_tab_id=tab_id,
        browser_snapshot_available=True,
        read_registered_browser=fake_browser,
        read_targets={"cloudcertify": [origin]},
        read_target_tabs={tab_id: "cloudcertify"},
        runtime_permissions=frozenset({"inspect_page", "read_api_data", "fetch_paginated", "export_excel"}),
        check_runtime_access=lambda: asyncio.sleep(0),
        emit=_emit_with_receipt,
    )
    collector_box.append(collector)
    collector.evidence.intent = intent
    catalog = [{
        "tab_id": tab_id,
        "reqId": "req_list_1",
        "method": "GET",
        "urlPath": "/cloudcertify/cert/application/list",
        "itemsPath": "rows",
        "totalCount": 3,
        "itemCount": 3,
        "sampleKeys": ["id", "certification.dept.deptName", "status"],
    }]

    await execute_data(intent, collector, catalog, prompt=prompt)

    # 1. Side-drawer charts rendered ONLY for the 2 grouped dimensions (skipped scalar total, zero CHART_DIMENSION_REQUIRED!)
    chart_events = [p for k, p in events if k == "ui.chart"]
    assert len(chart_events) == 2

    # 2. Delivered Excel contains native openpyxl charts!
    xlsx_artifacts = [
        a for a in collector.delivered_artifacts
        if a.get("kind") == "excel" and str(a.get("filename") or "").endswith(".xlsx")
    ]
    assert len(xlsx_artifacts) == 1
    with ZipFile(Path(xlsx_artifacts[0]["file_path"])) as zf:
        chart_xmls = [n for n in zf.namelist() if n.startswith("xl/charts/chart") and n.endswith(".xml")]
        assert len(chart_xmls) == 2

    # 3. Verification passes cleanly with ZERO missing goals!
    verdict = collector.evidence.evaluate(tmp_path, prompt, has_answer=True)
    assert verdict["missing"] == [], verdict
    assert verdict["status"] in {"observed", "verified"}


def test_word_ppt_excel_reports_honor_percent_decimals_and_sum_to_100(tmp_path: Path) -> None:
    """Word, PPT, and Excel reports default to 2dp summing to 100.00% and honor explicit percent_decimals=4."""
    from decimal import Decimal
    from docx import Document as DocxDocument
    from openpyxl import load_workbook
    from pptx import Presentation
    from jiuwenswarm.genesis_workbench.report_generators import (
        generate_multi_sheet_excel_report,
        generate_ppt_report,
    )
    from jiuwenswarm.genesis_workbench.word_report import _extract_table_for_dataset, generate_word_report

    counts = [("已回执(2)", 165), ("已重新申请(5)", 154), ("已驳回(3)", 61), ("已超时(4)", 15), ("待提交(0)", 3), ("申请待审核(7)", 1)]
    rows = []
    idx = 0
    for label, n in counts:
        for _ in range(n):
            idx += 1
            rows.append({"id": idx, "status": label})

    raw_meta, _, _ = datasets.save_dataset(
        tmp_path,
        json.dumps(rows, ensure_ascii=False),
        name="证明申请明细",
        source_app_id="cloudcertify",
        source_url="https://cloudcertify.example.test/api/list",
        pages_fetched=1,
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 399, "expected_rows": 399, "traversal": "exhausted"},
    )
    raw_id = raw_meta["dataset_id"]

    # Default 2 decimals
    res_2 = analysis.analyze_dataset(tmp_path, raw_id, "按状态统计(默认)", metric="count", group_column="status")
    meta_2, data_2 = datasets.load_dataset(tmp_path, res_2["dataset_id"])
    _, tbl_2, _, has_total_2, _ = _extract_table_for_dataset(meta_2, data_2, field_labels={"status": "状态"})
    assert has_total_2 is True
    assert [row[-1] for row in tbl_2[:-1]] == ["41.35%", "38.60%", "15.29%", "3.76%", "0.75%", "0.25%"]
    assert tbl_2[-1][-1] == "100.00%"

    # Explicit 4 decimals
    res_4 = analysis.analyze_dataset(
        tmp_path, raw_id, "按状态统计(四位小数)", metric="count", group_column="status", percent_decimals=4,
    )
    meta_4, data_4 = datasets.load_dataset(tmp_path, res_4["dataset_id"])
    _, tbl_4, _, has_total_4, _ = _extract_table_for_dataset(meta_4, data_4, field_labels={"status": "状态"})
    assert has_total_4 is True
    assert tbl_4[-1][-1] == "100.0000%"
    assert all(len(row[-1].split(".")[1]) == 5 for row in tbl_4[:-1])
    assert sum(Decimal(row[-1][:-1]) for row in tbl_4[:-1]) == Decimal("100.0000")

    # Word report carries exact 4-decimal table cells and 100.0000% total
    word_info = generate_word_report(
        tmp_path,
        title="四位小数统计报告",
        sections=[{"dataset_id": res_4["dataset_id"], "heading": "按状态分布", "include_chart": True}],
        overview_dataset_id=raw_id,
        field_labels={"status": "状态"},
    )
    doc = DocxDocument(word_info["file_path"])
    all_cells = [cell.text.strip() for tbl in doc.tables for row in tbl.rows for cell in row.cells]
    assert "100.0000%" in all_cells
    assert "41.3534%" in all_cells

    # PPT report Slide 2 KPI & highlights use 4 decimals (not .1f%)
    ppt_info = generate_ppt_report(
        tmp_path,
        title="四位小数演示报告",
        sections=[{"dataset_id": res_4["dataset_id"], "heading": "按状态分布", "include_chart": True}],
        overview_dataset_id=raw_id,
        field_labels={"status": "状态"},
    )
    prs = Presentation(ppt_info["file_path"])
    slide2_text = "\n".join(shape.text for shape in prs.slides[1].shapes if getattr(shape, "has_text_frame", False))
    assert "41.3534%" in slide2_text
    assert "41.4%" not in slide2_text

    # Excel report preserves exact 4-decimal percent strings and 100.0000% total
    xlsx_info = generate_multi_sheet_excel_report(
        tmp_path,
        title="四位小数报表",
        dataset_ids=[res_4["dataset_id"]],
        overview_dataset_id=raw_id,
        field_labels={"status": "状态"},
        embed_charts=False,
    )
    wb = load_workbook(xlsx_info["file_path"])
    ws = wb[wb.sheetnames[1]]
    col_vals = [ws.cell(row=r, column=3).value for r in range(5, 12)]
    assert col_vals[-1] == "100.0000%"
    assert col_vals[0] == "41.3534%"



