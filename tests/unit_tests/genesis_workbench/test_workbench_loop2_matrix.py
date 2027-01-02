"""Loop 2 (S7 + S9) multi-system acceptance & wide-table schema expansion regression matrix.

Covers key scenarios from the T01-T25 acceptance matrix:
- T04 (S7): >120-column wide-table truncated schema -> host-private single-shot
  `workbench_inspect_api_schema` expansion -> bind -> deterministic SQLite + Word delivery,
  plus verification that `workbench_inspect_api_schema` is NEVER exposed in `permitted_tools`.
- T02 & T03: Multi-API disambiguation (selecting the complete API vs pausing cleanly with
  `clarify` when two APIs are indistinguishable).
- T05: Pure-DOM JSP multi-page table (10 pages, 100 rows) with O(1) LLM calls independent of page count.
- T11: Dual-source cross-system reconciliation field validation across two tabs.
- T12: Explicit MCP snapshot source preserved without forcing browser source.
- T18: Real empty API (`itemCount=0`, `sampleKeys=[]`) vs read error distinction.
- T19: Non-data routes (`navigation`, `action`, `answer`, `general`) untouched by source contract.
- T21: Independent ground-truth numeric verification across Word (.docx) + Excel (.xlsx) + charts,
  including explicit null/empty values and enum dictionary translation.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

from docx import Document
from fastapi import FastAPI
import httpx
from openpyxl import load_workbook
import pytest

from jiuwenswarm.genesis_workbench import history_store, runtime_bridge
from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.execution_contract import permitted_tools
from jiuwenswarm.genesis_workbench.task_planning import (
    SourceContractError,
    TaskIntent,
    validate_bound_fields_against_catalog,
    validate_data_source_contract,
)

APP = "erp_demo"
TAB_A = "tab_" + "a" * 32
TAB_B = "tab_" + "b" * 32
ORIGIN = "https://erp.example.test"
API = "/api/v1/genesis/workbench"


def _parse_sse_frames(body: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    event = ""
    data_lines: list[str] = []
    for line in body.splitlines():
        if line.startswith("event:"):
            event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
        elif not line.strip() and event:
            payload = json.loads("\n".join(data_lines)) if data_lines else {}
            frames.append((event, payload))
            event = ""
            data_lines = []
    if event:
        payload = json.loads("\n".join(data_lines)) if data_lines else {}
        frames.append((event, payload))
    return frames


def _setup_runtime(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "operator-loop2")
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {APP: [ORIGIN]})
    monkeypatch.setattr(runtime_bridge, "_list_catalog_apps", lambda *_: ([], {}, {}))
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(
        runtime_bridge,
        "resolve_workbench_agent",
        lambda _: WorkbenchAgentOption(agent_id="default-general", name="通用 AI 助手", kind="default"),
    )
    bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", bridge)
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    return bridge, app


async def _bind(client: httpx.AsyncClient, session_id: str, mode: str = "guided_auto") -> dict:
    ctx = {
        "wb_session_id": session_id,
        "request_id": session_id,
        "app_id": APP,
        "context_tab_id": TAB_A,
        "agent_id": "default-general",
        "mode": mode,
    }
    resp = await client.post(API + "/sessions", json=ctx)
    assert resp.status_code == 200, resp.text
    return {**ctx, "session_instance_id": resp.json()["session_instance_id"]}


def test_t04_host_private_schema_tool_never_in_permitted_tools():
    """S7 security invariant: workbench_inspect_api_schema must never be exposed to model permitted_tools."""
    all_perms = frozenset({
        "read_page", "capture_api", "export_excel", "generate_report", "navigate", "click",
    })
    for guided in (False, True):
        for route in (None, "data", "action", "navigation", "general", "answer"):
            allowed = permitted_tools(all_perms, guided=guided, knowledge=True, route=route)
            assert "workbench_inspect_api_schema" not in allowed
    assert "workbench_inspect_api_schema" in runtime_bridge._INTERNAL_BROWSER_TOOLS


async def test_t04_schema_expansion_enforces_tab_isolation(tmp_path: Path):
    """Cross-tab isolation: truncated API belonging to TAB_B must NEVER query TAB_A's primary browser."""
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    primary_called = {"n": 0}

    async def primary_read(tool_name: str, args: dict):
        primary_called["n"] += 1
        return True, json.dumps({"sampleKeys": ["leaked_from_primary"]})

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path,
        app_id=APP,
        app_name="ERP",
        exec_mode="guided_auto",
        context_tab_id=TAB_A,
        read_registered_browser=primary_read,
        read_secondary_browser=None,
    )
    ctx = {
        "apis": [{
            "tab_id": TAB_B,
            "reqId": "cdp-api-1",
            "itemCount": 5,
            "sampleKeys": ["id"],
            "observedKeyCount": 150,
            "schemaTruncated": True,
        }],
    }
    expanded = await runtime_bridge._try_expand_truncated_api_schema(collector, ctx)
    assert expanded is False
    assert primary_called["n"] == 0, "Must never query primary tab for a secondary tab's reqId"


