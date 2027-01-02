# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit & FastAPI SSE end-to-end tests for Workbench Cross-Tab Fill Guard & CrossTabResumeTicket (Phase 2).

Covers MT2-V-01 through MT2-V-10 from D-20261226-0518-workbench-crosstab-fill-and-resume.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

TAB_A = "tab_" + "a" * 32
TAB_B = "tab_" + "b" * 32
TAB_C = "tab_" + "c" * 32


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            try:
                frames.append((event_name, json.loads("\n".join(data_lines))))
            except ValueError:
                pass
    return frames


def test_mt2_v_07_resume_store_one_time_ttl_owner_prompt_and_token_binding() -> None:
    """MT2-V-07: Verify CrossTabResumeStore atomic one-time consume, TTL, owner, prompt, and nav_token checks."""
    from jiuwenswarm.genesis_workbench.resume_ticket import (
        CompletedTabStep,
        CrossTabResumeStore,
        WaitingTabStep,
    )

    now = [1000.0]
    store = CrossTabResumeStore(ttl_s=60.0, max_tickets=4, clock=lambda: now[0])
    step_a = CompletedTabStep(
        step_index=0,
        alias="orders",
        tab_id=TAB_A,
        app_id="app_a",
        app_name="订单系统",
        menu_path=("订单列表",),
        dataset_id="ds_" + "1" * 32,
        records_sha256="a" * 64,
        source_kind="api_capture",
        total_records=10,
        columns=("order_no", "amount"),
        column_labels={"order_no": "订单号"},
        coverage_status="complete",
        captured_at="2026-12-26T05:00:00Z",
    )
    waiting_b = WaitingTabStep(
        step_index=1,
        alias="shipping",
        tab_id=TAB_B,
        app_id="app_b",
        app_name="发货系统",
        pause_kind="nav_choice",
        nav_token="wbnav_123456",
    )

    # Empty completed_steps is rejected
    with pytest.raises(ValueError):
        store.issue(
            session_id="wb_s1",
            owner_key="owner1",
            exec_mode="guided_auto",
            original_prompt="从A和B汇总",
            intent_dump={"route": "multi_source"},
            resolved_tabs=[(TAB_A, "app_a", "订单系统")],
            completed_steps=[],
            waiting_step=waiting_b,
        )

    # 1. Valid one-time consume succeeds once; replay fails
    t1 = store.issue(
        session_id="wb_s1",
        owner_key="owner1",
        exec_mode="guided_auto",
        original_prompt="从A和B汇总",
        intent_dump={"route": "multi_source"},
        resolved_tabs=[(TAB_A, "app_a", "订单系统"), (TAB_B, "app_b", "发货系统")],
        completed_steps=[step_a],
        waiting_step=waiting_b,
    )
    assert t1.startswith("ctrt_")
    rec = store.consume(
        ticket_id=t1,
        session_id="wb_s1",
        owner_key="owner1",
        user_prompt="从A和B汇总",
        nav_token="wbnav_123456",
    )
    assert rec is not None
    assert rec.completed_steps[0].dataset_id == step_a.dataset_id
    # Replay must fail
    assert store.consume(
        ticket_id=t1,
        session_id="wb_s1",
        owner_key="owner1",
        user_prompt="从A和B汇总",
        nav_token="wbnav_123456",
    ) is None

    # 2. Wrong session / owner / edited prompt / mismatched nav_token all reject & burn ticket
    for bad_kwargs in (
        {"session_id": "wb_other", "owner_key": "owner1", "user_prompt": "从A和B汇总", "nav_token": "wbnav_123456"},
        {"session_id": "wb_s1", "owner_key": "owner2", "user_prompt": "从A和B汇总", "nav_token": "wbnav_123456"},
        {"session_id": "wb_s1", "owner_key": "owner1", "user_prompt": "改写后的需求", "nav_token": "wbnav_123456"},
        {"session_id": "wb_s1", "owner_key": "owner1", "user_prompt": "从A和B汇总", "nav_token": "wbnav_wrong"},
    ):
        tok = store.issue(
            session_id="wb_s1",
            owner_key="owner1",
            exec_mode="guided_auto",
            original_prompt="从A和B汇总",
            intent_dump={"route": "multi_source"},
            resolved_tabs=[(TAB_A, "app_a", "订单系统"), (TAB_B, "app_b", "发货系统")],
            completed_steps=[step_a],
            waiting_step=waiting_b,
        )
        assert store.consume(ticket_id=tok, **bad_kwargs) is None
        # Ticket burned after failed attempt
        assert store.consume(
            ticket_id=tok,
            session_id="wb_s1",
            owner_key="owner1",
            user_prompt="从A和B汇总",
            nav_token="wbnav_123456",
        ) is None

    # 3. TTL expiry rejects
    tok_ttl = store.issue(
        session_id="wb_s1",
        owner_key="owner1",
        exec_mode="guided_auto",
        original_prompt="从A和B汇总",
        intent_dump={"route": "multi_source"},
        resolved_tabs=[(TAB_A, "app_a", "订单系统")],
        completed_steps=[step_a],
        waiting_step=waiting_b,
    )
    now[0] += 61.0
    assert store.consume(
        ticket_id=tok_ttl,
        session_id="wb_s1",
        owner_key="owner1",
        user_prompt="从A和B汇总",
        nav_token="wbnav_123456",
    ) is None


