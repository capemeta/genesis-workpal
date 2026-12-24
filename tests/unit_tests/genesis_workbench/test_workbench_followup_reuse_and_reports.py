"""End-to-end tests for multi-turn dataset reuse (ReuseRead), quote inheritance, multi-sheet Excel, and PPTX reports."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
from openpyxl import load_workbook
from pptx import Presentation
import pytest

from jiuwenswarm.genesis_workbench import history_store, runtime_bridge
from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.task_planning import SourceContractError, TaskIntent

APP = "cloudcertify"
TAB_A = "tab_" + "d" * 32
ORIGIN = "https://cloudcertify.remoteinquest.com:8443"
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


def _setup_runtime(tmp_path: Path, monkeypatch, *, origins_box: dict[str, list[str]]):
    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "operator-followup-1")
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {APP: list(origins_box["origins"])})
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


def test_task_intent_parse_supports_prior_quotes_reuse_and_metric_pptx():
    """Multi-turn quotes from prior_requests are accepted while current-prompt safety invariants still hold."""
    prior = [
        "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告",
    ]
    ds_id = "ds_" + "a" * 32
    raw_excel = {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "reuse", "dataset_id": ds_id}],
        "goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "写入一份Excel中", "kind": "xlsx"},
        ],
    }
    parsed = TaskIntent.parse("把结论写入一份Excel中", raw_excel, prior_requests=prior)
    assert parsed.sources[0].kind == "reuse"
    assert parsed.sources[0].dataset_id == ds_id
    assert parsed.kinds == {"metric", "xlsx"}

    # PPTX is now allowed for metric reports (both data and staged_data), still rejected for raw detail
    raw_ppt = {
        **raw_excel,
        "goals": [*raw_excel["goals"][:3], {"quote": "生成一份PPT汇报", "kind": "pptx"}],
    }
    parsed_ppt = TaskIntent.parse("把结论生成一份PPT汇报", raw_ppt, prior_requests=prior)
    assert "pptx" in parsed_ppt.kinds

    with pytest.raises(ValueError, match="Ambiguous calculation or delivery"):
        TaskIntent.parse(
            "导出明细并生成PPT",
            {
                "route": "data",
                "full_scope": True,
                "sources": [{"kind": "reuse", "dataset_id": ds_id}],
                "goals": [
                    {"quote": "导出明细", "kind": "detail"},
                    {"quote": "生成PPT", "kind": "pptx"},
                ],
            },
        )

    # Unaccounted deliverable in current prompt is still caught even when prior_requests is supplied
    with pytest.raises(ValueError, match="Unaccounted text"):
        TaskIntent.parse("把结论写入一份Excel中并生成PPT", raw_excel, prior_requests=prior)

    # Fabricated quote not in current prompt OR prior_requests is still rejected
    bad_quote = {
        **raw_excel,
        "goals": [
            {"quote": "完全编造的不存在片段", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "写入一份Excel中", "kind": "xlsx"},
        ],
    }
    with pytest.raises(ValueError, match="Unknown quote"):
        TaskIntent.parse("把结论写入一份Excel中", bad_quote, prior_requests=prior)


async def test_multiturn_followup_reuses_dataset_for_multisheet_excel_and_pptx_and_enforces_origin_guard(
    tmp_path: Path, monkeypatch,
):
    """Real multi-turn flow:
    - Turn 1: live API capture (3 rows) + 3 metrics + Word report; persists last_data_context.json.
    - Turn 2 (after clearing in-memory entry.last_data_summary to simulate restart):
      '把结论写入一份Excel中' -> reuses Turn 1 dataset with 0 browser captures -> produces 1 multi-sheet .xlsx
      with Chinese headers & translated enum labels.
    - Turn 3: '把结论生成一份带图表的PPT汇报' -> reuses Turn 1 dataset with 0 browser captures -> produces 1 16:9 .pptx
      with cover, KPI summary, 2 chart+table slides, and scope slide.
    - Turn 4: revoking allowed_origins blocks ReuseRead (fail-closed security boundary).
    """
    origins_box = {"origins": [ORIGIN]}
    bridge, app = _setup_runtime(tmp_path, monkeypatch, origins_box=origins_box)

    state = {
        "capture_calls": 0,
        "last_reusable_id": None,
        "seen_prior_summaries": [],
    }

    prompt1 = (
        "统计下证明申请的所有记录数，并且颁证部门统计、状态这两个维度统计，"
        "然后生成一份包含统计图表的word文档报告"
    )
    prompt2 = "把结论写入一份Excel中"
    prompt3 = "把结论生成一份带图表的PPT汇报"

    async def invoke(messages, max_tokens, temperature):
        payload = json.loads(messages[1]["content"])
        req = payload["request"]
        avail = payload["available"]
        if isinstance(avail.get("prior_turn_summary"), dict):
            state["seen_prior_summaries"].append(avail["prior_turn_summary"])
        if req == prompt1:
            return SimpleNamespace(content=json.dumps({
                "route": "data",
                "full_scope": True,
                "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_live", "items_path": "rows", "all_pages": True}],
                "goals": [
                    {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                    {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
                    {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
                    {"quote": "包含统计图表", "kind": "chart"},
                    {"quote": "word文档报告", "kind": "docx"},
                ],
            }, ensure_ascii=False))
        if req == prompt2:
            reusable_id = avail["prior_turn_summary"]["reusable_dataset_id"]
            state["last_reusable_id"] = reusable_id
            return SimpleNamespace(content=json.dumps({
                "route": "data",
                "full_scope": True,
                "sources": [{"kind": "reuse", "dataset_id": reusable_id}],
                "goals": [
                    {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                    {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
                    {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
                    {"quote": "写入一份Excel中", "kind": "xlsx"},
                ],
            }, ensure_ascii=False))
        if req == prompt3:
            reusable_id = avail["prior_turn_summary"]["reusable_dataset_id"]
            return SimpleNamespace(content=json.dumps({
                "route": "data",
                "full_scope": True,
                "sources": [{"kind": "reuse", "dataset_id": reusable_id}],
                "goals": [
                    {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                    {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
                    {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
                    {"quote": "带图表", "kind": "chart"},
                    {"quote": "PPT汇报", "kind": "pptx"},
                ],
            }, ensure_ascii=False))
        raise AssertionError(f"Unexpected prompt: {req}")

    async def fake_read(tool_name: str, args: dict):
        if tool_name == "workbench_page_profile":
            return True, json.dumps({
                "url": ORIGIN + "/staging/proofApply",
                "title": "证明申请",
                "tables": [{"table_index": 1, "headers": ["颁证部门", "状态"], "row_count": 3}],
                "enum_dictionaries": [
                    {"source": "api_dict", "name": "proof_status", "map": {"2": "已回执", "4": "已超时"}},
                ],
                "apis": [{
                    "reqId": "req_cert_live",
                    "method": "GET",
                    "urlPath": "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "sampleKeys": ["id", "certification.dept.deptName", "status"],
                    "tableAlignment": {
                        "matchedColumns": 2,
                        "totalTableColumns": 2,
                        "tableIndex": 1,
                        "columns": [
                            {"header": "颁证部门", "field": "certification.dept.deptName", "match": "exact_value", "score": 1.0},
                            {"header": "状态", "field": "status", "match": "partition_match", "score": 1.0},
                        ],
                    },
                }],
            })
        if tool_name == "workbench_list_apis":
            return True, json.dumps({
                "seq": 3,
                "apis": [{
                    "reqId": "req_cert_live",
                    "method": "GET",
                    "urlPath": "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "sampleKeys": ["id", "certification.dept.deptName", "status"],
                }],
            })
        if tool_name == "workbench_capture_api":
            state["capture_calls"] += 1
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                "pages_fetched": 1,
                "total_count": 3,
                "records": [
                    {"id": 1, "certification": {"dept": {"deptName": "行政审批局"}}, "status": 2},
                    {"id": 2, "certification": {"dept": {"deptName": "行政审批局"}}, "status": 4},
                    {"id": 3, "certification": {"dept": {"deptName": "=自然资源局"}}, "status": 2},
                ],
                "coverage": {
                    "channel": "api_capture",
                    "status": "unknown",
                    "traversal": "exhausted",
                    "captured_pages": 1,
                    "captured_rows": 3,
                    "expected_rows": 3,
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
        session_id = "wb_reuse_multiformat"
        ctx = await _bind(http, session_id)

        # Turn 1: Live capture + Word report
        r1 = await http.post(
            API + "/turn",
            json={
                **ctx,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_t1_word",
                "user_prompt": prompt1,
                "page_snapshot": {
                    "url": ORIGIN + "/staging/proofApply",
                    "textExcerpt": "证明申请",
                },
                "captured_apis": [{
                    "reqId": "req_cert_live",
                    "method": "GET",
                    "urlPath": "/cloudcertify/cert/application/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "sampleKeys": ["id", "certification.dept.deptName", "status"],
                }],
            },
        )
        assert r1.status_code == 200
        frames1 = _parse_sse_frames(r1.text)
        done1 = [d for ev, d in frames1 if ev == "turn.done"]
        assert len(done1) == 1, frames1
        assert state["capture_calls"] == 1

        # Simulate backend restart: clear in-memory last_data_summary, persist file must restore it
        entry = bridge._sessions[session_id]
        entry.last_data_summary = None
        assert (entry.session_dir / "last_data_context.json").is_file()

        # Persist Turn 1 user prompt in history (same as frontend/session store does)
        history_path = entry.session_dir / "messages.json"
        history_path.write_text(
            json.dumps([{"id": "u1", "role": "user", "content": prompt1}], ensure_ascii=False),
            encoding="utf-8",
        )

        # Turn 2: Follow-up Excel export reuses Turn 1 dataset (0 live browser captures!) -> 1 multi-sheet .xlsx
        r2 = await http.post(
            API + "/turn",
            json={
                **ctx,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_t2_excel",
                "user_prompt": prompt2,
                "page_snapshot": {"url": ORIGIN + "/staging/proofApply", "textExcerpt": "证明申请"},
            },
        )
        assert r2.status_code == 200
        frames2 = _parse_sse_frames(r2.text)
        done2 = [d for ev, d in frames2 if ev == "turn.done"]
        assert len(done2) == 1, frames2
        assert state["capture_calls"] == 1, "Turn 2 MUST reuse Turn 1 dataset without re-fetching browser API"
        artifacts2 = [d for ev, d in frames2 if ev == "ui.artifact"]
        assert len(artifacts2) == 1, f"Must deliver ONE unified multi-sheet Excel, got {len(artifacts2)}"
        assert artifacts2[0]["filename"].endswith(".xlsx")
        wb = load_workbook(artifacts2[0]["file_path"])
        assert wb.sheetnames[0] == "统计总览"
        assert len(wb.sheetnames) == 3, f"Expected Overview + 2 dimension sheets, got {wb.sheetnames}"
        status_sheet_values = [
            str(cell)
            for row in wb[wb.sheetnames[2]].iter_rows(values_only=True)
            for cell in row
            if cell is not None
        ]
        assert any("已回执" in v for v in status_sheet_values), status_sheet_values
        # Formula-injection check on '=自然资源局'
        dept_sheet_values = [
            str(cell)
            for row in wb[wb.sheetnames[1]].iter_rows(values_only=True)
            for cell in row
            if cell is not None
        ]
        assert any(v.startswith("'=自然资源局") for v in dept_sheet_values), dept_sheet_values

        # Turn 3: Follow-up PPTX deck with charts reuses Turn 1 dataset (still 0 extra browser captures!)
        r3 = await http.post(
            API + "/turn",
            json={
                **ctx,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_t3_pptx",
                "user_prompt": prompt3,
                "page_snapshot": {"url": ORIGIN + "/staging/proofApply", "textExcerpt": "证明申请"},
            },
        )
        assert r3.status_code == 200
        frames3 = _parse_sse_frames(r3.text)
        done3 = [d for ev, d in frames3 if ev == "turn.done"]
        assert len(done3) == 1, frames3
        assert state["capture_calls"] == 1, "Turn 3 PPTX MUST reuse Turn 1 dataset without re-fetching browser API"
        artifacts3 = [d for ev, d in frames3 if ev == "ui.artifact"]
        assert len(artifacts3) == 1 and artifacts3[0]["filename"].endswith(".pptx")
        prs = Presentation(artifacts3[0]["file_path"])
        assert len(prs.slides) == 5  # Cover + KPI Overview + 2 dimension slides + Data Scope slide
        all_slide_text = "\n".join(
            shape.text for slide in prs.slides for shape in slide.shapes if shape.has_text_frame
        )
        assert "颁证部门" in all_slide_text
        assert "状态" in all_slide_text

        # Security check: revoking origin strips reusable_dataset_id from summary
        origins_box["origins"] = ["https://different-origin.example.com"]
        revoked_summary = runtime_bridge._load_reusable_last_data_summary(
            entry.session_dir,
            None,
            app_id=APP,
            allowed_origins=origins_box["origins"],
        )
        assert revoked_summary is not None
        assert "reusable_dataset_id" not in revoked_summary