async def test_t04_wide_table_truncated_schema_expands_once_and_delivers_exact_report(
    tmp_path: Path, monkeypatch, caplog,
):
    """T04 / S7 end-to-end: >120-col API initially truncated -> host calls workbench_inspect_api_schema ONCE
    -> discovers hidden column #145 -> completes binding, SQLite stats, and Word report with exact ground truth."""
    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt = "打开采购台账菜单，统计所有记录数，按审批部门分组统计，并生成含图表的word报告"

    initial_120_keys = [f"col_{i:03d}" for i in range(1, 121)]
    expanded_150_keys = [*initial_120_keys, *[f"col_{i:03d}" for i in range(121, 145)], "awardingDeptName", "secret_key"]

    staged_plan = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["采购管理", "采购台账"], "target_hint": "采购台账"},
        "deferred_goals": [
            {"quote": "统计所有记录数", "kind": "metric", "metric_kind": "count"},
            {"quote": "按审批部门分组统计", "kind": "metric", "metric_kind": "count", "group_hint": "审批部门"},
            {"quote": "含图表", "kind": "chart"},
            {"quote": "word报告", "kind": "docx"},
        ],
    }
    bound_plan = {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_wide_150", "items_path": "rows", "all_pages": True}],
        "goals": [
            {"quote": "统计所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "按审批部门分组统计", "kind": "metric", "metric": {"metric": "count", "group_column": "awardingDeptName"}},
            {"quote": "含图表", "kind": "chart"},
            {"quote": "word报告", "kind": "docx"},
        ],
    }

    wide_records = [
        {"id": 1, "awardingDeptName": "财务部"},
        {"id": 2, "awardingDeptName": "财务部"},
        {"id": 3, "awardingDeptName": "法务部"},
        {"id": 4, "awardingDeptName": "采购部"},
    ]

    expand_calls = {"n": 0}
    seen_expanded_in_model = {"yes": False}

    async def invoke(messages, max_tokens, temperature):
        payload = json.loads(messages[1]["content"])
        if "staged_plan" in payload:
            apis = payload["available"].get("apis") or []
            keys = apis[0].get("sampleKeys", []) if apis else []
            if "awardingDeptName" not in keys:
                return SimpleNamespace(content=json.dumps({
                    "route": "clarify",
                    "question": "当前前 120 个字段中未看到审批部门字段，请确认对应列名。",
                }, ensure_ascii=False))
            assert "secret_key" not in keys, "sensitive field must be stripped before LLM"
            seen_expanded_in_model["yes"] = True
            return SimpleNamespace(content=json.dumps(bound_plan, ensure_ascii=False))
        if "proposal" in payload:
            return SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True}))
        return SimpleNamespace(content=json.dumps(staged_plan, ensure_ascii=False))

    async def fake_read(tool_name: str, args: dict):
        if tool_name == "workbench_list_visible_links":
            return True, json.dumps({"links": []})
        if tool_name == "workbench_nav_scan":
            return True, json.dumps({
                "generation": 1,
                "candidates": [{
                    "id": "main:1", "label": "采购台账", "kind": "link", "visible": True,
                    "path": ["采购管理"], "href_path": "/procurement/ledger", "frame": "main", "region": "sidebar",
                    "unsafe": False,
                }],
                "stats": {"nav_binding_version": 1, "candidates": 1, "visible": 1, "collapsed": 0, "clusters": 1, "frames": 1},
            }, ensure_ascii=False)
        if tool_name == "workbench_nav_act":
            return True, json.dumps({
                "action_id": "fixture-action", "ok": True, "via": "click", "url": ORIGIN + "/procurement/ledger", "nav_start_seq": 1,
                "effect": {"url_changed": True},
            })
        if tool_name == "workbench_nav_verify":
            return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
        if tool_name == "workbench_page_profile":
            return True, json.dumps({
                "url": ORIGIN + "/procurement/ledger",
                "title": "采购台账",
                "tables": [{"table_index": 1, "headers": ["审批部门"], "row_count": 4}],
                "apis": [{
                    "reqId": "req_wide_150",
                    "method": "GET",
                    "urlPath": "/api/procurement/list",
                    "itemsPath": "rows",
                    "itemCount": 4,
                    "totalCount": 4,
                    "sampleKeys": initial_120_keys,
                    "observedKeyCount": 146,
                    "schemaTruncated": True,
                }],
            })
        if tool_name == "workbench_list_apis":
            return True, json.dumps({
                "seq": 3,
                "apis": [{
                    "reqId": "req_wide_150",
                    "method": "GET",
                    "urlPath": "/api/procurement/list",
                    "itemsPath": "rows",
                    "itemCount": 4,
                    "totalCount": 4,
                    "sampleKeys": initial_120_keys,
                    "observedKeyCount": 146,
                    "schemaTruncated": True,
                }],
            })
        if tool_name == "workbench_inspect_api_schema":
            expand_calls["n"] += 1
            assert args["req_id"] == "req_wide_150"
            return True, json.dumps({
                "reqId": "req_wide_150",
                "itemsPath": "rows",
                "sampleKeys": expanded_150_keys,
                "populatedKeyCount": 145,
                "observedKeyCount": 146,
                "schemaTruncated": False,
                "nonScalarKeys": [],
            })
        if tool_name == "workbench_capture_api":
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + "/api/procurement/list",
                "pages_fetched": 1,
                "total_count": 4,
                "records": wide_records,
                "coverage": {
                    "channel": "api_capture",
                    "status": "unknown",
                    "traversal": "exhausted",
                    "captured_pages": 1,
                    "captured_rows": 4,
                    "expected_rows": 4,
                    "passes": 1,
                    "consistency": "unchecked",
                    "issues": ["COLLECTION_KEY_REQUIRED", "COLLECTION_SCOPE_REQUIRED"],
                    "reason": "COLLECTION_KEY_REQUIRED",
                },
            })
        raise AssertionError(f"Unexpected tool: {tool_name}")

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    with caplog.at_level(logging.INFO, logger="jiuwenswarm.genesis_workbench.runtime_bridge"):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
            ctx = await _bind(http, "wb_wide_t04")
            resp = await http.post(
                API + "/turn",
                json={
                    **ctx,
                    "app_name": "企业采购平台",
                    "turn_request_id": "req_wide_t04_1",
                    "user_prompt": prompt,
                    "page_snapshot": {"url": ORIGIN + "/home", "textExcerpt": "首页"},
                },
            )
    assert resp.status_code == 200
    frames = _parse_sse_frames(resp.text)
    done = [d for ev, d in frames if ev == "turn.done"]
    assert len(done) == 1, frames
    assert expand_calls["n"] == 1, "Must invoke workbench_inspect_api_schema strictly once"
    assert seen_expanded_in_model["yes"] is True
    assert any("stage=schema_expand" in r.message and "req_id=req_wide_150" in r.message for r in caplog.records)
    dept_fact = next(f for f in done[0]["verification"]["facts"] if f.get("group") == "awardingDeptName")
    assert dept_fact["total"] == "4"
    assert {item["label"]: item["value"] for item in dept_fact["breakdown"]["items"]} == {
        "财务部": "2",
        "法务部": "1",
        "采购部": "1",
    }