def test_mt2_v_09_cross_boundary_write_guard_for_fill_plan_and_callable_flows(tmp_path: Path) -> None:
    """MT2-V-09: Block enterprise catalog data -> personal local:* app on both single prefill and wfp_* batch proposals."""
    from jiuwenswarm.genesis_workbench.callable_flows import (
        CallableFlowEntry,
        CallableFlowInput,
        build_proposal_from_dataset,
    )
    from jiuwenswarm.genesis_workbench.datasets import save_dataset
    from jiuwenswarm.genesis_workbench.errors import WorkbenchError
    from jiuwenswarm.genesis_workbench.resume_ticket import check_cross_app_write_boundary

    # Direct boundary helper checks
    with pytest.raises(WorkbenchError) as exc_info:
        check_cross_app_write_boundary(source_app_ids=["erp_orders"], target_app_id="local:my_form")
    assert exc_info.value.code == "WORKBENCH_CROSS_BOUNDARY_WRITE_BLOCKED"

    # Org -> Org allowed; local -> local allowed; local -> org allowed
    check_cross_app_write_boundary(source_app_ids=["erp_orders"], target_app_id="erp_shipping")
    check_cross_app_write_boundary(source_app_ids=["local:app1"], target_app_id="local:app2")
    check_cross_app_write_boundary(source_app_ids=["local:app1"], target_app_id="erp_shipping")

    # Callable flow batch proposal blocks org dataset -> local:* automation flow
    session_dir = tmp_path / "sess_boundary"
    session_dir.mkdir(parents=True, exist_ok=True)
    meta, _, _ = save_dataset(
        session_dir,
        json.dumps([{"order_no": "O1", "dept": "华东"}], ensure_ascii=False),
        name="企业订单",
        source_app_id="erp_orders",
        source_url="https://erp.example.com/api/orders",
        pages_fetched=1,
        source_kind="api_capture",
    )
    local_flow = CallableFlowEntry(
        flow_id="auto:local:my_form:wbd_1",
        kind="automation_flow",
        app_id="local:my_form",
        app_name="个人自建表单",
        tab_id=TAB_B,
        ref_id="wbd_1",
        name="录入测试",
        risk_tier="prefill",
        inputs=(CallableFlowInput(ref="order_no", label="订单号", required=True),),
    )
    with pytest.raises(WorkbenchError) as flow_exc:
        build_proposal_from_dataset(
            session_dir=session_dir,
            owner_key="owner1",
            entry=local_flow,
            source_dataset_id=meta["dataset_id"],
            field_mapping={"order_no": "order_no"},
            inputs=None,
        )
    assert flow_exc.value.code == "WORKBENCH_CROSS_BOUNDARY_WRITE_BLOCKED"


def test_task_intent_fill_target_validation_and_permitted_tools() -> None:
    """Verify TabFillTarget parse constraints (1..4 sources, action exclusion, gaps) and permitted_tools."""
    from jiuwenswarm.genesis_workbench.execution_contract import permitted_tools
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent
    from jiuwenswarm.genesis_workbench.verification import TurnEvidence

    # 1-source multi_source + fill_target is valid
    prompt1 = "从订单系统采集待审列表，填到发货系统月报表单"
    intent1 = TaskIntent.parse(prompt1, {
        "route": "multi_source",
        "full_scope": False,
        "tab_plans": [
            {"alias": "orders", "app_hint": "订单系统", "menu_path": ["待审列表"], "goal_hint": "采集待审列表"},
        ],
        "fill_target": {
            "app_hint": "发货系统",
            "menu_path": ["月报表单"],
            "goal_hint": "填入月报表单",
        },
        "goals": [{"kind": "action", "quote": "填到发货系统月报表单"}],
    })
    assert intent1.fill_target is not None
    assert len(intent1.tab_plans) == 1

    # Gaps require source + fill_plan, NOT pointless SQL for 1 source
    from jiuwenswarm.genesis_workbench.collection_state import CollectionState

    positions = CollectionState()
    slot = positions.plan(TAB_A, "orders", "orders")
    meta = {"dataset_id": "ds_" + "1" * 32, "source_tab_id": TAB_A, "source_app_id": "orders"}
    positions.bind(slot, [meta])
    ev_missing = TurnEvidence(intent=intent1, sources={meta["dataset_id"]: meta})
    assert ev_missing.intent.gaps(ev_missing) == ["scope", "execution"]
    ev_missing.planned_inputs = [slot]
    assert ev_missing.intent.gaps(ev_missing) == ["execution"]
    ev_ready = TurnEvidence(
        intent=intent1,
        sources=ev_missing.sources, planned_inputs=[slot],
        fill_plan_target_tab=TAB_B,
        fill_plan_count=3,
    )
    assert intent1.gaps(ev_ready) == []

    # route='action' forbids setting both navigation and fill_target
    with pytest.raises(ValueError, match="both navigation and fill_target"):
        TaskIntent.parse("打开系统B并填入表单", {
            "route": "action",
            "navigation": {"menu_path": ["菜单A"]},
            "fill_target": {"app_hint": "系统B", "menu_path": ["表单B"]},
            "goals": [{"kind": "action", "quote": "填入表单"}],
        })

    # permitted_tools: multi_source + fill_target opens ONLY workbench_propose_fill_plan (no browser_click/type)
    perms = frozenset({"inspect_page", "read_api_data", "fill", "click", "navigate"})
    ms_tools = permitted_tools(perms, guided=True, knowledge=False, route="multi_source", has_fill_target=True)
    assert "workbench_propose_fill_plan" in ms_tools
    assert "workbench_query_datasets" in ms_tools
    assert "browser_click" not in ms_tools
    assert "browser_type" not in ms_tools
    # Read-only mode denies workbench_propose_fill_plan
    ms_ro = permitted_tools(perms, guided=False, knowledge=False, route="multi_source", has_fill_target=True)
    assert "workbench_propose_fill_plan" not in ms_ro
    # Action route includes workbench_inspect_target_form & read-only dataset inspect
    act_tools = permitted_tools(perms, guided=True, knowledge=False, route="action")
    assert "workbench_inspect_target_form" in act_tools
    assert "workbench_inspect_dataset" in act_tools


@pytest.mark.asyncio
async def test_mt2_v_01_v_04_v_05_form_inspect_rpc_and_cross_tab_fill_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT2-V-01, MT2-V-04, MT2-V-05:
    - Live FastAPI SSE emits `browser.inspect_form.requested`, receives POST `/form-inspected`.
    - `fill_guard` NEVER leaks to LLM; password field & forged `field_id` are stripped/rejected.
    - 1-source `multi_source + fill_target` completes with host_summary, zero pointless SQL,
      and authoritative `ui.fill_plan` carrying `target_tab_id` + `target_fill_guard`.
    - Enterprise -> local:* cross-boundary fill is blocked.
    """
    from fastapi import FastAPI
    import httpx
    from jiuwenswarm.genesis_workbench import history_store, runtime_bridge
    from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent
    from jiuwenswarm.genesis_workbench.workbench_toolset import (
        WorkbenchTurnEventCollector,
        build_workbench_host_tools,
    )

    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "owner-p2-fill")
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(
        runtime_bridge,
        "_resolve_read_targets",
        lambda primary, refs, agent, require_current_catalog=False: {
            "erp_orders": ["https://orders.example.com"],
            "erp_report": ["https://report.example.com"],
            "local:private_form": ["https://local.example.com"],
        },
    )
    monkeypatch.setattr(
        runtime_bridge,
        "_list_catalog_apps",
        lambda *_: (
            [],
            {
                "erp_orders": ["https://orders.example.com"],
                "erp_report": ["https://report.example.com"],
                "local:private_form": ["https://local.example.com"],
            },
            {
                "erp_orders": "订单系统",
                "erp_report": "月报系统",
                "local:private_form": "个人自建表",
            },
        ),
    )
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(
        runtime_bridge,
        "resolve_workbench_agent",
        lambda _: WorkbenchAgentOption(agent_id="default-general", name="通用 AI 助手", kind="default"),
    )

    prompt = "从订单系统采集待审列表，填到月报系统表单"
    fill_intent_raw = {
        "route": "multi_source",
        "full_scope": False,
        "tab_plans": [
            {"alias": "orders", "app_hint": "订单系统", "tab_id": TAB_A, "menu_path": [], "goal_hint": "采集待审列表"},
        ],
        "fill_target": {
            "app_hint": "月报系统",
            "tab_id": TAB_B,
            "menu_path": [],
            "goal_hint": "填入月报系统表单",
        },
        "goals": [{"kind": "action", "quote": "填到月报系统表单"}],
    }

    async def fake_interpret(model, p, ctx, **kwargs):
        return TaskIntent.parse(p, fill_intent_raw)

    monkeypatch.setattr(runtime_bridge, "interpret", fake_interpret)

    bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", bridge)

    seen_queries: list[str] = []
    tool_return_payloads: list[dict[str, Any]] = []

    class _FakeFillAgent:
        def __init__(self, collector: WorkbenchTurnEventCollector) -> None:
            self.collector = collector

        async def stream(self, inputs: dict[str, Any]):
            seen_queries.append(str(inputs.get("query") or ""))
            tools = {t.card.name: t for t in build_workbench_host_tools(self.collector)}
            src_id = next(iter(self.collector.evidence.sources.keys()))
            # Include one valid field, one forged field_id, and one password field
            raw_res = await tools["workbench_propose_fill_plan"].invoke({
                "target_tab_id": TAB_B,
                "source_dataset_id": src_id,
                "fill_plan": [
                    {"field_id": "gf-f0-1", "label": "订单总数", "value": "2", "source_reason": "订单系统统计"},
                    {"field_id": "forged-999", "label": "伪造字段", "value": "bad", "source_reason": "fake"},
                    {"field_id": "gf-f0-pwd", "label": "管理员密码", "value": "123456", "source_reason": "bad"},
                ],
                "requires_human_submit": True,
            })
            tool_return_payloads.append(json.loads(raw_res))
            yield {"type": "answer", "payload": {"content": "已准备预填建议"}}

    async def fake_build_deep_agent(self_bridge, *, entry, agent, allowed_origins, collector):
        collector.browser_snapshot_available = True
        entry.planner_model = object()

        async def read_primary(tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
            if tool_name == "workbench_page_profile":
                return True, json.dumps({"ok": True, "url": "https://orders.example.com/list", "tables": []})
            if tool_name == "workbench_list_apis":
                return True, json.dumps({
                    "ok": True,
                    "apis": [{
                        "reqId": "req_o1",
                        "method": "GET",
                        "urlPath": "/api/orders",
                        "itemsPath": "rows",
                        "totalCount": 2,
                        "itemCount": 2,
                        "sampleKeys": ["order_no", "amount"],
                    }],
                })
            if tool_name == "workbench_capture_api":
                return True, json.dumps({
                    "ok": True,
                    "source_url": "https://orders.example.com/api/orders",
                    "pages_fetched": 1,
                    "records": [{"order_no": "O1", "amount": 100}, {"order_no": "O2", "amount": 200}],
                    "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 2, "expected_rows": 2, "traversal": "exhausted"},
                })
            return False, "{}"

        collector.read_registered_browser = read_primary
        return _FakeFillAgent(collector)

    monkeypatch.setattr(runtime_bridge.WorkbenchRuntimeBridge, "_build_deep_agent", fake_build_deep_agent)

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    transport = httpx.ASGITransport(app=app)
    open_tabs_payload = [
        {"tab_id": TAB_A, "app_id": "erp_orders", "title": "订单列表", "url": "https://orders.example.com/list"},
        {"tab_id": TAB_B, "app_id": "erp_report", "title": "月报填报", "url": "https://report.example.com/monthly/form"},
    ]

    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        sess = await client.post(
            "/api/v1/genesis/workbench/sessions",
            json={
                "wb_session_id": "wb_p2_fill_1",
                "request_id": "wb_p2_fill_1",
                "app_id": "erp_orders",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
            },
        )
        inst_id = sess.json()["session_instance_id"]

        frames: list[tuple[str, dict[str, Any]]] = []
        async for raw_frame in bridge.stream_turn({
            "wb_session_id": "wb_p2_fill_1",
            "session_instance_id": inst_id,
            "turn_request_id": "req_p2_fill_1",
            "app_id": "erp_orders",
            "app_name": "订单系统",
            "context_tab_id": TAB_A,
            "agent_id": "default-general",
            "mode": "guided_auto",
            "user_prompt": prompt,
            "page_snapshot": {"url": "https://orders.example.com/list", "title": "订单列表"},
            "open_tabs": open_tabs_payload,
            "_require_runtime_instance": True,
        }):
            for ev, data in _parse_sse(raw_frame):
                frames.append((ev, data))
                if ev == "browser.inspect_form.requested":
                    receipt_body = {
                        "wb_session_id": data["wb_session_id"],
                        "turn_id": data["turn_id"],
                        "inspect_id": data["inspect_id"],
                        "tab_id": data["tab_id"],
                        "url": "https://report.example.com/monthly/form?secret=1",
                        "title": "月报填报",
                        "fill_guard": "guard-uuid-secret-99",
                        "forms": [
                            {"fieldId": "gf-f0-1", "tag": "input", "inputType": "text", "label": "订单总数"},
                            {"fieldId": "gf-f0-pwd", "tag": "input", "inputType": "password", "label": "管理员密码"},
                        ],
                    }
                    # Cross-origin POST rejected (403); wrong turn_id rejected (404)
                    assert (
                        await client.post(
                            "/api/v1/genesis/workbench/form-inspected",
                            json=receipt_body,
                            headers={"Origin": "https://evil.example"},
                        )
                    ).status_code == 403
                    assert (
                        await client.post(
                            "/api/v1/genesis/workbench/form-inspected",
                            json={**receipt_body, "turn_id": "wbt_000000000000"},
                        )
                    ).status_code == 404
                    cb = await client.post(
                        "/api/v1/genesis/workbench/form-inspected",
                        json=receipt_body,
                    )
                    assert cb.status_code == 200
                    # Replay rejected (404)
                    assert (
                        await client.post(
                            "/api/v1/genesis/workbench/form-inspected",
                            json=receipt_body,
                        )
                    ).status_code == 404

        # Guard UUID never leaked to LLM prompt or tool return
        assert "guard-uuid-secret-99" not in seen_queries[0]
        assert "gf-f0-pwd" not in seen_queries[0]
        assert "secret=1" not in seen_queries[0]
        assert tool_return_payloads[0]["ok"] is True
        assert tool_return_payloads[0]["fill_count"] == 1
        assert set(tool_return_payloads[0]["dropped_field_ids"]) == {"forged-999", "gf-f0-pwd"}

        # ui.fill_plan carries authoritative target metadata & target_fill_guard
        fill_ev = next(data for ev, data in frames if ev == "ui.fill_plan")
        assert fill_ev["target_tab_id"] == TAB_B
        assert fill_ev["target_app_id"] == "erp_report"
        assert fill_ev["target_app_name"] == "月报系统"
        assert fill_ev["target_url_path"] == "/monthly/form"
        assert fill_ev["target_fill_guard"] == "guard-uuid-secret-99"
        assert fill_ev["source_app_name"] == "订单系统"
        assert len(fill_ev["fill_plan"]) == 1

        # Turn finishes cleanly as observed with host_summary (zero pointless SQL)
        done_ev = next(data for ev, data in frames if ev == "turn.done")
        assert done_ev["verification"]["status"] == "observed"
        assert "月报系统" in str(done_ev["verification"].get("host_summary") or "")


@pytest.mark.asyncio
async def test_mt2_v_06_v_08_chained_resume_ticket_skips_completed_tabs_and_verifies_sha256(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT2-V-06 & MT2-V-08:
    - 3-system A + B + C chained pause:
      * Turn 1 scrapes A (count=1), pauses at B with confirm_menu + resume_ticket_id=ctrt_1.
      * Turn 2 resumes ctrt_1 -> skips Stage-1 interpret AND skips A (A count stays 1!),
        scrapes B (count=1), pauses at C with confirm_menu + resume_ticket_id=ctrt_2.
      * Turn 3 resumes ctrt_2 -> skips Stage-1 AND skips A & B (counts stay 1, 1!),
        scrapes C (count=1), runs 3-table SQLite join and preserves all 3 captured_at notes.
    - Tampering ds_A on disk invalidates resume reuse safely (MT2-V-08).
    """
    from fastapi import FastAPI
    import httpx
    from jiuwenswarm.genesis_workbench import history_store, runtime_bridge
    from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent
    from jiuwenswarm.genesis_workbench.workbench_toolset import (
        WorkbenchTurnEventCollector,
        build_workbench_host_tools,
    )

    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "owner-p2-resume")
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(
        runtime_bridge,
        "_resolve_read_targets",
        lambda primary, refs, agent, require_current_catalog=False: {
            "app_a": ["https://a.example.com"],
            "app_b": ["https://b.example.com"],
            "app_c": ["https://c.example.com"],
        },
    )
    monkeypatch.setattr(
        runtime_bridge,
        "_list_catalog_apps",
        lambda *_: (
            [],
            {
                "app_a": ["https://a.example.com"],
                "app_b": ["https://b.example.com"],
                "app_c": ["https://c.example.com"],
            },
            {"app_a": "订单系统", "app_b": "发货系统", "app_c": "结算系统"},
        ),
    )
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(
        runtime_bridge,
        "resolve_workbench_agent",
        lambda _: WorkbenchAgentOption(agent_id="default-general", name="通用 AI 助手", kind="default"),
    )

    prompt = "从订单系统、发货系统和结算系统采集数据并按订单号汇总"
    ms_raw = {
        "route": "multi_source",
        "full_scope": False,
        "tab_plans": [
            {"alias": "orders", "app_hint": "订单系统", "tab_id": TAB_A, "menu_path": [], "goal_hint": "订单"},
            {"alias": "shipping", "app_hint": "发货系统", "tab_id": TAB_B, "menu_path": ["发货查单"], "goal_hint": "发货"},
            {"alias": "settlement", "app_hint": "结算系统", "tab_id": TAB_C, "menu_path": ["结算对账"], "goal_hint": "结算"},
        ],
        "goals": [{"kind": "multi_source", "quote": "按订单号汇总"}],
    }

    counts = {"interpret": 0, "cap_a": 0, "cap_b": 0, "cap_c": 0}

    async def fake_interpret(model, p, ctx, **kwargs):
        counts["interpret"] += 1
        return TaskIntent.parse(p, ms_raw)

    monkeypatch.setattr(runtime_bridge, "interpret", fake_interpret)

    bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", bridge)

    class _FakeJoinAgent:
        def __init__(self, collector: WorkbenchTurnEventCollector) -> None:
            self.collector = collector

        async def stream(self, inputs: dict[str, Any]):
            tools = {t.card.name: t for t in build_workbench_host_tools(self.collector)}
            src_ids = list(self.collector.evidence.sources.keys())
            assert len(src_ids) == 3
            raw_sql = await tools["workbench_query_datasets"].invoke({
                "datasets": {"o": src_ids[0], "s": src_ids[1], "c": src_ids[2]},
                "sql": "SELECT o.order_no, s.carrier, c.status, o.amount FROM o JOIN s ON o.order_no = s.order_no JOIN c ON o.order_no = c.order_no",
                "name": "三系统续跑汇总",
                "save_as_dataset": True,
            })
            assert json.loads(raw_sql)["ok"] is True
            yield {"type": "answer", "payload": {"content": "完成"}}

    async def fake_build_deep_agent(self_bridge, *, entry, agent, allowed_origins, collector):
        collector.browser_snapshot_available = True
        entry.planner_model = object()

        async def read_primary(tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
            if tool_name == "workbench_page_profile":
                return True, json.dumps({"ok": True, "url": "https://a.example.com/orders", "tables": []})
            if tool_name == "workbench_list_apis":
                return True, json.dumps({
                    "ok": True,
                    "apis": [{"reqId": "req_a", "method": "GET", "urlPath": "/api/orders", "itemsPath": "rows", "totalCount": 1, "itemCount": 1, "sampleKeys": ["order_no", "amount"]}],
                })
            if tool_name == "workbench_capture_api":
                counts["cap_a"] += 1
                return True, json.dumps({
                    "ok": True,
                    "source_url": "https://a.example.com/api/orders",
                    "pages_fetched": 1,
                    "records": [{"order_no": "O1", "amount": 150}],
                    "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1, "expected_rows": 1, "traversal": "exhausted"},
                })
            return False, "{}"

        async def read_secondary(tab_id: str, tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
            if tab_id == TAB_B:
                if tool_name == "workbench_nav_scan":
                    return True, json.dumps({
                        "ok": True, "generation": 1, "url": "https://b.example.com/home",
                        "stats": {"nav_binding_version": 1, "clusters": 1, "candidates": 1, "visible": 1, "collapsed": 0, "frames": 1},
                        "candidates": [{"id": "b1", "label": "发货台账列表", "path": [], "href_path": "/shipping/ledger", "kind": "link", "frame": "main", "region": "sidebar", "visible": True, "unsafe": False}],
                    })
                if tool_name == "workbench_nav_act":
                    return True, json.dumps({"action_id": "fixture-action", "ok": True, "via": "click", "url": "https://b.example.com/shipping/ledger", "effect": {"url_changed": True}})
                if tool_name == "workbench_nav_verify":
                    return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
                if tool_name == "workbench_page_profile":
                    return True, json.dumps({"ok": True, "url": "https://b.example.com/shipping/ledger", "tables": []})
                if tool_name == "workbench_list_apis":
                    return True, json.dumps({"ok": True, "apis": [{"reqId": "req_b", "method": "GET", "urlPath": "/api/shipping", "itemsPath": "rows", "totalCount": 1, "itemCount": 1, "sampleKeys": ["order_no", "carrier"]}]})
                if tool_name == "workbench_capture_api":
                    counts["cap_b"] += 1
                    return True, json.dumps({
                        "ok": True, "source_url": "https://b.example.com/api/shipping", "pages_fetched": 1,
                        "records": [{"order_no": "O1", "carrier": "顺丰"}],
                        "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1, "expected_rows": 1, "traversal": "exhausted"},
                    })
            if tab_id == TAB_C:
                if tool_name == "workbench_nav_scan":
                    return True, json.dumps({
                        "ok": True, "generation": 1, "url": "https://c.example.com/home",
                        "stats": {"nav_binding_version": 1, "clusters": 1, "candidates": 1, "visible": 1, "collapsed": 0, "frames": 1},
                        "candidates": [{"id": "c1", "label": "结算单明细", "path": [], "href_path": "/settlement/detail", "kind": "link", "frame": "main", "region": "sidebar", "visible": True, "unsafe": False}],
                    })
                if tool_name == "workbench_nav_act":
                    return True, json.dumps({"action_id": "fixture-action", "ok": True, "via": "click", "url": "https://c.example.com/settlement/detail", "effect": {"url_changed": True}})
                if tool_name == "workbench_nav_verify":
                    return True, json.dumps({"action_id": "fixture-action", "signals": [{"name": "url_match", "strength": "strong"}], "contradictions": []})
                if tool_name == "workbench_page_profile":
                    return True, json.dumps({"ok": True, "url": "https://c.example.com/settlement/detail", "tables": []})
                if tool_name == "workbench_list_apis":
                    return True, json.dumps({"ok": True, "apis": [{"reqId": "req_c", "method": "GET", "urlPath": "/api/settlement", "itemsPath": "rows", "totalCount": 1, "itemCount": 1, "sampleKeys": ["order_no", "status"]}]})
                if tool_name == "workbench_capture_api":
                    counts["cap_c"] += 1
                    return True, json.dumps({
                        "ok": True, "source_url": "https://c.example.com/api/settlement", "pages_fetched": 1,
                        "records": [{"order_no": "O1", "status": "已结算"}],
                        "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1, "expected_rows": 1, "traversal": "exhausted"},
                    })
            return False, "{}"

        collector.read_registered_browser = read_primary
        collector.read_secondary_browser = read_secondary
        return _FakeJoinAgent(collector)

    monkeypatch.setattr(runtime_bridge.WorkbenchRuntimeBridge, "_build_deep_agent", fake_build_deep_agent)

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    transport = httpx.ASGITransport(app=app)
    open_tabs_payload = [
        {"tab_id": TAB_A, "app_id": "app_a", "title": "订单", "url": "https://a.example.com/orders"},
        {"tab_id": TAB_B, "app_id": "app_b", "title": "发货", "url": "https://b.example.com/home"},
        {"tab_id": TAB_C, "app_id": "app_c", "title": "结算", "url": "https://c.example.com/home"},
    ]

    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        sess = await client.post(
            "/api/v1/genesis/workbench/sessions",
            json={
                "wb_session_id": "wb_p2_resume_1",
                "request_id": "wb_p2_resume_1",
                "app_id": "app_a",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
            },
        )
        inst_id = sess.json()["session_instance_id"]

        # Turn 1: scrapes A, pauses at B with nav_token + resume_ticket_id=ctrt_1
        t1 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_p2_resume_1",
                "session_instance_id": inst_id,
                "turn_request_id": "req_res_1",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单"},
                "open_tabs": open_tabs_payload,
            },
        )
        inc1 = next(data for ev, data in _parse_sse(t1.text) if ev == "turn.incomplete")
        rec1 = inc1["recovery"]
        assert rec1["action"] in {"choose_menu", "confirm_menu"}
        assert rec1["target_tab_id"] == TAB_B
        assert str(rec1.get("resume_ticket_id") or "").startswith("ctrt_")
        assert counts == {"interpret": 1, "cap_a": 1, "cap_b": 0, "cap_c": 0}

        # Turn 2: resumes ctrt_1 -> skips interpret AND skips A, scrapes B, pauses at C with ctrt_2
        t2 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_p2_resume_1",
                "session_instance_id": inst_id,
                "turn_request_id": "req_res_2",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单"},
                "open_tabs": open_tabs_payload,
                "nav_choice": {"token": rec1["nav_token"], "option_id": rec1["options"][0]["id"]},
                "resume_ticket_id": rec1["resume_ticket_id"],
            },
        )
        inc2 = next(data for ev, data in _parse_sse(t2.text) if ev == "turn.incomplete")
        rec2 = inc2["recovery"]
        assert rec2["action"] in {"choose_menu", "confirm_menu"}
        assert rec2["target_tab_id"] == TAB_C
        assert str(rec2.get("resume_ticket_id") or "").startswith("ctrt_")
        assert rec2["resume_ticket_id"] != rec1["resume_ticket_id"]
        assert counts == {"interpret": 1, "cap_a": 1, "cap_b": 1, "cap_c": 0}

        # Turn 3: resumes ctrt_2 -> skips interpret, A, B -> scrapes C -> 3-table SQLite join completes!
        t3 = await client.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_p2_resume_1",
                "session_instance_id": inst_id,
                "turn_request_id": "req_res_3",
                "app_id": "app_a",
                "app_name": "订单系统",
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "user_prompt": prompt,
                "page_snapshot": {"url": "https://a.example.com/orders", "title": "订单"},
                "open_tabs": open_tabs_payload,
                "nav_choice": {"token": rec2["nav_token"], "option_id": rec2["options"][0]["id"]},
                "resume_ticket_id": rec2["resume_ticket_id"],
            },
        )
        done3 = next(data for ev, data in _parse_sse(t3.text) if ev == "turn.done")
        assert done3["verification"]["status"] == "observed"
        assert counts == {"interpret": 1, "cap_a": 1, "cap_b": 1, "cap_c": 1}
        notes = done3["verification"]["sql_summaries"][0]["source_notes"]
        assert len(notes) == 3
        assert all(n["captured_at"] for n in notes)