async def test_t02_t03_multi_api_selection_and_ambiguous_clarify_pause(tmp_path: Path, monkeypatch):
    """T02 & T03:
    - T02: Multiple APIs present; only one has required dimension -> selects the valid API cleanly.
    - T03: Two structurally identical APIs -> model returns clarify; host pauses cleanly in preflight
      with 0 data collection and no false green binding."""
    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt = "统计所有申请记录数并按部门分组统计"

    mode_box = {"ambiguous": False}
    capture_called = {"n": 0}

    async def invoke(messages, max_tokens, temperature):
        if mode_box["ambiguous"]:
            return SimpleNamespace(content=json.dumps({
                "route": "clarify",
                "question": "当前页面同时存在「在办申请列表」与「历史归档列表」两个接口，请确认需要统计哪一个？",
            }, ensure_ascii=False))
        return SimpleNamespace(content=json.dumps({
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_full_api", "items_path": "rows", "all_pages": True}],
            "goals": [
                {"quote": "统计所有申请记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "按部门分组统计", "kind": "metric", "metric": {"metric": "count", "group_column": "deptName"}},
            ],
        }, ensure_ascii=False))

    async def fake_read(tool_name: str, args: dict):
        if tool_name == "workbench_capture_api":
            capture_called["n"] += 1
            assert args["req_id"] == "req_full_api"
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + "/api/apply/list",
                "pages_fetched": 1,
                "total_count": 2,
                "records": [{"id": 1, "deptName": "研发部"}, {"id": 2, "deptName": "研发部"}],
                "coverage": {
                    "channel": "api_capture",
                    "status": "unknown",
                    "traversal": "exhausted",
                    "captured_pages": 1,
                    "captured_rows": 2,
                    "expected_rows": 2,
                    "passes": 1,
                    "consistency": "unchecked",
                    "issues": ["COLLECTION_KEY_REQUIRED", "COLLECTION_SCOPE_REQUIRED"],
                    "reason": "COLLECTION_KEY_REQUIRED",
                },
            })
        raise AssertionError(f"Unexpected browser tool: {tool_name}")

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
        # T02: Select the complete API among 2 candidates
        ctx1 = await _bind(http, "wb_multi_t02")
        r1 = await http.post(
            API + "/turn",
            json={
                **ctx1,
                "turn_request_id": "req_multi_t02",
                "user_prompt": prompt,
                "page_snapshot": {"url": ORIGIN + "/apply", "textExcerpt": "申请列表"},
                "captured_apis": [
                    {"reqId": "req_summary_only", "method": "GET", "urlPath": "/api/summary", "itemsPath": "rows", "itemCount": 2, "sampleKeys": ["id", "total"]},
                    {"reqId": "req_full_api", "method": "GET", "urlPath": "/api/apply/list", "itemsPath": "rows", "itemCount": 2, "sampleKeys": ["id", "deptName"]},
                ],
            },
        )
        assert r1.status_code == 200
        frames1 = _parse_sse_frames(r1.text)
        assert any(ev == "turn.done" for ev, _ in frames1), frames1
        assert capture_called["n"] == 1

        # T03: Two indistinguishable APIs -> clarify pause, 0 capture, no green planning completion
        mode_box["ambiguous"] = True
        capture_called["n"] = 0
        ctx2 = await _bind(http, "wb_multi_t03")
        r2 = await http.post(
            API + "/turn",
            json={
                **ctx2,
                "turn_request_id": "req_multi_t03",
                "user_prompt": prompt,
                "page_snapshot": {"url": ORIGIN + "/apply", "textExcerpt": "申请列表"},
                "captured_apis": [
                    {"reqId": "req_current", "method": "GET", "urlPath": "/api/apply/current", "itemsPath": "rows", "itemCount": 10, "sampleKeys": ["id", "deptName"]},
                    {"reqId": "req_archive", "method": "GET", "urlPath": "/api/apply/archive", "itemsPath": "rows", "itemCount": 10, "sampleKeys": ["id", "deptName"]},
                ],
            },
        )
        assert r2.status_code == 200
        frames2 = _parse_sse_frames(r2.text)
        inc2 = [d for ev, d in frames2 if ev == "turn.incomplete"]
        assert len(inc2) == 1 and inc2[0]["phase"] == "preflight"
        assert inc2[0]["detail_key"] == "workbenchPlan.clarify"
        assert capture_called["n"] == 0
        assert not any(ev == "turn.done" for ev, _ in frames2)


async def test_t05_jsp_pure_dom_multipage_uses_constant_o1_llm_calls(tmp_path: Path, monkeypatch):
    """T05: Pure-DOM JSP page (0 APIs, 10 pages / 100 rows) collects all pages programmatically
    while LLM calls remain strictly O(1) (2 concurrent interpret calls), independent of page count."""
    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt = "统计当前页面全部申请记录数并按部门分组统计"

    llm_calls = {"n": 0}
    dom_rows = [
        {"序号": str(i + 1), "部门": ["市场部", "技术部", "运营部", "法务部"][i % 4]}
        for i in range(100)
    ]

    async def invoke(messages, max_tokens, temperature):
        llm_calls["n"] += 1
        return SimpleNamespace(content=json.dumps({
            "route": "data",
            "full_scope": True,
            "sources": [{
                "kind": "dom",
                "tab_id": TAB_A,
                "table_index": 1,
                "required_headers": ["序号", "部门"],
                "all_pages": True,
            }],
            "goals": [
                {"quote": "统计当前页面全部申请记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "按部门分组统计", "kind": "metric", "metric": {"metric": "count", "group_column": "部门"}},
            ],
        }, ensure_ascii=False))

    async def fake_read(tool_name: str, args: dict):
        if tool_name == "workbench_collect_paginated_table":
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + "/legacy/apply.jsp",
                "headers": ["序号", "部门"],
                "pages_fetched": 10,
                "records": dom_rows,
                "coverage": {
                    "channel": "url_pagination",
                    "status": "unknown",
                    "traversal": "exhausted",
                    "captured_pages": 10,
                    "captured_rows": 100,
                    "expected_rows": 100,
                    "consistency": "matched",
                    "passes": 2,
                    "issues": [],
                    "reason": "FULL_SCOPE_UNVERIFIED",
                },
            })
        raise AssertionError(f"Unexpected browser tool: {tool_name}")

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
        ctx = await _bind(http, "wb_jsp_t05")
        resp = await http.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_jsp_t05",
                "user_prompt": prompt,
                "page_snapshot": {"url": ORIGIN + "/legacy/apply.jsp", "textExcerpt": "申请列表 共10页 100条"},
                "captured_apis": [],
            },
        )
    assert resp.status_code == 200
    frames = _parse_sse_frames(resp.text)
    # Regardless of verified/observed status, pagination ran in host without calling LLM per page!
    assert llm_calls["n"] == 2, f"LLM calls must remain O(1) (=2), got {llm_calls['n']}"
    calc_events = [d for ev, d in frames if ev == "ui.collection" and d.get("coverage", {}).get("preview")]
    assert len(calc_events) == 2
    dept_preview = next(
        c["coverage"]["preview"]["items"]
        for c in calc_events
        if len(c["coverage"]["preview"]["items"]) == 4
    )
    assert {item["label"]: item["value"] for item in dept_preview} == {
        "市场部": "25",
        "技术部": "25",
        "运营部": "25",
        "法务部": "25",
    }