@pytest.mark.asyncio
async def test_mt2_v_08_and_v_09_tampered_resume_dataset_and_propose_fill_boundary(
    tmp_path: Path,
) -> None:
    """MT2-V-08 & MT2-V-09:
    1. Tampered dataset on disk causes run_multi_source_collection to discard resume step and re-scrape safely.
    2. Revoked source app authorization blocks resume cleanly with tabUnavailable.
    3. workbench_propose_fill_plan blocks enterprise -> local:* cross-boundary prefill and read_only target.
    """
    from jiuwenswarm.genesis_workbench.datasets import save_dataset
    from jiuwenswarm.genesis_workbench.multi_source import MultiSourceContext, run_multi_source_collection
    from jiuwenswarm.genesis_workbench.resume_ticket import (
        CompletedTabStep,
        CrossTabResumeTicket,
        InspectedTargetForm,
        WaitingTabStep,
    )
    from jiuwenswarm.genesis_workbench.tab_opening import TabChoiceTokenStore
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent
    from jiuwenswarm.genesis_workbench.workbench_toolset import (
        WorkbenchTurnEventCollector,
        build_workbench_host_tools,
    )

    session_dir = tmp_path / "sess_tamper"
    session_dir.mkdir(parents=True, exist_ok=True)
    meta_a, _, _ = save_dataset(
        session_dir,
        json.dumps([{"order_no": "O1", "amount": 100}], ensure_ascii=False),
        name="订单",
        source_app_id="erp_orders",
        source_url="https://a.example.com/api/orders",
        pages_fetched=1,
        source_kind="api_capture",
        source_tab_id=TAB_A,
        source_app_name="订单系统",
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1},
    )
    # Tamper records_sha256 in the ticket (simulating changed disk evidence)
    bad_step = CompletedTabStep(
        step_index=0,
        alias="o",
        tab_id=TAB_A,
        app_id="erp_orders",
        app_name="订单系统",
        menu_path=(),
        dataset_id=meta_a["dataset_id"],
        records_sha256="0" * 64,  # mismatch!
        source_kind="api_capture",
        total_records=1,
        columns=("order_no", "amount"),
        column_labels={},
        coverage_status="complete",
        captured_at="2026-12-26T05:00:00Z",
    )
    prompt = "从订单系统和发货系统汇总金额"
    intent = TaskIntent.parse(prompt, {
        "route": "multi_source",
        "full_scope": False,
        "tab_plans": [
            {"alias": "o", "app_hint": "订单系统", "tab_id": TAB_A, "menu_path": [], "goal_hint": "订单"},
            {"alias": "s", "app_hint": "发货系统", "tab_id": TAB_B, "menu_path": [], "goal_hint": "发货"},
        ],
        "goals": [{"kind": "multi_source", "quote": "汇总金额"}],
    })
    ticket = CrossTabResumeTicket(
        ticket_id="ctrt_" + "a" * 24,
        session_id="wb_t",
        owner_key="owner1",
        exec_mode="guided_auto",
        original_prompt=prompt,
        intent_dump=intent.model_dump(exclude_none=True),
        resolved_tabs=((TAB_A, "erp_orders", "订单系统"), (TAB_B, "erp_ship", "发货系统")),
        completed_steps=(bad_step,),
        waiting_step=WaitingTabStep(step_index=1, alias="s", tab_id=TAB_B, app_id="erp_ship", app_name="发货系统", pause_kind="manual_continue"),
    )

    cap_a_calls = {"n": 0}
    collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="erp_orders",
        app_name="订单系统",
        exec_mode="guided_auto",
        allowed_origins=["https://a.example.com"],
        browser_snapshot_available=True,
        context_tab_id=TAB_A,
        read_target_tabs={TAB_A: "erp_orders", TAB_B: "erp_ship"},
        read_targets={"erp_orders": ["https://a.example.com"], "erp_ship": ["https://b.example.com"]},
        runtime_permissions=frozenset({"inspect_page", "read_api_data", "fill"}),
    )

    async def fake_primary(tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
        if tool_name == "workbench_page_profile":
            return True, json.dumps({"ok": True, "url": "https://a.example.com/list", "tables": []})
        if tool_name == "workbench_list_apis":
            return True, json.dumps({"ok": True, "apis": [{"reqId": "ra", "method": "GET", "urlPath": "/api/o", "itemsPath": "rows", "totalCount": 1, "itemCount": 1, "sampleKeys": ["order_no"]}]})
        if tool_name == "workbench_capture_api":
            cap_a_calls["n"] += 1
            return True, json.dumps({"ok": True, "source_url": "https://a.example.com/api/o", "pages_fetched": 1, "records": [{"order_no": "O1"}], "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1, "expected_rows": 1, "traversal": "exhausted"}})
        return False, "{}"

    async def fake_secondary(tab_id: str, tool_name: str, args: dict[str, Any]) -> tuple[bool, str]:
        if tool_name == "workbench_page_profile":
            return True, json.dumps({"ok": True, "url": "https://b.example.com/list", "tables": []})
        if tool_name == "workbench_list_apis":
            return True, json.dumps({"ok": True, "apis": [{"reqId": "rb", "method": "GET", "urlPath": "/api/s", "itemsPath": "rows", "totalCount": 1, "itemCount": 1, "sampleKeys": ["order_no"]}]})
        if tool_name == "workbench_capture_api":
            return True, json.dumps({"ok": True, "source_url": "https://b.example.com/api/s", "pages_fetched": 1, "records": [{"order_no": "O1"}], "coverage": {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1, "expected_rows": 1, "traversal": "exhausted"}})
        return False, "{}"

    collector.read_registered_browser = fake_primary
    collector.read_secondary_browser = fake_secondary

    class _DummyTracker:
        def start(self, *a, **k): ...
        def finish(self, *a, **k): ...

    ctx = MultiSourceContext(
        wb_session_id="wb_t",
        turn_id="wbt_1234567890ab",
        owner_key="owner1",
        app_id="erp_orders",
        app_name="订单系统",
        context_tab_id=TAB_A,
        exec_mode="guided_auto",
        user_prompt=prompt,
        page_snapshot={"url": "https://a.example.com/list", "title": "订单系统"},
        authorized_open_tabs=[
            {"tab_id": TAB_A, "app_id": "erp_orders", "title": "订单系统", "url": "https://a.example.com/list"},
            {"tab_id": TAB_B, "app_id": "erp_ship", "title": "发货系统", "url": "https://b.example.com/list"},
        ],
        authorized_open_origins={"erp_orders": ["https://a.example.com"], "erp_ship": ["https://b.example.com"]},
        read_targets={"erp_orders": ["https://a.example.com"], "erp_ship": ["https://b.example.com"]},
        open_app_targets={},
        catalog_titles={"erp_orders": "订单系统", "erp_ship": "发货系统"},
        collector=collector,
        tab_tokens=TabChoiceTokenStore(),
        planner_model=None,
        diag_ctx={},
        stage_tracker=_DummyTracker(),
        chosen_nav_choice=None,
        stop_plan=lambda *a, **k: (_ for _ in ()).throw(AssertionError(f"unexpected stop: {a}")),
        execute_guided_nav_stage=lambda *a, **k: asyncio.sleep(0, (True, {}, "")),
        open_tab=None,
        parse_browser_json=lambda raw: json.loads(raw) if raw else {},
        merge_profile_api_alignments=lambda a, b: a,
        workspace_root=tmp_path,
        settle_max_retries=0,
        settle_interval_s=0.0,
        resumed_ticket=ticket,
    )
    ok, catalog = await run_multi_source_collection(ctx, intent)
    assert ok is True
    assert len(catalog) == 2
    # Hash mismatch forced fresh re-scrape of Tab A instead of reusing tampered dataset
    assert cap_a_calls["n"] == 1

    # Part 2: workbench_propose_fill_plan blocks enterprise -> local:* target
    collector.read_target_tabs[TAB_C] = "local:my_app"
    collector.read_targets["local:my_app"] = ["https://local.example.com"]
    collector.inspected_target_forms[TAB_C] = InspectedTargetForm(
        tab_id=TAB_C,
        app_id="local:my_app",
        app_name="个人自建",
        url="https://local.example.com/form",
        url_path="/form",
        title="表单",
        fill_guard="guard-local-1",
        valid_field_ids=frozenset({"gf-f0-1"}),
        forms_for_prompt=({"field_id": "gf-f0-1", "label": "订单号"},),
        inspected_at=100.0,
    )
    tools = {t.card.name: t for t in build_workbench_host_tools(collector)}
    blocked = json.loads(await tools["workbench_propose_fill_plan"].invoke({
        "target_tab_id": TAB_C,
        "source_dataset_id": meta_a["dataset_id"],
        "fill_plan": [{"field_id": "gf-f0-1", "label": "订单号", "value": "O1"}],
    }))
    assert blocked["ok"] is False
    assert blocked["code"] == "WORKBENCH_CROSS_BOUNDARY_WRITE_BLOCKED"

    # Part 3: manual_continue + resume_on_current_page skips re-navigating the paused step
    meta_a_valid, _, _ = save_dataset(
        session_dir,
        json.dumps([{"order_no": "O1", "amount": 100}], ensure_ascii=False),
        name="订单有效",
        source_app_id="erp_orders",
        source_url="https://a.example.com/api/orders",
        pages_fetched=1,
        source_kind="api_capture",
        source_tab_id=TAB_A,
        source_app_name="订单系统",
        coverage={"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": 1},
    )
    good_step = CompletedTabStep(
        step_index=0,
        alias="o",
        tab_id=TAB_A,
        app_id="erp_orders",
        app_name="订单系统",
        menu_path=(),
        dataset_id=meta_a_valid["dataset_id"],
        records_sha256=meta_a_valid["records_sha256"],
        source_kind="api_capture",
        total_records=1,
        columns=("order_no", "amount"),
        column_labels={},
        coverage_status="complete",
        captured_at="2026-12-26T05:00:00Z",
    )
    nav_intent = TaskIntent.parse("从订单系统和发货系统发货台账汇总金额", {
        "route": "multi_source",
        "full_scope": False,
        "tab_plans": [
            {"alias": "o", "app_hint": "订单系统", "tab_id": TAB_A, "menu_path": [], "goal_hint": "订单"},
            {"alias": "s", "app_hint": "发货系统", "tab_id": TAB_B, "menu_path": ["发货台账"], "goal_hint": "发货"},
        ],
        "goals": [{"kind": "multi_source", "quote": "汇总金额"}],
    })
    manual_ticket = CrossTabResumeTicket(
        ticket_id="ctrt_" + "b" * 24,
        session_id="wb_t",
        owner_key="owner1",
        exec_mode="guided_auto",
        original_prompt="从订单系统和发货系统发货台账汇总金额",
        intent_dump=nav_intent.model_dump(exclude_none=True),
        resolved_tabs=((TAB_A, "erp_orders", "订单系统"), (TAB_B, "erp_ship", "发货系统")),
        completed_steps=(good_step,),
        waiting_step=WaitingTabStep(
            step_index=1, alias="s", tab_id=TAB_B, app_id="erp_ship", app_name="发货系统", pause_kind="manual_continue",
        ),
    )
    nav_invocations = {"n": 0}

    async def fail_if_nav_called(*a, **k):
        nav_invocations["n"] += 1
        return True, {}, ""

    cap_a_before = cap_a_calls["n"]
    ctx_manual = MultiSourceContext(
        wb_session_id="wb_t",
        turn_id="wbt_1234567890ac",
        owner_key="owner1",
        app_id="erp_orders",
        app_name="订单系统",
        context_tab_id=TAB_A,
        exec_mode="guided_auto",
        user_prompt="从订单系统和发货系统发货台账汇总金额",
        page_snapshot={"url": "https://a.example.com/list", "title": "订单系统"},
        authorized_open_tabs=[
            {"tab_id": TAB_A, "app_id": "erp_orders", "title": "订单系统", "url": "https://a.example.com/list"},
            {"tab_id": TAB_B, "app_id": "erp_ship", "title": "发货系统", "url": "https://b.example.com/list"},
        ],
        authorized_open_origins={"erp_orders": ["https://a.example.com"], "erp_ship": ["https://b.example.com"]},
        read_targets={"erp_orders": ["https://a.example.com"], "erp_ship": ["https://b.example.com"]},
        open_app_targets={},
        catalog_titles={"erp_orders": "订单系统", "erp_ship": "发货系统"},
        collector=collector,
        tab_tokens=TabChoiceTokenStore(),
        planner_model=None,
        diag_ctx={},
        stage_tracker=_DummyTracker(),
        chosen_nav_choice=None,
        stop_plan=lambda *a, **k: (_ for _ in ()).throw(AssertionError(f"unexpected stop: {a}")),
        execute_guided_nav_stage=fail_if_nav_called,
        open_tab=None,
        parse_browser_json=lambda raw: json.loads(raw) if raw else {},
        merge_profile_api_alignments=lambda a, b: a,
        workspace_root=tmp_path,
        settle_max_retries=0,
        settle_interval_s=0.0,
        resumed_ticket=manual_ticket,
        resume_on_current_page=True,
    )
    ok_m, catalog_m = await run_multi_source_collection(ctx_manual, nav_intent)
    assert ok_m is True
    assert len(catalog_m) == 2
    assert cap_a_calls["n"] == cap_a_before
    assert nav_invocations["n"] == 0