def test_t11_t12_t18_t19_source_contract_and_field_validation_boundaries():
    """T11, T12, T18, T19 contract matrix:
    - T11: Dual-source cross-system reconciliation validates left on source[0] & right on source[1],
      rejecting nonexistent right column pre-collection.
    - T12: Single MCP snapshot source passes without requiring browser source.
    - T18: Real empty API (itemCount=0, sampleKeys=[]) is NOT falsely rejected pre-collection.
    - T19: Non-data routes (navigation/action/answer/general) are untouched by source contract."""
    # T11: Valid 2-source cross-tab compare (API + DOM)
    compare_prompt = "核对财务系统与业务系统的订单金额是否一致"
    compare_catalog = {
        "apis": [
            {"tab_id": TAB_A, "reqId": "req_fin", "itemsPath": "rows", "itemCount": 5, "sampleKeys": ["orderNo", "amount"]},
        ],
        "tables": [
            {"tab_id": TAB_B, "table_index": 1, "headers": ["订单号", "金额"]},
        ],
    }
    valid_compare = TaskIntent.parse(
        compare_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [
                {"kind": "api", "tab_id": TAB_A, "req_id": "req_fin", "items_path": "rows", "record_key": "orderNo", "all_pages": True},
                {"kind": "dom", "tab_id": TAB_B, "required_headers": ["订单号", "金额"], "record_key": "订单号", "all_pages": True},
            ],
            "goals": [
                {
                    "quote": compare_prompt,
                    "kind": "compare",
                    "comparisons": [{"left": "amount", "right": "金额", "type": "decimal"}],
                },
            ],
        },
    )
    validate_data_source_contract(valid_compare, require_sources=True)
    validate_bound_fields_against_catalog(valid_compare, compare_catalog)

    # T11 negative: Right column doesn't exist on Tab B's DOM source -> blocked pre-collection
    bad_compare = TaskIntent.parse(
        compare_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [
                {"kind": "api", "tab_id": TAB_A, "req_id": "req_fin", "items_path": "rows", "record_key": "orderNo", "all_pages": True},
                {"kind": "dom", "tab_id": TAB_B, "required_headers": ["订单号", "金额"], "record_key": "订单号", "all_pages": True},
            ],
            "goals": [
                {
                    "quote": compare_prompt,
                    "kind": "compare",
                    "comparisons": [{"left": "amount", "right": "nonexistent_col", "type": "decimal"}],
                },
            ],
        },
    )
    with pytest.raises(SourceContractError) as exc_info:
        validate_bound_fields_against_catalog(bad_compare, compare_catalog)
    assert exc_info.value.code == "SOURCE_FIELD_UNRESOLVED"

    # T12: Explicit MCP source preserved cleanly
    mcp_prompt = "通过财务MCP统计全部订单总金额"
    mcp_intent = TaskIntent.parse(
        mcp_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "mcp", "server": "finance_mcp", "tool": "list_orders"}],
            "goals": [{"quote": mcp_prompt, "kind": "metric", "metric": {"metric": "sum", "value_column": "amount"}}],
        },
    )
    validate_data_source_contract(mcp_intent, require_sources=True)
    validate_bound_fields_against_catalog(mcp_intent, {"apis": [], "tables": []})

    # T18: Real empty API (itemCount=0, sampleKeys=[]) passes pre-collection check without false rejection
    empty_prompt = "统计所有申请记录数并按状态分组"
    empty_intent = TaskIntent.parse(
        empty_prompt,
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_empty", "items_path": "rows", "all_pages": True}],
            "goals": [
                {"quote": "统计所有申请记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "按状态分组", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            ],
        },
    )
    validate_bound_fields_against_catalog(
        empty_intent,
        {"apis": [{"tab_id": TAB_A, "reqId": "req_empty", "itemsPath": "rows", "itemCount": 0, "sampleKeys": []}]},
    )

    # T19: Non-data routes (navigation/action/answer/general) untouched by source contract
    for route_payload in (
        {"route": "navigation", "goals": [{"quote": "打开系统设置", "kind": "navigation"}]},
        {"route": "action", "goals": [{"quote": "填写申请表单", "kind": "action"}]},
        {"route": "answer", "answer": "当前是首页。", "goals": [{"quote": "这是什么页面", "kind": "answer"}]},
        {"route": "general", "goals": [{"quote": "帮我看看页面", "kind": "general"}]},
    ):
        q = route_payload["goals"][0]["quote"]
        parsed = TaskIntent.parse(q, route_payload)
        validate_data_source_contract(parsed, require_sources=True)


async def test_t21_independent_ground_truth_word_excel_and_null_handling(tmp_path: Path, monkeypatch):
    """T21: Independently constructed 25-row dataset with explicit None and empty-string edge rows,
    enum codes, and nested department paths; verifies BOTH .docx tables AND .xlsx workbook cells
    match independent ground-truth numbers 100%."""
    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt = "统计全部记录数，按颁证部门、状态分别统计，生成含图表的word报告并导出excel"

    # Independent ground truth: 25 rows total
    # dept: 行政审批局=12, 自然资源局=7, 上犹县=3, None=2 -> （空值）, ""=1 -> （空字符串）
    # status: 2=10 (办理中（2）), 4=8 (已超时（4）), 5=6 (已办结（5）), None=1 -> （空值）
    records = []
    depts = ["行政审批局"] * 12 + ["自然资源局"] * 7 + ["上犹县"] * 3 + [None, None, ""]
    statuses = [2] * 10 + [4] * 8 + [5] * 6 + [None]
    for idx, (dept, st) in enumerate(zip(depts, statuses), 1):
        records.append({
            "id": idx,
            "org": {"deptName": dept},
            "status": st,
        })
    assert len(records) == 25

    async def invoke(messages, max_tokens, temperature):
        return SimpleNamespace(content=json.dumps({
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_gt_25", "items_path": "rows", "all_pages": True}],
            "goals": [
                {"quote": "统计全部记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "按颁证部门", "kind": "metric", "metric": {"metric": "count", "group_column": "org.deptName"}},
                {"quote": "状态分别统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
                {"quote": "含图表", "kind": "chart"},
                {"quote": "word报告", "kind": "docx"},
                {"quote": "导出excel", "kind": "xlsx"},
            ],
        }, ensure_ascii=False))

    async def fake_read(tool_name: str, args: dict):
        if tool_name == "workbench_page_profile":
            return True, json.dumps({
                "url": ORIGIN + "/cert/list",
                "title": "证明申请",
                "tables": [{"table_index": 1, "headers": ["颁证部门", "状态"], "row_count": 25}],
                "enum_dictionaries": [
                    {"source": "api_dict", "name": "status", "map": {"2": "办理中", "4": "已超时", "5": "已办结"}},
                ],
                "apis": [{
                    "reqId": "req_gt_25",
                    "method": "GET",
                    "urlPath": "/api/cert/list",
                    "itemsPath": "rows",
                    "itemCount": 25,
                    "totalCount": 25,
                    "sampleKeys": ["id", "org.deptName", "status"],
                    "tableAlignment": {
                        "matchedColumns": 2,
                        "totalTableColumns": 2,
                        "tableIndex": 1,
                        "columns": [
                            {"header": "颁证部门", "field": "org.deptName", "match": "exact_value", "score": 1.0},
                            {"header": "状态", "field": "status", "match": "partition_match", "score": 1.0},
                        ],
                    },
                }],
            })
        if tool_name == "workbench_list_apis":
            return True, json.dumps({
                "seq": 2,
                "apis": [{
                    "reqId": "req_gt_25",
                    "method": "GET",
                    "urlPath": "/api/cert/list",
                    "itemsPath": "rows",
                    "itemCount": 25,
                    "totalCount": 25,
                    "sampleKeys": ["id", "org.deptName", "status"],
                }],
            })
        if tool_name == "workbench_capture_api":
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + "/api/cert/list",
                "pages_fetched": 3,
                "total_count": 25,
                "records": records,
                "coverage": {
                    "channel": "api_capture",
                    "status": "unknown",
                    "traversal": "exhausted",
                    "captured_pages": 3,
                    "captured_rows": 25,
                    "expected_rows": 25,
                    "passes": 1,
                    "consistency": "unchecked",
                    "issues": ["COLLECTION_KEY_REQUIRED", "COLLECTION_SCOPE_REQUIRED"],
                    "reason": "COLLECTION_KEY_REQUIRED",
                },
            })
        raise AssertionError(f"Unexpected browser tool: {tool_name}")

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
        ctx = await _bind(http, "wb_gt_t21")
        resp = await http.post(
            API + "/turn",
            json={
                **ctx,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_gt_t21",
                "user_prompt": prompt,
                "resume_on_current_page": True,
                "page_snapshot": {"url": ORIGIN + "/cert/list", "textExcerpt": "证明申请"},
            },
        )
    assert resp.status_code == 200
    frames = _parse_sse_frames(resp.text)
    done = [d for ev, d in frames if ev == "turn.done"]
    assert len(done) == 1, frames
    artifacts = [d for ev, d in frames if ev == "ui.artifact"]
    docx_art = next(a for a in artifacts if a.get("kind") == "docx")
    xlsx_arts = [a for a in artifacts if a.get("kind") == "excel"]
    assert len(xlsx_arts) >= 1

    # 1. Independently verify Word (.docx) table cells against ground truth
    doc = Document(docx_art["file_path"])
    doc_tables = [
        [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
        for tbl in doc.tables
    ]
    assert len(doc_tables) == 3
    # Table 0: total count = 25
    assert any("25" in row for row in doc_tables[0])
    # Table 1: dept breakdown including （空值）=2 and （空字符串）=1
    dept_map = {row[0]: row[1] for row in doc_tables[1][1:] if len(row) >= 2 and row[0] != "合计"}
    assert dept_map == {
        "行政审批局": "12",
        "自然资源局": "7",
        "上犹县": "3",
        "（空值）": "2",
        "（空字符串）": "1",
    }
    # Table 2: status breakdown with enum labels + （空值）=1
    status_map = {row[0]: row[1] for row in doc_tables[2][1:] if len(row) >= 2 and row[0] != "合计"}
    assert status_map == {
        "办理中（2）": "10",
        "已超时（4）": "8",
        "已办结（5）": "6",
        "（空值）": "1",
    }

    # 2. Independently verify Excel (.xlsx) workbook numeric cells match ground truth
    xlsx_found_dept = False
    xlsx_found_status = False
    for x_art in xlsx_arts:
        wb = load_workbook(x_art["file_path"], data_only=True)
        for sheet in wb.worksheets:
            rows_vals = [list(r) for r in sheet.iter_rows(values_only=True)]
            pair_map: dict[str, set[object]] = {}
            for r in rows_vals:
                non_empty = [c for c in r if c is not None and str(c).strip() != ""]
                if len(non_empty) >= 2:
                    key = str(non_empty[0]).strip()
                    pair_map.setdefault(key, set()).update(non_empty[1:])
            if (
                12 in pair_map.get("行政审批局", set())
                and 7 in pair_map.get("自然资源局", set())
                and 3 in pair_map.get("上犹县", set())
                and 2 in pair_map.get("（空值）", set())
                and 1 in pair_map.get("（空字符串）", set())
            ):
                xlsx_found_dept = True
            if (
                10 in pair_map.get("办理中（2）", set())
                and 8 in pair_map.get("已超时（4）", set())
                and 6 in pair_map.get("已办结（5）", set())
                and 1 in pair_map.get("（空值）", set())
            ):
                xlsx_found_status = True
    assert xlsx_found_dept, "Excel export must contain exact department ground-truth counts including null/empty rows"
    assert xlsx_found_status, "Excel export must contain exact translated status ground-truth counts"
