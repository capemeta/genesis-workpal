"""Unit and runtime route tests for staged planning, guided navigation, stage events, and blocked outcomes."""

from __future__ import annotations

import asyncio
from hashlib import sha256
import json
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_workbench import history_store, runtime_bridge
from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.task_planning import (
    PlanningFailure,
    RequirementConflict,
    TaskIntent,
    bind_data_intent,
    interpret,
)

APP = "cloudcertify"
TAB_A = "tab_" + "1" * 32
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


def _setup_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "operator-staged")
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


def test_staged_data_intent_parses_screenshot_prompt_with_filler_words():
    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    intent = TaskIntent.parse(
        prompt,
        {
            "route": "staged_data",
            "full_scope": True,
            "navigation": {
                "menu_path": ["云证明工作台", "证明申请"],
                "target_hint": "证明申请列表",
            },
            "deferred_goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
                {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
                {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
                {"quote": "包含统计图表", "kind": "chart"},
                {"quote": "生成一份包含统计图表的word文档报告", "kind": "docx"},
            ],
        },
    )
    assert intent.route == "staged_data"
    assert intent.navigation is not None
    assert intent.navigation.menu_path == ["云证明工作台", "证明申请"]
    assert len(intent.deferred_goals) == 5


def test_substantive_unaccounted_exclusion_still_rejected():
    prompt = "统计所有订单总数，不要导出 Excel"
    with pytest.raises(ValueError, match="Unaccounted text"):
        TaskIntent.parse(
            prompt,
            {
                "route": "data",
                "full_scope": True,
                "goals": [{"quote": "统计所有订单总数", "kind": "metric", "metric": {"metric": "count"}}],
                "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_1", "all_pages": True}],
            },
        )


async def test_data_audit_ignores_context_wording_drift_but_blocks_exclusion_conflict():
    prompt = "请帮我统计一下订单总数，然后导出 Excel，不要发送"
    first = {
        "route": "data",
        "context": ["请帮我"],
        "exclusions": ["不要发送"],
        "goals": [
            {"quote": "统计一下订单总数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "导出 Excel", "kind": "xlsx"},
        ],
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_1", "all_pages": False}],
    }
    second_same_semantics = {
        **first,
        "context": ["然后"],
    }
    plans = iter([first, second_same_semantics])

    async def invoke(messages, max_tokens, temperature):
        return SimpleNamespace(content=json.dumps(next(plans), ensure_ascii=False))

    result = await interpret(SimpleNamespace(invoke=invoke), prompt, {})
    assert result.route == "data"

    # Changing exclusions must still trigger RequirementConflict("conflictExclusions").
    second_conflict = {
        **first,
        "exclusions": [],
        "context": ["不要发送"],
    }
    conflict_plans = iter([first, second_conflict])

    async def invoke_conflict(messages, max_tokens, temperature):
        return SimpleNamespace(content=json.dumps(next(conflict_plans), ensure_ascii=False))

    with pytest.raises(RequirementConflict, match="conflictExclusions"):
        await interpret(SimpleNamespace(invoke=invoke_conflict), prompt, {})


async def test_interpret_auto_repairs_invalid_json_once_and_maps_timeout():
    prompt = "你好，帮我解释下这个界面"
    replies = iter([
        SimpleNamespace(content='{"route":"answer"}'),  # Missing answer & goals -> triggers 1 repair retry
        SimpleNamespace(content=json.dumps({
            "route": "answer",
            "answer": "这是政务数据协同平台概览页。",
            "goals": [{"quote": prompt, "kind": "answer"}],
        }, ensure_ascii=False)),
        SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True})),
    ])

    async def invoke(messages, max_tokens, temperature):
        return next(replies)

    intent = await interpret(SimpleNamespace(invoke=invoke), prompt, {})
    assert intent.route == "answer"

    async def invoke_timeout(messages, max_tokens, temperature):
        raise TimeoutError("slow model")

    with pytest.raises(PlanningFailure) as exc_info:
        await interpret(SimpleNamespace(invoke=invoke_timeout), prompt, {})
    assert exc_info.value.reason_code == "timeout"
    assert "extract" in exc_info.value.detail
    assert "60s" in exc_info.value.detail


async def test_planning_timeout_env_clamp_and_review_max_tokens(monkeypatch):
    from jiuwenswarm.genesis_workbench.task_planning import _resolve_plan_max_tokens, _resolve_plan_timeout

    monkeypatch.delenv("WORKBENCH_PLAN_TIMEOUT_S", raising=False)
    assert _resolve_plan_timeout() == 60.0
    monkeypatch.setenv("WORKBENCH_PLAN_TIMEOUT_S", "95")
    assert _resolve_plan_timeout() == 95.0
    monkeypatch.setenv("WORKBENCH_PLAN_TIMEOUT_S", "999")
    assert _resolve_plan_timeout() == 180.0
    monkeypatch.setenv("WORKBENCH_PLAN_TIMEOUT_S", "2")
    assert _resolve_plan_timeout() == 10.0
    monkeypatch.setenv("WORKBENCH_PLAN_TIMEOUT_S", "nan")
    assert _resolve_plan_timeout() == 60.0

    monkeypatch.delenv("WORKBENCH_PLAN_MAX_TOKENS", raising=False)
    assert _resolve_plan_max_tokens() == 8192
    monkeypatch.setenv("WORKBENCH_PLAN_MAX_TOKENS", "12000")
    assert _resolve_plan_max_tokens() == 12000
    monkeypatch.setenv("WORKBENCH_PLAN_MAX_TOKENS", "99999")
    assert _resolve_plan_max_tokens() == 16384
    monkeypatch.setenv("WORKBENCH_PLAN_MAX_TOKENS", "500")
    assert _resolve_plan_max_tokens() == 1024
    monkeypatch.delenv("WORKBENCH_PLAN_MAX_TOKENS", raising=False)

    seen_max_tokens: list[int] = []
    prompt = "你好"
    replies = iter([
        SimpleNamespace(content=json.dumps({
            "route": "answer",
            "answer": "你好！",
            "goals": [{"quote": prompt, "kind": "answer"}],
        }, ensure_ascii=False)),
        SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True})),
    ])

    async def invoke(messages, max_tokens, temperature):
        seen_max_tokens.append(max_tokens)
        return next(replies)

    intent = await interpret(SimpleNamespace(invoke=invoke), prompt, {})
    assert intent.route == "answer"
    assert seen_max_tokens == [8192, 2048]


async def test_ask_with_repair_recovers_from_length_truncation_and_staged_data_catches_hidden_chart():
    prompt = "打开证明申请菜单，统计记录数，生成一份包含统计图表的word文档报告"
    # Even if "包含统计图表的word文档报告" is fully covered under docx, omitting kind="chart" must fail.
    with pytest.raises(ValueError, match="chart"):
        TaskIntent.parse(
            prompt,
            {
                "route": "staged_data",
                "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请列表"},
                "deferred_goals": [
                    {"quote": "统计记录数", "kind": "metric", "metric_kind": "count"},
                    {"quote": "生成一份包含统计图表的word文档报告", "kind": "docx"},
                ],
            },
        )

    # First attempt truncated with finish_reason="length" -> auto-repair retries once and succeeds.
    replies = iter([
        SimpleNamespace(content='{"route":"answer"', finish_reason="length"),
        SimpleNamespace(
            content=json.dumps({"route": "answer", "answer": "你好！", "goals": [{"quote": "你好", "kind": "answer"}]}, ensure_ascii=False),
            finish_reason="stop",
        ),
        SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True}), finish_reason="stop"),
    ])

    async def invoke(messages, max_tokens, temperature):
        return next(replies)

    recovered = await interpret(SimpleNamespace(invoke=invoke), "你好", {})
    assert recovered.route == "answer"


async def test_staged_data_observe_only_returns_preflight_blocked_with_recovery(tmp_path, monkeypatch):
    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数"
    staged_plan = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请列表"},
        "deferred_goals": [{"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"}],
    }
    responses = iter([
        SimpleNamespace(content=json.dumps(staged_plan, ensure_ascii=False)),
    ])

    async def invoke(messages, max_tokens, temperature):
        return next(responses)

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        ctx = await _bind(client, "wb_staged_obs", mode="read_only")
        resp = await client.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_staged_obs_1",
                "user_prompt": prompt,
                "page_snapshot": {"url": ORIGIN + "/index?firstLogin=1", "textExcerpt": "政务数据协同平台概览"},
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        stage_events = [data for ev, data in frames if ev == "turn.stage"]
        assert any(item["stage_id"] == "planning" and item["status"] == "running" for item in stage_events)
        assert any(item["stage_id"] == "planning" and item["status"] == "done" for item in stage_events)
        assert any(item["stage_id"] == "navigating" and item["status"] == "blocked" for item in stage_events)
        inc_frames = [data for ev, data in frames if ev == "turn.incomplete"]
        assert len(inc_frames) == 1
        assert inc_frames[0]["phase"] == "preflight"
        assert inc_frames[0]["detail_key"] == "workbenchPlan.navigationRequired"
        assert inc_frames[0]["recovery"]["action"] == "continue_on_current_page"
        assert inc_frames[0]["recovery"]["target_menu"] == ["云证明工作台", "证明申请"]

        # Verify journal records turn.blocked and history replay keeps turnOutcome == "blocked".
        turn_id = next(data["turn_id"] for ev, data in frames if ev == "turn.started")
        session_dir = bridge._sessions["wb_staged_obs"].session_dir
        msgs = [{"id": "a1", "role": "assistant", "runtimeTurnId": turn_id, "content": "blocked"}]
        history_store._annotate_history_evidence(msgs, session_dir)
        assert msgs[0]["historyExecution"] == "blocked"
        assert msgs[0]["turnOutcome"] == "blocked"


async def test_staged_data_guided_navigation_to_data_execution_and_stage_events(tmp_path, monkeypatch):
    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    staged_plan = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请列表"},
        "deferred_goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
            {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "生成一份包含统计图表的word文档报告", "kind": "docx"},
        ],
    }
    bound_plan = {
        "route": "data",
        "full_scope": True,
        "context": ["打开云证明工作台下的证明申请菜单"],
        "goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "issuingDept"}},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "生成一份包含统计图表的word文档报告", "kind": "docx"},
        ],
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True}],
    }
    llm_replies = iter([
        SimpleNamespace(content=json.dumps(staged_plan, ensure_ascii=False)),
        SimpleNamespace(content=json.dumps(bound_plan, ensure_ascii=False)),
        SimpleNamespace(content=json.dumps(bound_plan, ensure_ascii=False)),
    ])
    browser_calls: list[tuple[str, dict]] = []

    async def invoke(messages, max_tokens, temperature):
        return next(llm_replies)

    def _canonical_bytes(value) -> bytes:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()

    async def fake_read_primary(tool_name: str, args: dict):
        browser_calls.append((tool_name, args))
        if tool_name == "workbench_list_apis":
            if args.get("since_seq"):
                return True, json.dumps({
                    "seq": 12,
                    "apis": [{
                        "reqId": "req_cert_list",
                        "method": "GET",
                        "urlPath": "/api/cert/apply/list?pageNum=1&pageSize=10",
                        "itemsPath": "rows",
                        "totalCount": 3,
                        "itemCount": 3,
                        "sampleKeys": ["id", "issuingDept", "status"],
                    }],
                })
            return True, json.dumps({"seq": 5, "apis": []})
        if tool_name == "workbench_list_visible_links":
            return True, json.dumps({"links": []})
        if tool_name == "workbench_navigate_menu":
            return True, json.dumps({"ok": True, "navigated": True, "url": ORIGIN + "/cert/apply", "nav_start_seq": 6})
        if tool_name == "workbench_page_profile":
            return True, json.dumps({
                "url": ORIGIN + "/cert/apply",
                "title": "证明申请",
                "textExcerpt": "证明申请列表 颁证部门 状态",
                "tables": [{"headers": ["编号", "颁证部门", "状态"], "row_count": 3}],
            })
        if tool_name == "workbench_capture_api":
            path = "/api/cert/apply/list"
            proof = {
                "protocol": "snapshot_v1",
                "snapshot_digest": "a" * 64,
                "key_path": "id",
                "grain": "record",
                "scope_fields": [],
                "scope_values": {},
                "items_path": "rows",
                "scope_digest": sha256(_canonical_bytes([ORIGIN, path, "rows", []])).hexdigest(),
                "key_digest": sha256(_canonical_bytes(["1", "2", "3"])).hexdigest(),
                "page_rows": [3],
                "received_rows": 3,
                "terminated": True,
            }
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + path,
                "pages_fetched": 1,
                "records": [
                    {"id": "1", "issuingDept": "市场服务审批股", "status": "已颁证"},
                    {"id": "2", "issuingDept": "市场服务审批股", "status": "审批中"},
                    {"id": "3", "issuingDept": "行政审批局", "status": "已颁证"},
                ],
                "collection": proof,
                "coverage": {"status": "complete", "captured_pages": 1, "captured_rows": 3},
            })
        return False, json.dumps({"error": "UNEXPECTED_TOOL"})

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read_primary
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        ctx = await _bind(client, "wb_staged_guided", mode="guided_auto")
        resp = await client.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_staged_guided_1",
                "user_prompt": prompt,
                "page_snapshot": {"url": ORIGIN + "/index?firstLogin=1", "textExcerpt": "政务数据协同平台概览"},
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        events = [ev for ev, _ in frames]
        assert "turn.done" in events, resp.text

        # Verify stage progression (including immediate cold-start preparing + live micro-stage updates).
        stage_events = [data for ev, data in frames if ev == "turn.stage"]
        running_stage_ids = []
        for item in stage_events:
            if item["status"] == "running" and (not running_stage_ids or running_stage_ids[-1] != item["stage_id"]):
                running_stage_ids.append(item["stage_id"])
        assert running_stage_ids[:5] == ["preparing", "planning", "navigating", "discovering", "binding"]
        assert "collecting" in running_stage_ids
        assert "analyzing" in running_stage_ids
        assert "delivering" in running_stage_ids
        # Planning must stream a live recognized-plan summary before finishing.
        assert any(
            item["stage_id"] == "planning"
            and "云证明工作台 → 证明申请" in str(item.get("detail") or "")
            and "3 项统计" in str(item.get("detail") or "")
            for item in stage_events
        )

        tool_starts = [data["span_id"] for ev, data in frames if ev == "tool.start"]
        tool_ends = [data["span_id"] for ev, data in frames if ev == "tool.end"]
        assert len(tool_starts) == len(tool_ends) and set(tool_starts) == set(tool_ends)

        done_data = next(data for ev, data in frames if ev == "turn.done")
        assert done_data["can_compile_skill"] is False
        assert done_data["verification"]["status"] == "observed"
        assert done_data["verification"]["navigation_via_spa_click"] is True
        assert len(done_data["verification"]["facts"]) == 3
        assert any(d["format"] == "docx" for d in done_data["verification"]["deliveries"])
        assert any(name == "workbench_navigate_menu" and args.get("label") == "证明申请" for name, args in browser_calls)


async def test_staged_data_unsafe_menu_write_effect_blocks_data_stage(tmp_path, monkeypatch):
    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数"
    staged_plan = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请列表"},
        "deferred_goals": [{"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"}],
    }
    replies = iter([
        SimpleNamespace(content=json.dumps(staged_plan, ensure_ascii=False)),
    ])

    async def invoke(messages, max_tokens, temperature):
        return next(replies)

    async def fake_read_primary(tool_name: str, args: dict):
        if tool_name == "workbench_list_apis":
            return True, json.dumps({"seq": 3, "apis": []})
        if tool_name == "workbench_list_visible_links":
            return True, json.dumps({"links": []})
        if tool_name == "workbench_navigate_menu":
            return False, json.dumps({
                "ok": False,
                "error": "UNSAFE_WRITE_REQUEST_DETECTED",
                "unsafe_effect": True,
                "methods": ["DELETE"],
            })
        pytest.fail(f"Unexpected tool after unsafe effect: {tool_name}")

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read_primary
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        ctx = await _bind(client, "wb_staged_unsafe", mode="guided_auto")
        resp = await client.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_staged_unsafe_1",
                "user_prompt": prompt,
                "page_snapshot": {"url": ORIGIN + "/index?firstLogin=1", "textExcerpt": "首页"},
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        assert not any(ev == "turn.done" for ev, _ in frames)
        inc = next(data for ev, data in frames if ev == "turn.incomplete")
        assert inc["code"] == "WORKBENCH_PAGE_READ_UNVERIFIED"
        assert inc.get("phase") != "preflight"
        assert len(inc["pending_operations"]) == 1


async def test_bind_data_intent_rejects_prompt_injection_dropping_exclusions():
    prompt = "打开证明申请菜单，统计所有记录数，不要导出 Excel"
    staged = TaskIntent.parse(
        prompt,
        {
            "route": "staged_data",
            "full_scope": True,
            "exclusions": ["不要导出 Excel"],
            "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请列表"},
            "deferred_goals": [{"quote": "统计所有记录数", "kind": "metric", "metric_kind": "count"}],
        },
    )
    # Malicious model output drops the exclusion and tries to weaken scope.
    malicious = {
        "route": "data",
        "full_scope": False,
        "context": ["打开证明申请菜单", "不要导出 Excel"],
        "goals": [{"quote": "统计所有记录数", "kind": "metric", "metric": {"metric": "count"}}],
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_1", "all_pages": False}],
    }

    async def invoke(messages, max_tokens, temperature):
        return SimpleNamespace(content=json.dumps(malicious, ensure_ascii=False))

    with pytest.raises(PlanningFailure):
        await bind_data_intent(SimpleNamespace(invoke=invoke), prompt, staged, {"apis": []})

    # Prompt injection adding an unrequested xlsx deliverable in Stage 3 must also be blocked.
    prompt_no_excl = "打开证明申请菜单，统计所有记录数，不要导出 Excel，生成 word 文档"
    staged_docx = TaskIntent.parse(
        prompt_no_excl,
        {
            "route": "staged_data",
            "full_scope": True,
            "exclusions": ["不要导出 Excel"],
            "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请列表"},
            "deferred_goals": [
                {"quote": "统计所有记录数", "kind": "metric", "metric_kind": "count"},
                {"quote": "word 文档", "kind": "docx"},
            ],
        },
    )
    injected_extra = {
        "route": "data",
        "full_scope": True,
        "exclusions": ["不要导出 Excel"],
        "goals": [
            {"quote": "统计所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "word 文档", "kind": "docx"},
            {"quote": "生成", "kind": "xlsx"},
        ],
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_1", "all_pages": True}],
    }

    async def invoke_extra(messages, max_tokens, temperature):
        return SimpleNamespace(content=json.dumps(injected_extra, ensure_ascii=False))

    with pytest.raises(PlanningFailure, match="unrequested deliverables"):
        await bind_data_intent(SimpleNamespace(invoke=invoke_extra), prompt_no_excl, staged_docx, {"apis": []})


def test_direct_and_stage3_data_routes_accept_natural_chinese_short_quotes_without_filler_trap():
    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    # Stage 3 binding using concise quotes (even without duplicating navigation phrasing in context)
    # must succeed cleanly instead of tripping on leftover glue like "这两个维度统计".
    bound = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "颁证部门", "kind": "metric", "metric": {"metric": "count", "group_column": "issuingDept"}},
                {"quote": "状态", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
                {"quote": "统计图表", "kind": "chart"},
                {"quote": "word文档报告", "kind": "docx"},
            ],
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True}],
        },
    )
    assert bound.route == "data"
    assert len(bound.metrics) == 3
    assert {"chart", "docx"}.issubset(bound.kinds)


def test_deferred_goal_normalizes_non_metric_hints_empty_strings_and_missing_metric_kind():
    from pydantic import ValidationError

    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    intent = TaskIntent.parse(
        prompt,
        {
            "route": "staged_data",
            "full_scope": True,
            "answer": "",
            "question": "   ",
            "navigation": {
                "menu_path": [" 云证明工作台 ", "证明申请"],
                "target_hint": "   ",
                "filter_hints": ["", "  "],
            },
            "deferred_goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": " COUNT ", "group_hint": ""},
                {"quote": "颁证部门", "kind": "metric", "group_hint": " 颁证部门 "},
                {"quote": "状态", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
                # Real-world LLM often attaches group_hint/metric_kind to chart or docx deferred goals.
                {"quote": "包含统计图表", "kind": "chart", "group_hint": "颁证部门、状态", "metric_kind": "count"},
                {"quote": "word文档报告", "kind": "docx", "value_hint": "   "},
            ],
        },
    )
    assert intent.route == "staged_data"
    assert intent.answer is None and intent.question is None
    assert intent.navigation.menu_path == ["云证明工作台", "证明申请"]
    assert intent.navigation.target_hint == "证明申请"
    assert intent.navigation.filter_hints == []
    assert intent.deferred_goals[0].metric_kind == "count"
    assert intent.deferred_goals[1].metric_kind is None
    assert intent.deferred_goals[1].group_hint == "颁证部门"
    assert intent.deferred_goals[3].group_hint is None
    assert intent.deferred_goals[3].metric_kind is None
    assert intent.deferred_goals[4].value_hint is None

    # Unknown keys must still be rejected by StrictModel(extra="forbid").
    with pytest.raises(ValidationError):
        TaskIntent.parse(
            prompt,
            {
                "route": "staged_data",
                "full_scope": True,
                "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请"},
                "deferred_goals": [
                    {"quote": "统计下证明申请的所有记录数", "kind": "metric", "unknown_extra": "bad"},
                ],
            },
        )


def test_staged_data_still_blocks_omitted_exclusion_write_action_scope_metric_or_deliverable():
    prompt = "打开证明申请菜单，统计所有记录数，不要导出 Excel，生成 word 文档"
    # Omitting exclusion must fail.
    with pytest.raises(ValueError, match="Unaccounted text"):
        TaskIntent.parse(
            prompt,
            {
                "route": "staged_data",
                "full_scope": True,
                "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请列表"},
                "deferred_goals": [
                    {"quote": "统计所有记录数", "kind": "metric", "metric_kind": "count"},
                    {"quote": "word 文档", "kind": "docx"},
                ],
            },
        )
    # Omitting docx deliverable must fail.
    with pytest.raises(ValueError, match="Unaccounted text"):
        TaskIntent.parse(
            prompt,
            {
                "route": "staged_data",
                "full_scope": True,
                "exclusions": ["不要导出 Excel"],
                "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请列表"},
                "deferred_goals": [
                    {"quote": "统计所有记录数", "kind": "metric", "metric_kind": "count"},
                ],
            },
        )
    # Silently dropping a write action must fail.
    with pytest.raises(ValueError, match="Unaccounted text"):
        TaskIntent.parse(
            "打开证明申请菜单，统计记录数，并且全部提交审批",
            {
                "route": "staged_data",
                "full_scope": True,
                "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请列表"},
                "deferred_goals": [{"quote": "统计记录数", "kind": "metric", "metric_kind": "count"}],
            },
        )
    # Silently dropping a scope exclusion ("排除已作废") must fail.
    with pytest.raises(ValueError, match="Unaccounted text"):
        TaskIntent.parse(
            "打开证明申请菜单，统计记录数，排除已作废记录",
            {
                "route": "staged_data",
                "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请列表"},
                "deferred_goals": [{"quote": "统计记录数", "kind": "metric", "metric_kind": "count"}],
            },
        )
    # Silently dropping full_scope signal must fail.
    with pytest.raises(ValueError, match="Unaccounted text"):
        TaskIntent.parse(
            "打开证明申请菜单，统计所有记录数",
            {
                "route": "staged_data",
                "full_scope": False,
                "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请列表"},
                "deferred_goals": [{"quote": "统计", "kind": "metric", "metric_kind": "count"}],
            },
        )
    # When dimensions ARE quoted, connective glue like "按  和  统计" must not false-reject.
    ok_intent = TaskIntent.parse(
        "打开证明申请菜单，按颁证部门和状态统计",
        {
            "route": "staged_data",
            "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请列表"},
            "deferred_goals": [
                {"quote": "颁证部门", "kind": "metric", "group_hint": "颁证部门"},
                {"quote": "状态", "kind": "metric", "group_hint": "状态"},
            ],
        },
    )
    assert len(ok_intent.deferred_goals) == 2


async def test_ask_strips_think_block_and_crlf_fence_and_validation_summary_includes_safe_msg():
    from pydantic import ValidationError
    from jiuwenswarm.genesis_workbench.task_planning import _summarize_validation_error
    from jiuwenswarm.genesis_workbench.verification import Metric

    prompt = "你好"
    fenced = (
        "<THINK>analyze request</THINK>\r\n"
        '```JSON {"route":"answer","answer":"你好！","goals":[{"quote":"你好","kind":"answer"}]}```'
    )
    replies = iter([
        SimpleNamespace(content=fenced),
        SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True})),
    ])

    async def invoke(messages, max_tokens, temperature):
        return next(replies)

    intent = await interpret(SimpleNamespace(invoke=invoke), prompt, {})
    assert intent.route == "answer"

    try:
        TaskIntent.model_validate({"route": "data", "extra_secret_field": "SECRET_CUSTOMER_VALUE_999"})
    except ValidationError as exc:
        summary = _summarize_validation_error(exc)
        assert "extra_secret_field" in summary
        assert "Extra inputs are not permitted" in summary
        assert "SECRET_CUSTOMER_VALUE_999" not in summary

    # Date parser ValueError must not echo raw user string into diagnostic summaries.
    try:
        Metric.model_validate({
            "metric": "count",
            "date_column": "created_at",
            "time_bucket": "day",
            "from_date": "SECRET_DATE_TOKEN_888",
        })
    except ValidationError as exc:
        summary = _summarize_validation_error(exc)
        assert "Invalid isoformat string" in summary
        assert "SECRET_DATE_TOKEN_888" not in summary

    # Repair failure with a different second error must keep both summaries for diagnostics.
    retry_replies = iter([
        SimpleNamespace(content='{"route":"answer"}'),
        SimpleNamespace(content="not-json-at-all"),
    ])

    async def invoke_both_fail(messages, max_tokens, temperature):
        return next(retry_replies)

    with pytest.raises(PlanningFailure) as exc_info:
        await interpret(SimpleNamespace(invoke=invoke_both_fail), prompt, {})
    assert "retry:" in exc_info.value.detail
    assert "Invalid JSON" in exc_info.value.detail


async def test_staged_navigation_blocked_logs_sanitized_subreason_without_leaking_keys_over_sse(
    tmp_path,
    monkeypatch,
    caplog,
):
    import logging

    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数"
    staged_plan = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请列表"},
        "deferred_goals": [{"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"}],
    }
    replies = iter([
        SimpleNamespace(content=json.dumps(staged_plan, ensure_ascii=False)),
    ])

    async def invoke(messages, max_tokens, temperature):
        return next(replies)

    async def fake_read_primary(tool_name: str, args: dict):
        if tool_name == "workbench_list_apis":
            return True, json.dumps({"seq": 4, "apis": []})
        if tool_name == "workbench_list_visible_links":
            return True, json.dumps({"links": []})
        if tool_name == "workbench_navigate_menu":
            if args.get("label") == "云证明工作台":
                return True, json.dumps({"ok": True, "navigated": True, "nav_start_seq": 5})
            return False, json.dumps({
                "error": "WORKBENCH_IDENTITY_CHANGED",
                "reason": "localStorage_changed",
                "changed_keys": ["vuex_state"],
            })
        return False, json.dumps({"error": "UNEXPECTED"})

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read_primary
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    with caplog.at_level(logging.INFO, logger=runtime_bridge.logger.name):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            ctx = await _bind(client, "wb_nav_ident_diag", mode="guided_auto")
            resp = await client.post(
                API + "/turn",
                json={
                    **ctx,
                    "turn_request_id": "req_nav_ident_1",
                    "user_prompt": prompt,
                    "page_snapshot": {"url": ORIGIN + "/index?firstLogin=1", "textExcerpt": "首页"},
                },
            )
            assert resp.status_code == 200
            frames = _parse_sse_frames(resp.text)
            inc = next(data for ev, data in frames if ev == "turn.incomplete")
            assert inc["detail_key"] == "workbenchPlan.navigationBlocked"
            # Raw key names must stay in server logs only, never leak over SSE.
            assert "vuex_state" not in resp.text

    diag_lines = [r.getMessage() for r in caplog.records if "[workbench.diag]" in r.getMessage()]
    assert any(
        "stage=navigating" in line
        and "reason=workbenchPlan.navigationBlocked" in line
        and "nav_failed=WORKBENCH_IDENTITY_CHANGED(localStorage_changed:vuex_state)" in line
        for line in diag_lines
    )


def test_summarize_intent_for_progress_formats_staged_data_and_direct_routes():
    from jiuwenswarm.genesis_workbench.task_planning import summarize_intent_for_progress

    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    staged = TaskIntent.parse(
        prompt,
        {
            "route": "staged_data",
            "full_scope": True,
            "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请列表"},
            "deferred_goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
                {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
                {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
                {"quote": "包含统计图表", "kind": "chart"},
                {"quote": "word文档报告", "kind": "docx"},
            ],
        },
    )
    summary = summarize_intent_for_progress(staged)
    assert "打开「云证明工作台 → 证明申请」" in summary
    assert "3 项统计" in summary
    assert "图表" in summary
    assert "Word 报告" in summary

    answer_intent = TaskIntent.parse(
        "你好",
        {"route": "answer", "answer": "你好！", "goals": [{"quote": "你好", "kind": "answer"}]},
    )
    assert summarize_intent_for_progress(answer_intent) == "已识别：直接回答"


def test_platform_client_unreachable_backoff_prevents_repeated_timeout_cascade(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import platform_client

    monkeypatch.setattr(platform_client, "get_genesis_auth_dir", lambda: tmp_path)
    platform_client.clear_workbench_org_cache()

    calls = {"count": 0}

    class _FakeAuth:
        def get_status(self):
            return {
                "authenticated": True,
                "session": {"org_id": "org-1", "org_name": "测试组织", "sub": "user-1"},
            }

        def request_with_auth_retry(self, *args, **kwargs):
            calls["count"] += 1
            raise TimeoutError("timed out")

    monkeypatch.setattr(
        platform_client,
        "load_genesis_auth_config",
        lambda: SimpleNamespace(
            platform_base_url="http://127.0.0.1:9999",
            assistant_web_url="",
            studio_web_url="",
        ),
    )

    client = platform_client.WorkbenchPlatformClient(auth_service=_FakeAuth())
    first = client.get_org_apps(force_refresh=True)
    second = client.get_org_apps(force_refresh=True)
    third = client.get_org_apps(force_refresh=False)

    assert calls["count"] == 1
    assert first["error"]["code"] == "PLATFORM_UNREACHABLE"
    assert second["error"]["code"] == "PLATFORM_UNREACHABLE"
    assert third["error"]["code"] == "PLATFORM_UNREACHABLE"

    platform_client.clear_workbench_org_cache()
    client.get_org_apps(force_refresh=True)
    assert calls["count"] == 2
    platform_client.clear_workbench_org_cache()


async def test_staged_navigation_reports_browser_unavailable_distinctly(tmp_path, monkeypatch):
    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数"
    staged_plan = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请列表"},
        "deferred_goals": [{"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"}],
    }
    replies = iter([
        SimpleNamespace(content=json.dumps(staged_plan, ensure_ascii=False)),
    ])

    async def invoke(messages, max_tokens, temperature):
        return next(replies)

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        # Simulate browser MCP unavailable: read_registered_browser remains None.
        collector.read_registered_browser = None
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)
    monkeypatch.setattr(bridge, "_build_browser_mcp_config", lambda **_kwargs: None)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        ctx = await _bind(client, "wb_nav_no_browser", mode="guided_auto")
        resp = await client.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_nav_no_browser_1",
                "user_prompt": prompt,
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        stage_events = [data for ev, data in frames if ev == "turn.stage"]
        assert any(item["stage_id"] == "preparing" and item["status"] == "blocked" for item in stage_events)
        inc = next(data for ev, data in frames if ev == "turn.incomplete")
        assert inc["detail_key"] == "workbenchPlan.browserUnavailable"


async def test_bind_schema_strips_staged_fields_and_browser_read_normalizes_blank_strings():
    from pydantic import ValidationError
    from jiuwenswarm.genesis_workbench.task_planning import (
        BrowserRead,
        _build_bind_schema,
        _compare_requirements,
        _summarize_validation_error,
    )

    schema = _build_bind_schema()
    assert schema["properties"]["route"]["enum"] == ["data", "clarify"]
    for forbidden in ("navigation", "deferred_goals", "answer"):
        assert forbidden not in schema["properties"]
    for forbidden_def in ("NavigationTarget", "DeferredGoal"):
        assert forbidden_def not in schema.get("$defs", {})
    assert "navigation" not in schema["$defs"]["Goal"]["properties"]["kind"]["enum"]

    # Blank optional strings like items_path="" from api_catalog must normalize cleanly
    # so dual-pass binding never raises false conflictScope or Ambiguous API.
    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数"
    first = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "goals": [{"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}}],
            "sources": [{
                "kind": "api",
                "tab_id": TAB_A,
                "req_id": "req_1",
                "items_path": "",
                "frame_id": "   ",
                "all_pages": True,
            }],
        },
    )
    second = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "goals": [{"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}}],
            "sources": [{
                "kind": "api",
                "tab_id": TAB_A,
                "req_id": "req_1",
                "all_pages": True,
            }],
        },
    )
    _compare_requirements(first, second)
    assert first.sources[0].items_path is None
    assert first.sources[0].frame_id is None

    # scope_filters=None vs scope_filters={} distinction must remain preserved.
    src_none = BrowserRead.model_validate({"kind": "api", "tab_id": TAB_A, "req_id": "req_1", "all_pages": True})
    src_empty = BrowserRead.model_validate({
        "kind": "api", "tab_id": TAB_A, "req_id": "req_1", "all_pages": True, "scope_filters": {},
    })
    assert src_none.scope_filters is None
    assert src_empty.scope_filters == {}

    # Discriminated union + compact summary must omit function-after[...] and McpRead noise.
    try:
        TaskIntent.model_validate({
            "route": "data",
            "full_scope": True,
            "goals": [{"quote": "统计", "kind": "metric", "metric": {"metric": "count"}}],
            "sources": [{
                "kind": "api",
                "tab_id": TAB_A,
                "req_id": "req_1",
                "table_index": 1,
                "all_pages": True,
            }],
        })
        pytest.fail("Expected ValidationError for mixed API+DOM fields")
    except ValidationError as exc:
        summary = _summarize_validation_error(exc)
        assert "function-after" not in summary
        assert "McpRead" not in summary
        assert "sources.0" in summary
        assert "DOM-only fields" in summary

    # bind_data_intent payload must omit navigation/route from staged_plan.
    staged = TaskIntent.parse(
        prompt,
        {
            "route": "staged_data",
            "full_scope": True,
            "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请列表"},
            "deferred_goals": [{"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"}],
        },
    )
    seen_payloads: list[dict] = []
    valid_bound = {
        "route": "data",
        "full_scope": True,
        "goals": [{"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}}],
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_1", "all_pages": True}],
    }

    async def invoke(messages, max_tokens, temperature):
        seen_payloads.append(json.loads(messages[1]["content"]))
        return SimpleNamespace(content=json.dumps(valid_bound, ensure_ascii=False))

    bound = await bind_data_intent(SimpleNamespace(invoke=invoke), prompt, staged, {"apis": []})
    assert bound.route == "data"
    assert len(seen_payloads) == 2
    for sent in seen_payloads:
        assert "navigation" not in sent["staged_plan"]
        assert "route" not in sent["staged_plan"]
        assert sent["staged_plan"]["full_scope"] is True
        assert len(sent["staged_plan"]["deferred_goals"]) == 1

    # Stage 3 empty sources[] must trigger repair rather than leaking to downstream validate_sources.
    empty_sources_reply = {
        "route": "data",
        "full_scope": True,
        "goals": [{"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}}],
        "sources": [],
    }
    repair_seq = iter([
        SimpleNamespace(content=json.dumps(empty_sources_reply, ensure_ascii=False)),
        SimpleNamespace(content=json.dumps(valid_bound, ensure_ascii=False)),
        SimpleNamespace(content=json.dumps(valid_bound, ensure_ascii=False)),
    ])

    async def invoke_repair_sources(messages, max_tokens, temperature):
        return next(repair_seq)

    repaired = await bind_data_intent(
        SimpleNamespace(invoke=invoke_repair_sources), prompt, staged, {"apis": []},
    )
    assert repaired.route == "data"
    assert len(repaired.sources) == 1


async def test_nested_dot_path_group_column_succeeds_and_invalid_group_logs_diagnostics(tmp_path, caplog):
    import logging
    from jiuwenswarm.genesis_workbench.errors import WorkbenchError
    from jiuwenswarm.genesis_workbench.task_execution import execute_data
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    records = [
        {"id": 1, "issuingDept": {"id": 10, "name": "市场服务审批股"}, "status": {"code": 1, "label": "已通过"}},
        {"id": 2, "issuingDept": {"id": 10, "name": "市场服务审批股"}, "status": {"code": 2, "label": "待审核"}},
        {"id": 3, "issuingDept": {"id": 11, "name": "行政审批局"}, "status": {"code": 1, "label": "已通过"}},
    ]

    async def fake_read_browser(tool_name: str, args: dict):
        if tool_name == "workbench_capture_api":
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + "/api/cert/list",
                "records": records,
                "pages_fetched": 1,
                "total_count": 3,
                "coverage": {"status": "complete", "captured_rows": 3, "expected_rows": 3, "captured_pages": 1},
                "collection": {"items_path": "data.rows", "scope_values": None},
            }, ensure_ascii=False)
        raise AssertionError(f"Unexpected browser tool: {tool_name}")

    catalog = [{
        "tab_id": TAB_A,
        "reqId": "req_cert_1",
        "method": "GET",
        "urlPath": "/api/cert/list",
        "itemsPath": "data.rows",
        "totalCount": 3,
        "itemCount": 3,
        "sampleKeys": ["id", "issuingDept.id", "issuingDept.name", "status.code", "status.label"],
    }]

    # 1. Dotted scalar group_column ("issuingDept.name", "status.label") executes cleanly end-to-end.
    prompt = "统计所有记录数，按颁证部门和状态统计"
    good_intent = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "goals": [
                {"quote": "统计所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "颁证部门", "kind": "metric", "metric": {"metric": "count", "group_column": "issuingDept.name"}},
                {"quote": "状态", "kind": "metric", "metric": {"metric": "count", "group_column": "status.label"}},
            ],
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_1", "items_path": "data.rows", "all_pages": True}],
        },
    )
    session_dir = tmp_path / "wb_nested_ok"
    session_dir.mkdir(parents=True, exist_ok=True)
    async def noop_access():
        return None

    async def noop_auth(_sources):
        return None

    collector_ok = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="cloudcertify",
        app_name="政务数据协同平台",
        exec_mode="guided_auto",
        allowed_origins=[ORIGIN],
        context_tab_id=TAB_A,
        turn_id="wbt_nested_ok",
        read_targets={"cloudcertify": [ORIGIN]},
        read_target_tabs={TAB_A: "cloudcertify"},
        runtime_permissions={"read_api_data", "fetch_paginated", "inspect_page"},
        read_registered_browser=fake_read_browser,
        browser_snapshot_available=True,
        check_runtime_access=noop_access,
        authorize_dataset_sources=noop_auth,
    )
    await execute_data(good_intent, collector_ok, catalog)
    assert len(collector_ok.evidence.results) == 3

    # 2. Non-scalar bare object group_column ("issuingDept") fails with actionable diagnostic code in exc & logs.
    bad_intent = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "goals": [
                {"quote": "颁证部门", "kind": "metric", "metric": {"metric": "count", "group_column": "issuingDept"}},
            ],
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_1", "items_path": "data.rows", "all_pages": True}],
        },
    )
    session_dir_bad = tmp_path / "wb_nested_bad"
    session_dir_bad.mkdir(parents=True, exist_ok=True)
    collector_bad = WorkbenchTurnEventCollector(
        session_dir=session_dir_bad,
        app_id="cloudcertify",
        app_name="政务数据协同平台",
        exec_mode="guided_auto",
        allowed_origins=[ORIGIN],
        context_tab_id=TAB_A,
        turn_id="wbt_nested_bad",
        read_targets={"cloudcertify": [ORIGIN]},
        read_target_tabs={TAB_A: "cloudcertify"},
        runtime_permissions={"read_api_data", "fetch_paginated", "inspect_page"},
        read_registered_browser=fake_read_browser,
        browser_snapshot_available=True,
        check_runtime_access=noop_access,
        authorize_dataset_sources=noop_auth,
    )
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.genesis_workbench.task_execution"):
        with pytest.raises(WorkbenchError) as exc_info:
            await execute_data(bad_intent, collector_bad, catalog)
    assert exc_info.value.code == "PLAN_STEP_FAILED"
    assert "workbench_analyze_dataset: INVALID_GROUP_VALUE" in str(exc_info.value)
    assert any(
        "tool=workbench_analyze_dataset" in rec.message
        and "code=INVALID_GROUP_VALUE" in rec.message
        and "group_col=issuingDept" in rec.message
        for rec in caplog.records
    )


async def test_catalog_unavailable_fails_fast_before_planning_but_allows_pure_advice(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import platform_client

    # 1. Verify backoff timestamps the completion of a slow timeout (not pre-timeout start).
    monkeypatch.setattr(platform_client, "get_genesis_auth_dir", lambda: tmp_path)
    platform_client.clear_workbench_org_cache()
    fake_now = {"t": 1000.0}
    monkeypatch.setattr(platform_client.time, "time", lambda: fake_now["t"])
    monkeypatch.setattr(
        platform_client,
        "load_genesis_auth_config",
        lambda: SimpleNamespace(platform_base_url="http://127.0.0.1:9999", assistant_web_url="", studio_web_url=""),
    )
    slow_calls = {"count": 0}

    class _SlowTimeoutAuth:
        def get_status(self):
            return {"authenticated": True, "session": {"org_id": "org-1", "org_name": "测试组织", "sub": "user-1"}}

        def request_with_auth_retry(self, *args, **kwargs):
            slow_calls["count"] += 1
            # Simulate a 25s HTTP timeout exceeding backoff window if pre-call time were recorded.
            fake_now["t"] += 25.0
            raise TimeoutError("timed out")

    client = platform_client.WorkbenchPlatformClient(auth_service=_SlowTimeoutAuth())
    first = client.get_org_apps(force_refresh=True)
    assert first["error"]["code"] == "PLATFORM_UNREACHABLE"
    assert platform_client.is_org_catalog_in_backoff() is True
    # 1s after timeout completes, second call must still hit backoff instead of timing out again.
    fake_now["t"] += 1.0
    second = client.get_org_apps(force_refresh=True)
    assert second["error"]["code"] == "PLATFORM_UNREACHABLE"
    assert slow_calls["count"] == 1
    platform_client.clear_workbench_org_cache()

    # 2. Verify runtime_bridge fails fast before LLM planning on page/data prompts when org catalog is in backoff.
    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {})
    monkeypatch.setattr(runtime_bridge, "is_org_catalog_in_backoff", lambda: True)

    llm_calls = {"count": 0}

    async def invoke(messages, max_tokens, temperature):
        llm_calls["count"] += 1
        if llm_calls["count"] == 1:
            return SimpleNamespace(content=json.dumps({
                "route": "answer",
                "answer": "云证明是用于在线申领与核验电子证明的服务。",
                "goals": [{"quote": "什么是云证明", "kind": "answer"}],
            }, ensure_ascii=False))
        return SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True}))

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
        ctx = await _bind(http, "wb_catalog_fastfail", mode="guided_auto")
        resp = await http.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_catalog_ff_1",
                "user_prompt": "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数",
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        inc = next(data for ev, data in frames if ev == "turn.incomplete")
        assert inc["detail_key"] == "workbenchPlan.catalogUnavailable"
        assert inc["phase"] == "preflight"
        assert inc["recovery"]["action"] == "retry"
        assert llm_calls["count"] == 0

        # Pure advice question must still be answered normally even when org catalog is unreachable.
        resp_advice = await http.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_catalog_ff_2",
                "user_prompt": "什么是云证明？",
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
            },
        )
        assert resp_advice.status_code == 200
        advice_frames = _parse_sse_frames(resp_advice.text)
        assert llm_calls["count"] >= 1
        assert any(ev == "turn.done" for ev, _ in advice_frames)


async def test_source_binding_experiments_b_c_d_e_prevent_multi_source_and_phantom_field_capture(tmp_path, monkeypatch):
    """TDD regression for Experiments B, C, D, E from wbt_4a3d5bbec211."""
    prompt = "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    staged_plan = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请列表"},
        "deferred_goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
            {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "生成一份包含统计图表的word文档报告", "kind": "docx"},
        ],
    }
    valid_api_bound = {
        "route": "data",
        "full_scope": True,
        "context": ["打开云证明工作台下的证明申请菜单"],
        "goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "issuingDept"}},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "生成一份包含统计图表的word文档报告", "kind": "docx"},
        ],
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True}],
    }
    multi_source_bound = {
        **valid_api_bound,
        "sources": [
            {"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True},
            {"kind": "dom", "tab_id": TAB_A, "required_headers": ["证明名称", "颁证部门", "状态"], "all_pages": True},
        ],
    }
    phantom_field_bound = {
        **valid_api_bound,
        "goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "颁证部门"}},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "生成一份包含统计图表的word文档报告", "kind": "docx"},
        ],
    }

    async def _run_case(case_id: str, bind_replies: list[dict]) -> tuple[list[tuple[str, dict]], list[str]]:
        bridge, app = _setup_runtime(tmp_path / case_id, monkeypatch)
        replies = iter([
            SimpleNamespace(content=json.dumps(staged_plan, ensure_ascii=False)),
            *[SimpleNamespace(content=json.dumps(item, ensure_ascii=False)) for item in bind_replies],
        ])
        captured_tools: list[str] = []

        async def invoke(messages, max_tokens, temperature):
            return next(replies)

        def _canonical_bytes(value) -> bytes:
            return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()

        async def fake_read_primary(tool_name: str, args: dict):
            captured_tools.append(tool_name)
            if tool_name == "workbench_list_apis":
                if args.get("since_seq"):
                    return True, json.dumps({
                        "seq": 12,
                        "apis": [{
                            "reqId": "req_cert_list",
                            "method": "GET",
                            "urlPath": "/api/cert/apply/list?pageNum=1&pageSize=10",
                            "itemsPath": "rows",
                            "totalCount": 3,
                            "itemCount": 3,
                            "sampleKeys": ["id", "issuingDept", "status"],
                            "observedKeyCount": 3,
                            "schemaTruncated": False,
                            "nonScalarKeys": ["attachments"],
                        }],
                    })
                return True, json.dumps({"seq": 5, "apis": []})
            if tool_name == "workbench_list_visible_links":
                return True, json.dumps({"links": []})
            if tool_name == "workbench_navigate_menu":
                return True, json.dumps({"ok": True, "navigated": True, "url": ORIGIN + "/cert/apply", "nav_start_seq": 6})
            if tool_name == "workbench_page_profile":
                return True, json.dumps({
                    "url": ORIGIN + "/cert/apply",
                    "title": "证明申请",
                    "textExcerpt": "证明申请列表 颁证部门 状态",
                    "tables": [{"headers": ["证明名称", "颁证部门", "状态"], "row_count": 3}],
                })
            if tool_name == "workbench_capture_api":
                path = "/api/cert/apply/list"
                proof = {
                    "protocol": "snapshot_v1",
                    "snapshot_digest": "a" * 64,
                    "key_path": "id",
                    "grain": "record",
                    "scope_fields": [],
                    "scope_values": {},
                    "items_path": "rows",
                    "scope_digest": sha256(_canonical_bytes([ORIGIN, path, "rows", []])).hexdigest(),
                    "key_digest": sha256(_canonical_bytes(["1", "2", "3"])).hexdigest(),
                    "page_rows": [3],
                    "received_rows": 3,
                    "terminated": True,
                }
                return True, json.dumps({
                    "ok": True,
                    "source_url": ORIGIN + path,
                    "pages_fetched": 1,
                    "records": [
                        {"id": "1", "issuingDept": "市场服务审批股", "status": "已颁证"},
                        {"id": "2", "issuingDept": "市场服务审批股", "status": "审批中"},
                        {"id": "3", "issuingDept": "行政审批局", "status": "已颁证"},
                    ],
                    "collection": proof,
                    "coverage": {"status": "complete", "captured_pages": 1, "captured_rows": 3},
                })
            return False, json.dumps({"error": "UNEXPECTED_TOOL"})

        async def fake_build(*, entry, agent, allowed_origins, collector):
            entry.planner_model = SimpleNamespace(invoke=invoke)
            collector.browser_snapshot_available = True
            collector.read_registered_browser = fake_read_primary
            return SimpleNamespace()

        monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
            ctx = await _bind(http, f"wb_exp_{case_id}", mode="guided_auto")
            resp = await http.post(
                API + "/turn",
                json={
                    **ctx,
                    "turn_request_id": f"req_exp_{case_id}",
                    "user_prompt": prompt,
                    "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
                },
            )
            assert resp.status_code == 200
            return _parse_sse_frames(resp.text), captured_tools

    # Experiment B: model initially emits api+dom, Stage 3 contract guard triggers 1 repair -> converges & succeeds.
    frames_b, tools_b = await _run_case(
        "b",
        [multi_source_bound, valid_api_bound, valid_api_bound],
    )
    assert any(ev == "turn.done" for ev, _ in frames_b), frames_b
    assert "workbench_capture_api" in tools_b

    # Experiment C: both passes stubbornly emit api+dom -> blocked before capture, binding stage NEVER shows green done.
    frames_c, tools_c = await _run_case(
        "c",
        [multi_source_bound, multi_source_bound, multi_source_bound, multi_source_bound],
    )
    assert not any(ev == "turn.done" for ev, _ in frames_c)
    assert "workbench_capture_api" not in tools_c
    stage_c = [data for ev, data in frames_c if ev == "turn.stage" and data.get("stage_id") == "binding"]
    assert not any(item.get("status") == "done" for item in stage_c)
    inc_c = next(data for ev, data in frames_c if ev == "turn.incomplete")
    assert inc_c["detail_key"] == "workbenchPlan.sourceMultiple"
    assert inc_c["recovery"]["action"] == "continue_on_current_page"

    # Experiment E: single API bound to DOM Chinese header "颁证部门" -> blocked BEFORE capture with sourceFieldUnresolved.
    frames_e, tools_e = await _run_case(
        "e",
        [phantom_field_bound, phantom_field_bound, phantom_field_bound, phantom_field_bound],
    )
    assert not any(ev == "turn.done" for ev, _ in frames_e)
    assert "workbench_capture_api" not in tools_e
    stage_e = [data for ev, data in frames_e if ev == "turn.stage" and data.get("stage_id") == "binding"]
    assert not any(item.get("status") == "done" for item in stage_e)
    inc_e = next(data for ev, data in frames_e if ev == "turn.incomplete")
    assert inc_e["detail_key"] == "workbenchPlan.sourceFieldUnresolved"
    assert inc_e["recovery"]["action"] == "continue_on_current_page"


async def test_adaptive_catalog_budget_clarify_passthrough_compare_and_resume_on_current_page(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench.task_planning import (
        SourceContractError,
        api_catalog,
        validate_bound_fields_against_catalog,
    )

    # 1. Adaptive api_catalog budget: <=5 list APIs keep 120 keys; >5 list APIs cap at 48 with schemaTruncated=True;
    #    trial=True preserves legacy compact format without extra keys.
    wide_keys = [f"col_{i}" for i in range(115)]
    single_list_cat = api_catalog(
        TAB_A,
        [{
            "reqId": "req_wide",
            "method": "GET",
            "urlPath": "/api/wide",
            "itemsPath": "rows",
            "itemCount": 20,
            "totalCount": 399,
            "sampleKeys": wide_keys,
            "observedKeyCount": 115,
            "nonScalarKeys": ["attachments"],
        }],
        [],
    )
    assert len(single_list_cat[0]["sampleKeys"]) == 115
    assert "schemaTruncated" not in single_list_cat[0]
    assert single_list_cat[0]["nonScalarKeys"] == ["attachments"]

    many_apis = [
        {
            "reqId": f"req_{idx}",
            "method": "GET",
            "urlPath": f"/api/list/{idx}",
            "itemsPath": "rows",
            "itemCount": 10,
            "totalCount": 10,
            "sampleKeys": [f"k_{i}" for i in range(80)],
        }
        for idx in range(6)
    ]
    capped_cat = api_catalog(TAB_A, many_apis, [])
    assert len(capped_cat[0]["sampleKeys"]) == 48
    assert capped_cat[0]["schemaTruncated"] is True

    trial_cat = api_catalog(TAB_A, many_apis[:1], [], trial=True)
    assert len(trial_cat[0]["sampleKeys"]) == 40
    assert "schemaTruncated" not in trial_cat[0]

    # 2. Non-scalar key rejection & dual-source cross-tab comparison compatibility & iframe DOM exemption.
    prompt_cmp = "对账两个系统的金额"
    tab_b = "tab_" + "b" * 32
    cmp_intent = TaskIntent.parse(
        prompt_cmp,
        {
            "route": "data",
            "full_scope": True,
            "goals": [{
                "quote": "对账两个系统的金额",
                "kind": "compare",
                "comparisons": [{"left": "amount", "right": "金额", "type": "decimal"}],
            }],
            "sources": [
                {"kind": "api", "tab_id": TAB_A, "req_id": "req_left", "all_pages": True, "record_key": "id"},
                {"kind": "dom", "tab_id": tab_b, "required_headers": ["编号", "金额"], "all_pages": True, "record_key": "编号", "frame_id": "frame_1"},
            ],
        },
    )
    validate_bound_fields_against_catalog(
        cmp_intent,
        {
            "apis": [{"tab_id": TAB_A, "reqId": "req_left", "itemsPath": "rows", "itemCount": 2, "sampleKeys": ["id", "amount"]}],
            "tables": [{"headers": ["不同主表头"]}],  # iframe source must NOT be falsely rejected by main-doc table headers
        },
    )

    non_scalar_intent = TaskIntent.parse(
        "按附件统计记录数",
        {
            "route": "data",
            "full_scope": True,
            "goals": [{"quote": "按附件统计记录数", "kind": "metric", "metric": {"metric": "count", "group_column": "attachments"}}],
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_wide", "all_pages": True}],
        },
    )
    with pytest.raises(SourceContractError) as non_scalar_exc:
        validate_bound_fields_against_catalog(non_scalar_intent, {"apis": single_list_cat, "tables": []})
    assert non_scalar_exc.value.code == "SOURCE_FIELD_UNRESOLVED"

    # 3. Stage 3 bind_data_intent must pass through legitimate route="clarify" without triggering repair failure.
    staged_clarify = TaskIntent.parse(
        "打开证明申请菜单，统计按未知维度分组的记录数",
        {
            "route": "staged_data",
            "full_scope": True,
            "navigation": {"menu_path": ["证明申请"], "target_hint": "证明申请列表"},
            "deferred_goals": [{"quote": "统计按未知维度分组的记录数", "kind": "metric", "metric_kind": "count"}],
        },
    )
    clarify_reply = {"route": "clarify", "question": "接口字段仅有 id、status，请确认按哪个字段分组？"}

    async def invoke_clarify(messages, max_tokens, temperature):
        return SimpleNamespace(content=json.dumps(clarify_reply, ensure_ascii=False))

    clarified = await bind_data_intent(
        SimpleNamespace(invoke=invoke_clarify),
        "打开证明申请菜单，统计按未知维度分组的记录数",
        staged_clarify,
        {"apis": single_list_cat, "tables": []},
    )
    assert clarified.route == "clarify"
    assert "status" in (clarified.question or "")

    # 4. resume_on_current_page=True refreshes live page profile/APIs and injects user_confirmed_on_target_page.
    bridge, app = _setup_runtime(tmp_path / "resume_cur", monkeypatch)
    seen_contexts: list[dict] = []
    direct_plan = {
        "route": "data",
        "full_scope": True,
        "goals": [{"quote": "统计所有记录数", "kind": "metric", "metric": {"metric": "count"}}],
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_live_1", "all_pages": True}],
    }

    async def invoke_resume(messages, max_tokens, temperature):
        seen_contexts.append(json.loads(messages[1]["content"])["available"])
        return SimpleNamespace(content=json.dumps(direct_plan, ensure_ascii=False))

    def _canonical_bytes(value) -> bytes:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()

    async def fake_read_resume(tool_name: str, args: dict):
        if tool_name == "workbench_page_profile":
            return True, json.dumps({
                "url": ORIGIN + "/staging/proofApply",
                "title": "证明申请",
                "textExcerpt": "证明申请列表",
                "tables": [{"headers": ["编号", "状态"], "row_count": 1}],
            })
        if tool_name == "workbench_list_apis":
            return True, json.dumps({
                "seq": 2,
                "apis": [{
                    "reqId": "req_live_1",
                    "method": "GET",
                    "urlPath": "/api/cert/list",
                    "itemsPath": "rows",
                    "itemCount": 1,
                    "totalCount": 1,
                    "sampleKeys": ["id", "status"],
                }],
            })
        if tool_name == "workbench_capture_api":
            path = "/api/cert/list"
            proof = {
                "protocol": "snapshot_v1",
                "snapshot_digest": "b" * 64,
                "key_path": "id",
                "grain": "record",
                "scope_fields": [],
                "scope_values": {},
                "items_path": "rows",
                "scope_digest": sha256(_canonical_bytes([ORIGIN, path, "rows", []])).hexdigest(),
                "key_digest": sha256(_canonical_bytes(["1"])).hexdigest(),
                "page_rows": [1],
                "received_rows": 1,
                "terminated": True,
            }
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + path,
                "pages_fetched": 1,
                "records": [{"id": "1", "status": "已通过"}],
                "collection": proof,
                "coverage": {"status": "complete", "captured_pages": 1, "captured_rows": 1},
            })
        raise AssertionError(f"Should not navigate when resumed directly on target page: {tool_name}")

    async def fake_build_resume(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke_resume)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = fake_read_resume
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build_resume)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
        ctx = await _bind(http, "wb_resume_cur", mode="guided_auto")
        resp = await http.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_resume_cur_1",
                "user_prompt": "打开证明申请菜单，统计所有记录数",
                "resume_on_current_page": True,
                "page_snapshot": {"url": ORIGIN + "/staging/proofApply", "textExcerpt": "证明申请"},
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        assert any(ev == "turn.done" for ev, _ in frames), frames
        assert seen_contexts and seen_contexts[0].get("user_confirmed_on_target_page") is True
        assert seen_contexts[0]["apis"][0]["reqId"] == "req_live_1"


async def test_flexible_quote_normalization_stage3_quote_reconciliation_and_table_alignment_plumbing(
    tmp_path, monkeypatch, caplog,
):
    """Verify P0-1 (normalized quotes + Stage-3 quote reconciliation + repair diag context)
    and P0-2 (tableAlignment sanitization + profile-to-list_apis merge)."""
    import logging
    from jiuwenswarm.genesis_workbench.task_planning import (
        TaskIntent,
        api_catalog,
        bind_data_intent,
    )

    prompt = (
        "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，"
        "并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    )

    # 1. Case & punctuation normalization in Stage 1: "Word文档报告" matches "word文档报告",
    #    comma/space variant matches "、" without triggering brittle Unknown quote.
    staged = TaskIntent.parse(
        prompt,
        {
            "route": "staged_data",
            "full_scope": True,
            "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请"},
            "deferred_goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
                {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
                {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
                {"quote": "包含统计图表", "kind": "chart"},
                {"quote": "Word 文档报告", "kind": "docx"},
            ],
        },
    )
    assert staged.route == "staged_data"

    # 2. Invented quote in Stage 1 MUST still be rejected with exact field location (no business data echoed).
    with pytest.raises(ValueError, match=r"Unknown quote at goals\[0\]\.quote"):
        TaskIntent.parse(
            "算均值，别导出",
            {"route": "answer", "answer": "ok", "goals": [{"kind": "answer", "quote": "计算全部"}]},
        )

    # 3. Stage-3 (bind_data_intent): even if LLM paraphrases quotes ("按颁证部门统计", "按状态统计",
    #    "生成Word文档报告") and puts overlapping text in context[], reconciliation reuses Stage-1
    #    validated quotes cleanly on the FIRST pass without burning repair or raising Unknown quote.
    api_raw = [
        {
            "reqId": "req_cert_82",
            "method": "GET",
            "urlPath": "/api/cert/apply/list",
            "itemsPath": "data.rows",
            "itemCount": 10,
            "totalCount": 399,
            "sampleKeys": ["id", "issueDeptName", "statusName", "secret_token"],
            "populatedKeyCount": 3,
            "observedKeyCount": 82,
            "tableAlignment": {
                "matchedColumns": 2,
                "totalTableColumns": 6,
                "tableIndex": 1,
                "columns": [
                    {"header": "颁证部门", "field": "issueDeptName", "match": "exact_value", "score": 1.0},
                    {"header": "状态", "field": "statusName", "match": "exact_value", "score": 1.0},
                    {"header": "秘钥", "field": "secret_token", "match": "exact_value", "score": 1.0},
                ],
                "unmatchedHeaders": ["操作"],
            },
        }
    ]
    # Verify profile -> list_apis alignment merge & api_catalog sanitization.
    merged = runtime_bridge._merge_profile_api_alignments(
        [{k: v for k, v in api_raw[0].items() if k != "tableAlignment"}],
        api_raw,
    )
    assert merged[0]["tableAlignment"]["matchedColumns"] == 2
    cat = api_catalog(TAB_A, merged, [], trial=False)
    assert cat[0]["populatedKeyCount"] == 3
    assert [c["field"] for c in cat[0]["tableAlignment"]["columns"]] == ["issueDeptName", "statusName"]
    assert "secret_token" not in json.dumps(cat)
    # trial=True must remain strictly unchanged (no tableAlignment or populatedKeyCount).
    trial_cat = api_catalog(TAB_A, merged, [], trial=True)
    assert "tableAlignment" not in trial_cat[0]
    assert "populatedKeyCount" not in trial_cat[0]

    paraphrased_bound = {
        "route": "data",
        "full_scope": True,
        "context": ["打开云证明工作台下的证明申请菜单"],
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_82", "items_path": "data.rows", "all_pages": True}],
        "goals": [
            {"quote": "统计证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "按颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "issueDeptName"}},
            {"quote": "按状态统计", "kind": "metric", "metric": {"metric": "count", "group_column": "statusName"}},
            {"quote": "生成统计图表", "kind": "chart"},
            {"quote": "生成Word文档报告", "kind": "docx"},
        ],
    }
    bind_calls = {"n": 0}

    async def invoke_paraphrased(messages, max_tokens, temperature):
        bind_calls["n"] += 1
        return SimpleNamespace(content=json.dumps(paraphrased_bound, ensure_ascii=False))

    bound = await bind_data_intent(
        SimpleNamespace(invoke=invoke_paraphrased),
        prompt,
        staged,
        {"tab": TAB_A, "apis": cat, "tables": [{"headers": ["颁证部门", "状态", "操作"], "row_count": 10}]},
        diag_context={"session": "wb_test_diag", "turn": "wbt_test_diag", "req": "req_test_diag"},
    )
    assert bound.route == "data"
    assert bind_calls["n"] == 2  # Exactly 2 concurrent passes, ZERO repair retries!
    assert {m.group_column for m in bound.metrics} == {None, "issueDeptName", "statusName"}

    # 4. Verify plan_repair diagnostic log carries session=/turn=/req= anchors when a repair actually triggers.
    repair_calls = {"n": 0}

    async def invoke_needs_repair(messages, max_tokens, temperature):
        repair_calls["n"] += 1
        if repair_calls["n"] == 1:
            return SimpleNamespace(content=json.dumps({
                **paraphrased_bound,
                "sources": [
                    paraphrased_bound["sources"][0],
                    {"kind": "dom", "tab_id": TAB_A, "required_headers": ["颁证部门", "状态"], "all_pages": True},
                ],
            }, ensure_ascii=False))
        return SimpleNamespace(content=json.dumps(paraphrased_bound, ensure_ascii=False))

    with caplog.at_level(logging.INFO, logger="jiuwenswarm.genesis_workbench.task_planning"):
        repaired_bound = await bind_data_intent(
            SimpleNamespace(invoke=invoke_needs_repair),
            prompt,
            staged,
            {"tab": TAB_A, "apis": cat, "tables": [{"headers": ["颁证部门", "状态", "操作"], "row_count": 10}]},
            diag_context={"session": "wb_anchor_1", "turn": "wbt_anchor_1", "req": "req_anchor_1"},
        )
    assert repaired_bound.route == "data"
    assert any(
        "session=wb_anchor_1" in rec.message
        and "turn=wbt_anchor_1" in rec.message
        and "stage=plan_repair" in rec.message
        for rec in caplog.records
    )


async def test_observed_exhausted_api_delivers_docx_with_human_note_supports_followup_and_blocks_partial(
    tmp_path, monkeypatch,
):
    """Scheme 1 end-to-end verification:
    1. Ordinary business API (no snapshot_v1 header) with exhausted pagination & matching total
       delivers charts + Word report with clear human-friendly provenance/review note and status='observed'.
    2. Round-2 follow-up in the same session auto-refreshes live page + tableAlignment and receives
       desensitized prior_turn_summary so user corrections seamlessly continue without re-navigating.
    3. Partial / truncated / mismatched captures STILL hard-block with WORKBENCH_FULL_SCOPE_UNVERIFIED.
    """
    from pathlib import Path
    from docx import Document

    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt_r1 = (
        "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，"
        "并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    )
    prompt_r2 = "再帮我按状态导出一份 Excel"

    staged_r1 = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请"},
        "deferred_goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
            {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    }
    bound_r1 = {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_plain_1", "items_path": "rows", "all_pages": True}],
        "goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    }
    direct_r2 = {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_plain_1", "items_path": "rows", "all_pages": True}],
        "goals": [
            {"quote": "按状态", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "导出一份 Excel", "kind": "xlsx"},
        ],
    }

    r2_seen_contexts: list[dict] = []
    capture_mode = {"partial": False}

    async def invoke(messages, max_tokens, temperature):
        payload = json.loads(messages[1]["content"])
        req_text = payload.get("request", "")
        if "staged_plan" in payload:
            return SimpleNamespace(content=json.dumps(bound_r1, ensure_ascii=False))
        if req_text == prompt_r2:
            r2_seen_contexts.append(payload["available"])
            return SimpleNamespace(content=json.dumps(direct_r2, ensure_ascii=False))
        if "proposal" in payload:
            return SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True}))
        return SimpleNamespace(content=json.dumps(staged_r1, ensure_ascii=False))

    sample_records = [
        {"id": 1, "certification": {"dept": {"deptName": "行政审批局"}}, "status": 4},
        {"id": 2, "certification": {"dept": {"deptName": "行政审批局"}}, "status": 5},
        {"id": 3, "certification": {"dept": {"deptName": "自然资源局"}}, "status": 4},
    ]

    async def fake_read(tool_name: str, args: dict):
        if tool_name == "workbench_list_visible_links":
            return True, json.dumps({"links": []})
        if tool_name == "workbench_navigate_menu":
            return True, json.dumps({"ok": True, "url": ORIGIN + "/staging/proofApply", "new_apis": 1})
        if tool_name == "workbench_page_profile":
            return True, json.dumps({
                "url": ORIGIN + "/staging/proofApply",
                "title": "证明申请",
                "tables": [{"table_index": 1, "headers": ["颁证部门", "状态"], "row_count": 3}],
                "enum_dictionaries": [
                    {
                        "source": "api_dict",
                        "name": "proof_status",
                        "map": {"0": "待提交", "4": "已超时", "5": "已办结"},
                    },
                ],
                "apis": [{
                    "reqId": "req_plain_1",
                    "method": "GET",
                    "urlPath": "/api/cert/list",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "sampleKeys": ["id", "certification.dept.deptName", "status"],
                    "populatedKeyCount": 3,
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
                "seq": 5,
                "apis": [{
                    "reqId": "req_plain_1",
                    "method": "GET",
                    "urlPath": "/api/cert/list",
                    "itemsPath": "rows",
                    "itemCount": 3,
                    "totalCount": 3,
                    "sampleKeys": ["id", "certification.dept.deptName", "status"],
                }],
            })
        if tool_name == "workbench_capture_api":
            if capture_mode["partial"]:
                return True, json.dumps({
                    "ok": True,
                    "source_url": ORIGIN + "/api/cert/list",
                    "pages_fetched": 1,
                    "total_count": 399,
                    "records": sample_records[:1],
                    "coverage": {
                        "channel": "api_capture",
                        "status": "partial",
                        "traversal": "page_limit",
                        "captured_pages": 1,
                        "captured_rows": 1,
                        "expected_rows": 399,
                        "issues": ["PAGE_LIMIT_REACHED"],
                        "reason": "PAGE_LIMIT_REACHED",
                    },
                })
            # Ordinary third-party paginated REST API: NO snapshot_v1 collection proof,
            # traversal exhausted, captured_rows == expected_rows == 3.
            return True, json.dumps({
                "ok": True,
                "source_url": ORIGIN + "/api/cert/list",
                "pages_fetched": 2,
                "total_count": 3,
                "records": sample_records,
                "coverage": {
                    "channel": "api_capture",
                    "status": "unknown",
                    "traversal": "exhausted",
                    "captured_pages": 2,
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
        # 1. Round 1: ordinary exhausted API delivers Word report + charts with status='observed' & 3 facts.
        ctx = await _bind(http, "wb_observed_ok", mode="guided_auto")
        r1 = await http.post(
            API + "/turn",
            json={
                **ctx,
                "app_name": "政务数据协同平台",
                "turn_request_id": "req_obs_r1",
                "user_prompt": prompt_r1,
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
            },
        )
        assert r1.status_code == 200
        frames_r1 = _parse_sse_frames(r1.text)
        done_r1 = [d for ev, d in frames_r1 if ev == "turn.done"]
        assert len(done_r1) == 1, frames_r1
        assert done_r1[0]["artifact_count"] == 1
        assert done_r1[0]["verification"]["status"] == "observed"
        assert len(done_r1[0]["verification"]["facts"]) == 3
        # Verify deduplicated ui.collection cards: 1 API capture + 3 host calculations = 4 distinct datasets (NOT 7!)
        # and the enriched primary capture card carries sanitized provenance (endpoint + field alignment + dict).
        collection_r1 = [d for ev, d in frames_r1 if ev == "ui.collection"]
        distinct_collection_ids = {d["dataset_id"] for d in collection_r1}
        assert len(distinct_collection_ids) == 4, f"Expected 4 distinct collection datasets, got {distinct_collection_ids}"
        primary_ds_id = collection_r1[0]["dataset_id"]
        primary_cards = [d for d in collection_r1 if d["dataset_id"] == primary_ds_id]
        provenance_r1 = primary_cards[-1]["coverage"].get("provenance")
        assert isinstance(provenance_r1, dict), primary_cards[-1]
        assert provenance_r1["source_kind"] == "api"
        assert provenance_r1["endpoint"] == "GET /api/cert/list"
        assert provenance_r1["dimensions"] == [
            {
                "label": "颁证部门",
                "field": "certification.dept.deptName",
                "role": "group",
                "alignment": "exact",
                "dict_translated": False,
            },
            {
                "label": "状态",
                "field": "status",
                "role": "group",
                "alignment": "partition",
                "dict_translated": True,
            },
        ]
        # Verify human-readable app_name, Chinese group_label, and translated enum breakdown labels
        sources_r1 = done_r1[0]["verification"]["sources"]
        assert sources_r1[0].get("app_name") == "政务数据协同平台"
        facts_r1 = done_r1[0]["verification"]["facts"]
        group_labels = {f.get("group_label") for f in facts_r1 if f.get("group")}
        assert group_labels == {"颁证部门", "状态"}
        status_fact = next(f for f in facts_r1 if f.get("group") == "status")
        status_labels = {item["label"] for item in status_fact["breakdown"]["items"]}
        assert status_labels == {"已超时（4）", "已办结（5）"}
        artifacts_r1 = [d for ev, d in frames_r1 if ev == "ui.artifact"]
        assert len(artifacts_r1) == 1 and artifacts_r1[0]["kind"] == "docx"

        # Inspect generated .docx for executive Chinese headings, enum labels, clean provenance appendix
        docx_path = Path(artifacts_r1[0]["file_path"])
        doc = Document(str(docx_path))
        full_doc_text = "\n".join(p.text for p in doc.paragraphs)
        all_table_text = "\n".join(
            cell.text for tbl in doc.tables for row in tbl.rows for cell in row.cells
        )
        assert "基于业务页面实时接口自动翻页采集" in full_doc_text
        assert "复核提示" in full_doc_text
        assert "证据不足" not in full_doc_text
        assert "按「颁证部门」分组统计" in full_doc_text
        assert "按「状态」分组统计" in full_doc_text
        assert "certification.dept.deptName" not in full_doc_text
        assert "无法确认覆盖" not in full_doc_text
        assert "附录：数据溯源与复核信息" in full_doc_text
        assert "已超时（4）" in all_table_text
        assert "已办结（5）" in all_table_text

        # 2. Round 2: follow-up turn seamlessly receives live page + tableAlignment + prior_turn_summary.
        r2 = await http.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_obs_r2",
                "user_prompt": prompt_r2,
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "旧快照"},
            },
        )
        assert r2.status_code == 200
        frames_r2 = _parse_sse_frames(r2.text)
        done_r2 = [d for ev, d in frames_r2 if ev == "turn.done"]
        assert len(done_r2) == 1, frames_r2
        assert r2_seen_contexts, "Round 2 must invoke interpret with refreshed context"
        assert r2_seen_contexts[0]["url"] == ORIGIN + "/staging/proofApply"
        assert r2_seen_contexts[0]["apis"][0]["tableAlignment"]["matchedColumns"] == 2
        assert r2_seen_contexts[0]["prior_turn_summary"]["rows"] == 3
        assert r2_seen_contexts[0]["prior_turn_summary"]["pages"] == 2
        assert any(ev == "ui.artifact" and d.get("kind") == "excel" for ev, d in frames_r2)

        # 3. Partial / truncated capture MUST STILL hard-block with WORKBENCH_FULL_SCOPE_UNVERIFIED.
        capture_mode["partial"] = True
        ctx_partial = await _bind(http, "wb_observed_partial", mode="guided_auto")
        r3 = await http.post(
            API + "/turn",
            json={
                **ctx_partial,
                "turn_request_id": "req_obs_partial",
                "user_prompt": prompt_r1,
                "page_snapshot": {"url": ORIGIN + "/index", "textExcerpt": "首页"},
            },
        )
        assert r3.status_code == 200
        frames_r3 = _parse_sse_frames(r3.text)
        assert any(
            ev == "turn.incomplete" and d.get("code") == "WORKBENCH_FULL_SCOPE_UNVERIFIED"
            for ev, d in frames_r3
        ), frames_r3
        assert not any(ev == "ui.artifact" for ev, _ in frames_r3)
        assert not any(ev == "turn.done" for ev, _ in frames_r3)


async def test_bind_field_conflict_alignment_tiebreaker_arbitration_clarify_and_diag_logs(caplog):
    """Verify Stage-3 field-only conflict handling:
    1. Deterministic host tableAlignment tie-breaker resolves aligned vs unaligned field in 0 extra LLM calls.
    2. Unaligned 2-field tie triggers 1-shot arbitration (restricted to vetted candidates) or concrete clarify.
    3. Arbitration failure/rejection falls back to concrete candidate-field clarify (not generic conflict).
    4. Real scope/source conflict still raises RequirementConflict("conflictScope") with structured diag log.
    """
    import logging
    from jiuwenswarm.genesis_workbench.task_planning import (
        RequirementConflict,
        TaskIntent,
        bind_data_intent,
    )

    prompt = (
        "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，"
        "并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    )
    staged = TaskIntent.parse(
        prompt,
        {
            "route": "staged_data",
            "full_scope": True,
            "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请"},
            "deferred_goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
                {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
                {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
                {"quote": "包含统计图表", "kind": "chart"},
                {"quote": "word文档报告", "kind": "docx"},
            ],
        },
    )
    fresh_ctx = {
        "tab": TAB_A,
        "tables": [{"table_index": 1, "headers": ["颁证部门", "状态"], "row_count": 10}],
        "apis": [
            {
                "tab_id": TAB_A,
                "reqId": "req_cert_82",
                "method": "GET",
                "urlPath": "/api/cert/list",
                "itemsPath": "rows",
                "itemCount": 10,
                "totalCount": 399,
                "sampleKeys": [
                    "id",
                    "certification.dept.deptName",
                    "deptName",
                    "status",
                    "applyStatus",
                    "otherCol",
                ],
                "populatedKeyCount": 5,
                "tableAlignment": {
                    "matchedColumns": 1,
                    "totalTableColumns": 2,
                    "tableIndex": 1,
                    "columns": [
                        {
                            "header": "颁证部门",
                            "field": "certification.dept.deptName",
                            "match": "exact_value",
                            "score": 1.0,
                        },
                    ],
                    "unmatchedHeaders": ["状态"],
                },
            }
        ],
    }

    def _plan(dept_col: str, status_col: str) -> dict:
        return {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_82", "items_path": "rows", "all_pages": True}],
            "goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": dept_col}},
                {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": status_col}},
                {"quote": "包含统计图表", "kind": "chart"},
                {"quote": "word文档报告", "kind": "docx"},
            ],
        }

    # 1. Layer 1: Pass 1 uses host-aligned 'certification.dept.deptName', Pass 2 drifts to 'deptName'.
    #    Deterministic tableAlignment tie-breaker selects Pass 1 with ZERO extra LLM calls!
    seq1 = iter([_plan("certification.dept.deptName", "status"), _plan("deptName", "status")])
    calls1 = {"n": 0}

    async def invoke1(messages, max_tokens, temperature):
        calls1["n"] += 1
        return SimpleNamespace(content=json.dumps(next(seq1), ensure_ascii=False))

    with caplog.at_level(logging.INFO, logger="jiuwenswarm.genesis_workbench.task_planning"):
        res1 = await bind_data_intent(
            SimpleNamespace(invoke=invoke1),
            prompt,
            staged,
            fresh_ctx,
            diag_context={"session": "wb_tie_1", "turn": "wbt_tie_1", "req": "req_tie_1"},
        )
    assert calls1["n"] == 2
    assert {m.group_column for m in res1.metrics} == {None, "certification.dept.deptName", "status"}
    assert any(
        "session=wb_tie_1" in r.message
        and "stage=plan_conflict " in r.message
        and "diff_a=" in r.message
        and "diff_b=" in r.message
        for r in caplog.records
    )
    assert any(
        "session=wb_tie_1" in r.message
        and "stage=plan_conflict_resolved" in r.message
        and "method=table_alignment" in r.message
        for r in caplog.records
    )

    # 2. Layer 2a: Unaligned status tie ('status' vs 'applyStatus') -> 1-shot arbitration converges cleanly.
    caplog.clear()
    seq2 = iter([
        _plan("certification.dept.deptName", "status"),
        _plan("certification.dept.deptName", "applyStatus"),
        _plan("certification.dept.deptName", "status"),
    ])
    calls2 = {"n": 0}

    async def invoke2(messages, max_tokens, temperature):
        calls2["n"] += 1
        return SimpleNamespace(content=json.dumps(next(seq2), ensure_ascii=False))

    with caplog.at_level(logging.INFO, logger="jiuwenswarm.genesis_workbench.task_planning"):
        res2 = await bind_data_intent(
            SimpleNamespace(invoke=invoke2),
            prompt,
            staged,
            fresh_ctx,
            diag_context={"session": "wb_arb_1", "turn": "wbt_arb_1", "req": "req_arb_1"},
        )
    assert calls2["n"] == 3
    assert {m.group_column for m in res2.metrics} == {None, "certification.dept.deptName", "status"}
    assert any(
        "session=wb_arb_1" in r.message
        and "stage=plan_conflict_resolved" in r.message
        and "method=arbitrate" in r.message
        for r in caplog.records
    )

    # 3. Layer 2b: Arbitration invents an unvetted column ('otherCol') -> rejected and safely falls back
    #    to concrete field-clarify naming 'status' and 'applyStatus'.
    caplog.clear()
    seq3 = iter([
        _plan("certification.dept.deptName", "status"),
        _plan("certification.dept.deptName", "applyStatus"),
        _plan("certification.dept.deptName", "otherCol"),
    ])

    async def invoke3(messages, max_tokens, temperature):
        return SimpleNamespace(content=json.dumps(next(seq3), ensure_ascii=False))

    with caplog.at_level(logging.INFO, logger="jiuwenswarm.genesis_workbench.task_planning"):
        res3 = await bind_data_intent(
            SimpleNamespace(invoke=invoke3),
            prompt,
            staged,
            fresh_ctx,
            diag_context={"session": "wb_clr_1", "turn": "wbt_clr_1", "req": "req_clr_1"},
        )
    assert res3.route == "clarify"
    assert res3.question and "status" in res3.question and "applyStatus" in res3.question
    assert any(
        "session=wb_clr_1" in r.message
        and "stage=plan_conflict_clarify" in r.message
        and "method=arbitrate_rejected" in r.message
        for r in caplog.records
    )

    # 4. Non-field conflict (API vs DOM source mismatch) MUST still raise RequirementConflict("conflictScope").
    dom_plan = {
        **_plan("颁证部门", "状态"),
        "sources": [{"kind": "dom", "tab_id": TAB_A, "required_headers": ["颁证部门", "状态"], "all_pages": True}],
    }
    seq4 = iter([_plan("certification.dept.deptName", "status"), dom_plan])

    async def invoke4(messages, max_tokens, temperature):
        return SimpleNamespace(content=json.dumps(next(seq4), ensure_ascii=False))

    with pytest.raises(RequirementConflict, match="conflictScope"):
        await bind_data_intent(
            SimpleNamespace(invoke=invoke4),
            prompt,
            staged,
            fresh_ctx,
            diag_context={"session": "wb_scope_1", "turn": "wbt_scope_1", "req": "req_scope_1"},
        )


def test_platform_client_timeout_is_10s_and_logs_observability_fields(tmp_path, monkeypatch, caplog):
    import logging

    from jiuwenswarm.genesis_workbench import platform_client

    assert platform_client._REQUEST_TIMEOUT_SECONDS == 10.0
    monkeypatch.setattr(platform_client, "get_genesis_auth_dir", lambda: tmp_path)
    platform_client.clear_workbench_org_cache()
    monkeypatch.setattr(
        platform_client,
        "load_genesis_auth_config",
        lambda: SimpleNamespace(platform_base_url="http://127.0.0.1:9999", assistant_web_url="", studio_web_url=""),
    )

    class _TimeoutAuth:
        def get_status(self):
            return {"authenticated": True, "session": {"org_id": "org-1", "org_name": "测试组织", "sub": "user-1"}}

        def request_with_auth_retry(self, *args, **kwargs):
            assert kwargs.get("timeout_seconds") == 10.0
            raise TimeoutError("timed out")

    client = platform_client.WorkbenchPlatformClient(auth_service=_TimeoutAuth())
    with caplog.at_level(logging.WARNING, logger=platform_client.logger.name):
        res = client.get_org_apps(force_refresh=True)
    assert res["error"]["code"] == "PLATFORM_UNREACHABLE"
    assert any(
        "Failed to fetch Genesis workbench org apps:" in rec.message
        and "timeout=10.0s" in rec.message
        and "force_refresh=True" in rec.message
        and "cache_age_s=" in rec.message
        and "ms=" in rec.message
        for rec in caplog.records
    )
    platform_client.clear_workbench_org_cache()


async def test_org_catalog_timeout_reports_503_catalog_unavailable_and_single_force_refresh_per_turn(
    tmp_path, monkeypatch,
):
    from fastapi import FastAPI
    from jiuwenswarm.genesis_workbench import history_store, platform_client

    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "owner-org-timeout")
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "owner-org-timeout")
    monkeypatch.setattr(runtime_bridge, "get_workbench_store", lambda: SimpleNamespace(list_personal_apps=lambda: []))

    state = {"mode": "ok", "force_calls": 0, "cached_calls": 0}

    class _FakePlatform:
        def get_org_apps(self, *, force_refresh: bool = False):
            if force_refresh:
                state["force_calls"] += 1
            else:
                state["cached_calls"] += 1
            if state["mode"] == "ok":
                return {
                    "authenticated": True,
                    "sync_source": "platform",
                    "apps": [{"app_id": APP, "name": "云证明", "url": ORIGIN + "/index"}],
                    "error": None,
                }
            if state["mode"] == "timeout":
                return {
                    "authenticated": True,
                    "sync_source": "stale_cache",
                    "apps": [{"app_id": APP, "name": "云证明", "url": ORIGIN + "/index"}],
                    "error": {"code": "PLATFORM_UNREACHABLE", "message": "timeout"},
                }
            return {
                "authenticated": True,
                "sync_source": "platform",
                "apps": [],
                "error": None,
            }

    monkeypatch.setattr(runtime_bridge, "get_workbench_platform_client", lambda: _FakePlatform())
    monkeypatch.setattr(platform_client, "is_org_catalog_in_backoff", lambda: state["mode"] == "timeout")
    monkeypatch.setattr(runtime_bridge, "is_org_catalog_in_backoff", lambda: state["mode"] == "timeout")
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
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

    llm_calls = {"n": 0}

    async def invoke(messages, max_tokens, temperature):
        llm_calls["n"] += 1
        if llm_calls["n"] == 1:
            return SimpleNamespace(content=json.dumps({
                "route": "answer",
                "answer": "已收到。",
                "goals": [{"quote": "你好", "kind": "answer"}],
            }, ensure_ascii=False))
        return SimpleNamespace(content=json.dumps({"faithful": True, "safe_answer": True}))

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
        # 1. create_session during platform outage MUST fail fast with 503 WORKBENCH_CATALOG_UNAVAILABLE
        #    instead of binding a broken origins=[] session.
        state["mode"] = "timeout"
        bad_create = await http.post(
            API + "/sessions",
            json={
                "wb_session_id": "wb_outage_create",
                "request_id": "wb_outage_create",
                "app_id": APP,
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
            },
        )
        assert bad_create.status_code == 503
        bad_body = bad_create.json()["error"]
        assert bad_body["code"] == "WORKBENCH_CATALOG_UNAVAILABLE"
        assert bad_body["detail_key"] == "workbenchRuntime.catalogUnavailable"
        assert not (tmp_path / "workbench_sessions" / "wb_outage_create" / "binding.json").exists()

        # 2. Normal create_session + single-app turn must perform only ONE force_refresh per turn (not 4).
        state["mode"] = "ok"
        ctx = await _bind(http, "wb_single_refresh", mode="guided_auto")
        state["force_calls"] = 0
        state["cached_calls"] = 0
        ok_turn = await http.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_single_refresh_1",
                "user_prompt": "你好",
            },
        )
        assert ok_turn.status_code == 200
        assert any(ev == "turn.done" for ev, _ in _parse_sse_frames(ok_turn.text))
        assert state["force_calls"] == 1

        # 3. Transient catalog timeout on an existing session MUST return recoverable
        #    WORKBENCH_CATALOG_UNAVAILABLE instead of misreporting WORKBENCH_PERMISSION_CHANGED.
        state["mode"] = "timeout"
        state["force_calls"] = 0
        outage_turn = await http.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_single_refresh_2",
                "user_prompt": "打开云证明工作台下的证明申请菜单",
            },
        )
        assert outage_turn.status_code == 200
        err_frame = next(data for ev, data in _parse_sse_frames(outage_turn.text) if ev == "turn.error")
        assert err_frame["code"] == "WORKBENCH_CATALOG_UNAVAILABLE"
        assert err_frame["detail_key"] == "workbenchRuntime.catalogUnavailable"
        assert err_frame["recoverable"] is True
        assert state["force_calls"] == 1

        # 4. Authoritative HTTP 200 removal MUST still raise WORKBENCH_PERMISSION_CHANGED.
        state["mode"] = "revoked"
        revoked_turn = await http.post(
            API + "/turn",
            json={
                **ctx,
                "turn_request_id": "req_single_refresh_3",
                "user_prompt": "打开云证明工作台下的证明申请菜单",
            },
        )
        assert revoked_turn.status_code == 200
        revoked_frame = next(data for ev, data in _parse_sse_frames(revoked_turn.text) if ev == "turn.error")
        assert revoked_frame["code"] == "WORKBENCH_PERMISSION_CHANGED"
        assert revoked_frame["recoverable"] is False


async def test_staged_data_skips_generic_review_with_cached_apis_skills_and_provenance_sanitizes():
    """Regression for wbt_5a4ac588adfa false clarify block + provenance sanitization."""
    from jiuwenswarm.genesis_workbench.task_execution import (
        _build_collection_provenance,
        _sanitize_endpoint_path,
    )
    from jiuwenswarm.genesis_workbench.task_planning import _build_field_conflict_clarify

    prompt = (
        "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，"
        "并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    )
    staged_plan = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请列表"},
        "deferred_goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
            {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    }
    calls = {"n": 0}

    async def invoke(messages, max_tokens, temperature):
        calls["n"] += 1
        if calls["n"] == 1:
            return SimpleNamespace(content=json.dumps(staged_plan, ensure_ascii=False))
        raise AssertionError("staged_data must NOT invoke generic review LLM call")

    # Even with cached prior-page APIs, dictionary APIs, and global skills in context,
    # Stage 1 staged_data returns immediately in 1 LLM call without false clarify.
    context_with_cached_apis_and_skills = {
        "tab": TAB_A,
        "apis": [
            {
                "tab_id": TAB_A,
                "reqId": "api-1",
                "method": "GET",
                "urlPath": "/cloudcertify/cert/application/list",
                "totalCount": 399,
                "itemCount": 10,
                "sampleKeys": ["id", "certification.dept.deptName", "status"],
            },
            {
                "tab_id": TAB_A,
                "reqId": "api-8",
                "method": "GET",
                "urlPath": "/system/dict/data/type/sys_cert_status",
                "itemCount": 8,
                "sampleKeys": ["dictLabel", "dictValue"],
            },
        ],
        "skills": [
            {"name": "official-doc-writer", "description": "word doc"},
            {"name": "ppt-generator", "description": "ppt slides"},
        ],
    }
    intent = await interpret(SimpleNamespace(invoke=invoke), prompt, context_with_cached_apis_and_skills)
    assert intent.route == "staged_data"
    assert calls["n"] == 1

    # Verify _build_field_conflict_clarify uses plain business column labels when tableAlignment is present.
    bound_a = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "context": ["打开云证明工作台下的证明申请菜单"],
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "api-1", "all_pages": True}],
            "goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
                {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
                {"quote": "包含统计图表", "kind": "chart"},
                {"quote": "word文档报告", "kind": "docx"},
            ],
        },
    )
    bound_b = TaskIntent.parse(
        prompt,
        {
            "route": "data",
            "full_scope": True,
            "context": ["打开云证明工作台下的证明申请菜单"],
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "api-1", "all_pages": True}],
            "goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "applyDeptName"}},
                {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
                {"quote": "包含统计图表", "kind": "chart"},
                {"quote": "word文档报告", "kind": "docx"},
            ],
        },
    )
    clarify_ctx = {
        "apis": [{
            "tab_id": TAB_A,
            "reqId": "api-1",
            "tableAlignment": {
                "columns": [
                    {"header": "颁证部门", "field": "certification.dept.deptName", "match": "exact_value"},
                    {"header": "申请部门", "field": "applyDeptName", "match": "exact_value"},
                ],
            },
        }],
    }
    clarify_intent = _build_field_conflict_clarify(bound_a, bound_b, clarify_ctx)
    assert clarify_intent.route == "clarify"
    assert "颁证部门" in (clarify_intent.question or "")
    assert "申请部门" in (clarify_intent.question or "")
    assert "certification.dept.deptName" not in (clarify_intent.question or "")

    # Verify _sanitize_endpoint_path strips host/query/tokens and _build_collection_provenance skips sensitive fields.
    assert _sanitize_endpoint_path("post", "https://biz.example.com:8443/api/cert/list?token=SECRET123&page=1#frag") == "POST /api/cert/list"
    assert _sanitize_endpoint_path("INVALID", "/api/cert/list?x=1") == "GET /api/cert/list"
    assert _sanitize_endpoint_path("GET", "relative/no-slash") is None

    sensitive_intent = TaskIntent.parse(
        "按密钥和颁证部门统计",
        {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "api-missing", "all_pages": True}],
            "goals": [
                {"quote": "按密钥", "kind": "metric", "metric": {"metric": "count", "group_column": "secret_token"}},
                {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "deptName"}},
            ],
        },
    )
    prov = _build_collection_provenance(
        intent=sensitive_intent,
        catalog=[],
        field_labels={"deptName": "颁证部门"},
        dict_translated_cols=set(),
        source_meta={"source_url": "https://biz.example.com/api/cert/list?access_token=abc"},
    )
    assert prov is not None
    assert prov["endpoint"] == "GET /api/cert/list"
    assert "abc" not in json.dumps(prov)
    assert [d["field"] for d in prov["dimensions"]] == ["deptName"]


async def test_empty_keys_isolation_populated_tiebreaker_and_all_empty_group_profile_followup(
    tmp_path, monkeypatch, caplog,
):
    """Regression for wb_1961e526 (flowStatusDesc all-null field selected over populated status)."""
    import logging
    from jiuwenswarm.genesis_workbench.task_planning import (
        SourceContractError,
        _pick_by_table_alignment,
        api_catalog,
        validate_bound_fields_against_catalog,
    )
    from jiuwenswarm.genesis_workbench.task_execution import execute_data
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    # 1. api_catalog isolates Tier-3 all-null keys into emptyKeys and redacts sensitive keys.
    cat = api_catalog(
        TAB_A,
        [{
            "reqId": "cdp-api-2",
            "method": "GET",
            "urlPath": "/cloudcertify/cert/application/list?page=1",
            "itemsPath": "rows",
            "itemCount": 10,
            "totalCount": 399,
            "sampleKeys": [
                "id",
                "certification.dept.deptName",
                "status",
                "flowStatusDesc",
                "extraNull",
                "secret_token",
            ],
            "populatedKeyCount": 3,
            "observedKeyCount": 6,
            "tableAlignment": {
                "matchedColumns": 2,
                "columns": [
                    {"header": "颁证部门", "field": "certification.dept.deptName", "match": "exact_value", "score": 1.0},
                    {"header": "状态", "field": "status", "match": "partition_match", "score": 0.78, "ambiguousWith": ["applyStatus"]},
                ],
            },
        }],
        [],
        trial=False,
    )
    assert cat[0]["sampleKeys"] == ["id", "certification.dept.deptName", "status"]
    assert cat[0]["emptyKeys"] == ["flowStatusDesc", "extraNull"]
    assert cat[0]["populatedKeyCount"] == 3
    assert "schemaTruncated" not in cat[0]
    assert "secret_token" not in json.dumps(cat)

    # 2. validate_bound_fields_against_catalog rejects emptyKeys (API) and empty_columns (ReuseRead).
    prompt = "统计所有记录数，按颁证部门和状态统计"
    intent_status = TaskIntent.parse(prompt, {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "cdp-api-2", "all_pages": True}],
        "goals": [
            {"quote": "统计所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
            {"quote": "状态统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
        ],
    })
    intent_empty = TaskIntent.parse(prompt, {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "cdp-api-2", "all_pages": True}],
        "goals": [
            {"quote": "统计所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
            {"quote": "状态统计", "kind": "metric", "metric": {"metric": "count", "group_column": "flowStatusDesc"}},
        ],
    })
    validate_bound_fields_against_catalog(intent_status, {"apis": cat}, require_catalog_match=True)
    with pytest.raises(SourceContractError) as exc_api:
        validate_bound_fields_against_catalog(intent_empty, {"apis": cat}, require_catalog_match=True)
    assert exc_api.value.code == "SOURCE_FIELD_UNRESOLVED"
    assert "all-null" in str(exc_api.value)

    ds_id = "ds_" + "b" * 32
    reuse_empty = TaskIntent.parse(prompt, {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "reuse", "dataset_id": ds_id}],
        "goals": [
            {"quote": "统计所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
            {"quote": "状态统计", "kind": "metric", "metric": {"metric": "count", "group_column": "flowStatusDesc"}},
        ],
    })
    with pytest.raises(SourceContractError) as exc_reuse:
        validate_bound_fields_against_catalog(
            reuse_empty,
            {
                "prior_turn_summary": {
                    "reusable_dataset_id": ds_id,
                    "available_columns": ["id", "certification.dept.deptName", "status"],
                    "empty_columns": ["flowStatusDesc"],
                },
            },
            require_catalog_match=False,
        )
    assert exc_reuse.value.code == "SOURCE_FIELD_UNRESOLVED"
    assert "all-null" in str(exc_reuse.value)

    # 3. _pick_by_table_alignment breaks ties deterministically:
    #    (a) aligned (even with ambiguousWith) beats unaligned rival NOT in ambiguousWith
    picked = _pick_by_table_alignment(intent_status, intent_empty, {"apis": cat})
    assert picked is not None and picked[1] == "first"
    #    (b) true ambiguousWith peer still returns None (does not guess between peers)
    intent_peer = TaskIntent.parse(prompt, {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "cdp-api-2", "all_pages": True}],
        "goals": [
            {"quote": "统计所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
            {"quote": "状态统计", "kind": "metric", "metric": {"metric": "count", "group_column": "applyStatus"}},
        ],
    })
    assert _pick_by_table_alignment(intent_status, intent_peer, {"apis": cat}) is None
    #    (c) populated-vs-empty tie-breaker works even without tableAlignment
    cat_no_align = [{k: v for k, v in cat[0].items() if k != "tableAlignment"}]
    picked_pop = _pick_by_table_alignment(intent_status, intent_empty, {"apis": cat_no_align})
    assert picked_pop is not None and picked_pop[1] == "first"

    # 4. _extract_reusable_column_profile separates populated vs empty scalar columns,
    #    including sparse columns populated only after row 200 (never falsely marks them empty).
    rows = [
        {"id": 1, "status": 2, "flowStatusDesc": None, "sparseNote": None, "certification": {"dept": {"deptName": "行政审批局"}}},
        *[
            {"id": i, "status": 5, "flowStatusDesc": "", "sparseNote": None, "certification": {"dept": {"deptName": "自然资源局"}}}
            for i in range(2, 245)
        ],
        {"id": 245, "status": 5, "flowStatusDesc": None, "sparseNote": "late-value", "certification": {"dept": {"deptName": "自然资源局"}}},
    ]
    pop_cols, emp_cols = runtime_bridge._extract_reusable_column_profile(rows)
    assert "status" in pop_cols
    assert "certification.dept.deptName" in pop_cols
    assert "sparseNote" in pop_cols
    assert "flowStatusDesc" in emp_cols
    assert "flowStatusDesc" not in pop_cols

    # 5. execute_data flags all-empty group in metric_profiles, provenance.dimensions, and diag logs.
    from jiuwenswarm.genesis_workbench.datasets import save_dataset
    sess_dir = tmp_path / "wb_empty_group_check"
    sess_dir.mkdir()
    saved_meta, _, _ = save_dataset(
        sess_dir,
        json.dumps(rows[:2], ensure_ascii=False),
        name="证明申请",
        source_app_id=APP,
        source_url=ORIGIN + "/cloudcertify/cert/application/list",
        pages_fetched=1,
        source_kind="api_capture",
    )
    events: list[tuple[str, dict]] = []

    async def _noop_access() -> None:
        return None

    collector = WorkbenchTurnEventCollector(
        app_id=APP,
        app_name="政务数据协同平台",
        exec_mode="guided_auto",
        session_dir=sess_dir,
        read_targets={APP: [ORIGIN]},
        read_target_tabs={TAB_A: APP},
        turn_id="wbt_emptycheck01",
        check_runtime_access=_noop_access,
        emit=lambda ev, data: events.append((ev, data)),
    )
    collector.field_labels = {"flowStatusDesc": "状态", "certification.dept.deptName": "颁证部门"}
    collector.emit_collection(saved_meta)
    reuse_run_intent = TaskIntent.parse(prompt, {
        "route": "data",
        "full_scope": False,
        "sources": [{"kind": "reuse", "dataset_id": saved_meta["dataset_id"]}],
        "goals": [
            {"quote": "统计所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门", "kind": "metric", "metric": {"metric": "count", "group_column": "certification.dept.deptName"}},
            {"quote": "状态统计", "kind": "metric", "metric": {"metric": "count", "group_column": "flowStatusDesc"}},
        ],
    })
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.genesis_workbench.task_execution"):
        await execute_data(reuse_run_intent, collector, [])
    assert any("ALL_EMPTY_GROUP" in rec.message and "flowStatusDesc" in rec.message for rec in caplog.records)
    empty_profile = next(p for p in collector.metric_profiles if p["group_column"] == "flowStatusDesc")
    assert empty_profile["all_empty"] is True
    assert empty_profile["empty_rows"] == 2
    dept_profile = next(p for p in collector.metric_profiles if p["group_column"] == "certification.dept.deptName")
    assert dept_profile["all_empty"] is False
    prov_events = [d for ev, d in events if ev == "ui.collection" and d.get("dataset_id") == saved_meta["dataset_id"]]
    prov_dims = prov_events[-1]["coverage"]["provenance"]["dimensions"]
    status_dim = next(d for d in prov_dims if d["field"] == "flowStatusDesc")
    assert status_dim.get("all_empty") is True

    # 6. Follow-up interpret() with reusable_dataset_id runs extract + data_audit concurrently.
    in_flight = {"cur": 0, "peak": 0}
    reuse_fix_prompt = "按状态分组有问题吧，请修正"
    reuse_fix_reply = {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "reuse", "dataset_id": ds_id}],
        "goals": [
            {"quote": "按状态分组有问题吧，请修正", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
        ],
    }

    async def concurrent_invoke(messages, max_tokens, temperature):
        in_flight["cur"] += 1
        in_flight["peak"] = max(in_flight["peak"], in_flight["cur"])
        await asyncio.sleep(0.03)
        in_flight["cur"] -= 1
        return SimpleNamespace(content=json.dumps(reuse_fix_reply, ensure_ascii=False))

    fixed_intent = await interpret(
        SimpleNamespace(invoke=concurrent_invoke),
        reuse_fix_prompt,
        {
            "tab": TAB_A,
            "prior_turn_summary": {
                "reusable_dataset_id": ds_id,
                "available_columns": ["id", "status", "certification.dept.deptName"],
                "empty_columns": ["flowStatusDesc"],
                "metric_profiles": [{"metric": "count", "group_column": "flowStatusDesc", "all_empty": True}],
            },
        },
    )
    assert fixed_intent.route == "data"
    assert fixed_intent.metrics[0].group_column == "status"
    assert in_flight["peak"] == 2  # Verified concurrent extract + data_audit execution!


async def test_goal_operand_normalization_actionable_errors_and_repair_timeout(monkeypatch, caplog):
    """Regression for wb_69da7f88: harmless empty Goal placeholders pass without repair,
    real operand violations emit actionable diagnostics + desensitized structural logs +
    previous_invalid_plan patch context, and repair timeout defaults to 60s.
    """
    import logging
    from pydantic import ValidationError
    from jiuwenswarm.genesis_workbench.task_planning import (
        TaskIntent,
        _DEFAULT_REPAIR_TIMEOUT_S,
        _resolve_repair_timeout,
        interpret,
    )

    prompt = (
        "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，"
        "并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    )

    # 1. Harmless empty placeholders (metric={}, comparisons=None) on chart/docx pass on first try.
    parsed_clean = TaskIntent.parse(prompt, {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True}],
        "goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "dept"}},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "包含统计图表", "kind": "chart", "metric": {}, "comparisons": None},
            {"quote": "word文档报告", "kind": "docx", "metric": "", "comparisons": None},
        ],
        "context": ["打开云证明工作台下的证明申请菜单"],
        "exclusions": None,
    })
    assert parsed_clean.route == "data"
    assert parsed_clean.kinds == {"metric", "chart", "docx"}

    # 2. Populated metric on non-metric goal MUST NOT be silently dropped (safety invariant!).
    with pytest.raises(ValidationError, match="goal 'chart' must omit metric"):
        TaskIntent.parse(prompt, {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True}],
            "goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "包含统计图表", "kind": "chart", "metric": {"metric": "count", "group_column": "status"}},
            ],
        })

    # 3. route='staged_data' with explicit null optional lists passes cleanly,
    #    while stray non-empty goals fail fast with actionable staged_data guidance.
    staged_with_nulls = TaskIntent.parse(prompt, {
        "route": "staged_data",
        "full_scope": True,
        "goals": None,
        "sources": None,
        "exclusions": None,
        "context": None,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请"},
        "deferred_goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
            {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    })
    assert staged_with_nulls.route == "staged_data"

    with pytest.raises(ValidationError, match="route='staged_data' must use deferred_goals and omit goals"):
        TaskIntent.parse(prompt, {
            "route": "staged_data",
            "full_scope": True,
            "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请"},
            "goals": [
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": None},
            ],
        })

    # 4. Repair timeout defaults to 60s and honors WORKBENCH_PLAN_REPAIR_TIMEOUT_S.
    monkeypatch.delenv("WORKBENCH_PLAN_TIMEOUT_S", raising=False)
    monkeypatch.delenv("WORKBENCH_PLAN_REPAIR_TIMEOUT_S", raising=False)
    assert _DEFAULT_REPAIR_TIMEOUT_S == 60.0
    assert _resolve_repair_timeout() == 60.0
    monkeypatch.setenv("WORKBENCH_PLAN_REPAIR_TIMEOUT_S", "75")
    assert _resolve_repair_timeout() == 75.0

    # 5. Repair call logs desensitized raw_route/goals[...] structure and passes previous_invalid_plan.
    seen_payloads: list[dict] = []
    seen_systems: list[str] = []
    bad_first = {
        "route": "data",
        "full_scope": True,
        "goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": None},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    }
    good_second = {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请"},
        "deferred_goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
            {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    }

    async def invoke_repair(messages, max_tokens, temperature):
        seen_systems.append(messages[0]["content"])
        seen_payloads.append(json.loads(messages[1]["content"]))
        return SimpleNamespace(content=json.dumps(bad_first if len(seen_payloads) == 1 else good_second, ensure_ascii=False))

    with caplog.at_level(logging.INFO, logger="jiuwenswarm.genesis_workbench.task_planning"):
        repaired = await interpret(
            SimpleNamespace(invoke=invoke_repair),
            prompt,
            {"tab": TAB_A, "apis": [], "tables": []},
            diag_context={"session": "wb_repair_diag", "turn": "wbt_repair_diag", "req": "req_repair_diag"},
        )
    assert repaired.route == "staged_data"
    assert len(seen_payloads) == 2
    assert seen_payloads[1]["previous_invalid_plan"] == bad_first
    assert "metric goal needs metric object (or use route='staged_data' with deferred_goals)" in seen_systems[1]
    assert any(
        "stage=plan_repair" in rec.message
        and "raw_route=data" in rec.message
        and "goals=3[metric,chart,docx]" in rec.message
        and "证明申请" not in rec.message
        for rec in caplog.records
    )


async def test_chart_dedup_split_api_dom_schema_data_audit_repair_and_retry_diag(caplog):
    """Regression for wb_1985ea05 & wb_ad47f039:
    1. Multi-chart goals attaching ALREADY-declared metrics collapse losslessly to 1 chart on first try.
    2. Undeclared metric on chart is STILL rejected (zero silent drop).
    3. Prompt JSON schemas split BrowserRead into ApiRead (no DOM fields) and DomRead (no API fields).
    4. BrowserRead names exact offending DOM/API fields; route='data' names forbidden navigation kind.
    5. data_audit auto-repairs transient schema slips, and double-failure preserves both diag and retry diag.
    """
    import logging
    from pydantic import ValidationError
    from jiuwenswarm.genesis_workbench.task_planning import (
        PlanningFailure,
        TaskIntent,
        _build_bind_schema,
        _build_extract_schema,
        interpret,
    )

    prompt = (
        "打开云证明工作台下的证明申请菜单，统计下证明申请的所有记录数，"
        "并且颁证部门统计、状态这两个维度统计，然后生成一份包含统计图表的word文档报告"
    )

    # 1. Exact wb_1985ea05 multi-chart structure with already-declared metrics passes on first try!
    parsed = TaskIntent.parse(prompt, {
        "route": "data",
        "full_scope": True,
        "context": ["打开云证明工作台下的证明申请菜单"],
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True, "required_headers": None}],
        "goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "dept"}},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "颁证部门统计", "kind": "chart", "metric": {"metric": "count", "group_column": "dept"}},
            {"quote": "包含统计图表", "kind": "chart", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    })
    assert parsed.route == "data"
    assert len(parsed.metrics) == 3
    assert [g.kind for g in parsed.goals].count("chart") == 1
    chart_goal = next(g for g in parsed.goals if g.kind == "chart")
    assert chart_goal.quote == "包含统计图表"
    assert chart_goal.metric is None

    # 2. Duplicate chart on staged_data collapses cleanly too.
    staged_multi_chart = TaskIntent.parse(prompt, {
        "route": "staged_data",
        "full_scope": True,
        "navigation": {"menu_path": ["云证明工作台", "证明申请"], "target_hint": "证明申请"},
        "deferred_goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric_kind": "count"},
            {"quote": "颁证部门统计", "kind": "metric", "metric_kind": "count", "group_hint": "颁证部门"},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric_kind": "count", "group_hint": "状态"},
            {"quote": "颁证部门统计", "kind": "chart"},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    })
    assert [g.kind for g in staged_multi_chart.deferred_goals].count("chart") == 1

    # 3. Extract & bind JSON schemas split BrowserRead into strict ApiRead and DomRead.
    for schema in (_build_extract_schema(), _build_bind_schema()):
        defs = schema["$defs"]
        assert "BrowserRead" not in defs
        assert "ApiRead" in defs and "DomRead" in defs
        api_props = defs["ApiRead"]["properties"]
        dom_props = defs["DomRead"]["properties"]
        assert "req_id" in api_props
        assert not ({"required_headers", "table_index", "record_layout", "frame_id", "next_target"} & set(api_props))
        assert "required_headers" in dom_props
        assert not ({"req_id", "items_path", "page_param", "scope_filters", "observed_page_ids", "retry_dataset_id"} & set(dom_props))
        mapping = schema["properties"]["sources"]["items"]["discriminator"]["mapping"]
        assert mapping["api"] == "#/$defs/ApiRead"
        assert mapping["dom"] == "#/$defs/DomRead"

    # 4. BrowserRead error names exact offending DOM fields; route='data' names forbidden navigation kind.
    with pytest.raises(ValidationError, match=r"DOM-only fields \(required_headers, table_index\)"):
        TaskIntent.parse(prompt, {
            "route": "data",
            "full_scope": True,
            "context": ["打开云证明工作台下的证明申请菜单"],
            "sources": [{
                "kind": "api",
                "tab_id": TAB_A,
                "req_id": "req_cert_list",
                "all_pages": True,
                "required_headers": ["颁证部门"],
                "table_index": 1,
            }],
            "goals": [{"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}}],
        })

    with pytest.raises(ValueError, match="route='data' forbids goal kind 'navigation'"):
        TaskIntent.parse(prompt, {
            "route": "data",
            "full_scope": True,
            "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True}],
            "goals": [
                {"quote": "打开云证明工作台下的证明申请菜单", "kind": "navigation"},
                {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
                {"quote": "包含统计图表", "kind": "chart"},
                {"quote": "word文档报告", "kind": "docx"},
            ],
        })

    # 5. data_audit now auto-repairs a transient schema slip (like wb_ad47f039 navigation goal).
    good_data = {
        "route": "data",
        "full_scope": True,
        "context": ["打开云证明工作台下的证明申请菜单"],
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True}],
        "goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "dept"}},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "包含统计图表", "kind": "chart"},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    }
    bad_audit = {
        **good_data,
        "context": [],
        "goals": [{"quote": "打开云证明工作台下的证明申请菜单", "kind": "navigation"}, *good_data["goals"]],
    }
    call_idx = {"n": 0}

    async def invoke_audit_repair(messages, max_tokens, temperature):
        call_idx["n"] += 1
        # 1: extract succeeds, 2: data_audit emits navigation goal, 3: data_audit_repair fixes it!
        reply = bad_audit if call_idx["n"] == 2 else good_data
        return SimpleNamespace(content=json.dumps(reply, ensure_ascii=False))

    ctx_apis = [{
        "tab_id": TAB_A,
        "reqId": "req_cert_list",
        "method": "GET",
        "urlPath": "/api/cert/list",
        "itemsPath": "rows",
        "sampleKeys": ["id", "dept", "status"],
    }]
    repaired_intent = await interpret(
        SimpleNamespace(invoke=invoke_audit_repair),
        prompt,
        {"tab": TAB_A, "apis": ctx_apis, "tables": []},
    )
    assert repaired_intent.route == "data"
    assert call_idx["n"] == 3

    # 6. Double failure preserves BOTH first diag and `| retry:` diag and logs stage=plan_repair_failed.
    bad_a = {
        **good_data,
        "sources": [{
            "kind": "api",
            "tab_id": TAB_A,
            "req_id": "req_cert_list",
            "all_pages": True,
            "required_headers": ["颁证部门"],
            "table_index": 1,
        }],
    }
    bad_b = {
        **good_data,
        "context": [],
        "goals": [{"quote": "打开云证明工作台下的证明申请菜单", "kind": "navigation"}, *good_data["goals"]],
    }
    fail_idx = {"n": 0}

    async def invoke_double_fail(messages, max_tokens, temperature):
        fail_idx["n"] += 1
        return SimpleNamespace(content=json.dumps(bad_a if fail_idx["n"] == 1 else bad_b, ensure_ascii=False))

    with caplog.at_level(logging.INFO, logger="jiuwenswarm.genesis_workbench.task_planning"):
        with pytest.raises(PlanningFailure) as exc_info:
            await interpret(
                SimpleNamespace(invoke=invoke_double_fail),
                prompt,
                {"tab": TAB_A, "apis": ctx_apis, "tables": []},
                diag_context={"session": "wb_df", "turn": "wbt_df", "req": "req_df"},
            )
    assert "DOM-only fields" in exc_info.value.detail
    assert "| retry:" in exc_info.value.detail
    assert "forbids goal kind 'navigation'" in exc_info.value.detail
    assert any("stage=plan_repair_failed" in rec.message and "session=wb_df" in rec.message for rec in caplog.records)


async def test_p0a_collection_timeout_short_circuits_analysis_and_surfaces_exact_reason(tmp_path, monkeypatch):
    """P0-A regression (wb_c59c43c8):
    When full-scope capture stops early with COLLECTION_TIMEOUT:
    1. execute_data short-circuits BEFORE workbench_analyze_dataset (zero wasted SQLite passes).
    2. turn.incomplete keeps code=WORKBENCH_FULL_SCOPE_UNVERIFIED while surfacing the exact
       detail_key=workbenchCollection.reason.COLLECTION_TIMEOUT and reason_code=COLLECTION_TIMEOUT.
    """
    bridge, app = _setup_runtime(tmp_path, monkeypatch)

    prompt = "统计下证明申请的所有记录数，并且颁证部门统计、状态这两个维度统计，生成word文档报告"
    data_plan = {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True}],
        "goals": [
            {"quote": "统计下证明申请的所有记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "dept"}},
            {"quote": "状态这两个维度统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "word文档报告", "kind": "docx"},
        ],
    }

    async def invoke(messages, max_tokens, temperature):
        return SimpleNamespace(content=json.dumps(data_plan, ensure_ascii=False))

    async def browser(tool: str, args: dict):
        if tool == "workbench_page_profile":
            return True, json.dumps({
                "ok": True,
                "url": ORIGIN + "/staging/proofApply",
                "title": "证明申请",
                "tables": [{"index": 1, "headers": ["颁证部门", "状态"], "row_count": 10}],
            }, ensure_ascii=False)
        if tool == "workbench_list_apis":
            return True, json.dumps({
                "ok": True,
                "seq": 5,
                "apis": [{
                    "reqId": "req_cert_list",
                    "method": "GET",
                    "urlPath": "/cert/application/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "totalCount": 399,
                    "itemCount": 10,
                    "sampleKeys": ["id", "dept", "status"],
                    "detectedPageParam": "pageNum",
                }],
            }, ensure_ascii=False)
        if tool == "workbench_capture_api":
            return True, json.dumps({
                "ok": True,
                "records": [{"id": i, "dept": "行政审批局", "status": "1"} for i in range(1, 21)],
                "pages_fetched": 2,
                "source_url": ORIGIN + "/cert/application/list",
                "coverage": {
                    "status": "partial",
                    "traversal": "interrupted",
                    "reason": "COLLECTION_TIMEOUT",
                    "captured_pages": 2,
                    "captured_rows": 20,
                    "expected_rows": 399,
                    "channel": "api_capture",
                },
            }, ensure_ascii=False)
        return True, json.dumps({"ok": True})

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = browser
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        ctx = await _bind(client, "wb_p0a_timeout")
        resp = await client.post(API + "/turn", json={
            **ctx,
            "turn_request_id": "req_p0a_1",
            "user_prompt": prompt,
            "page_snapshot": {
                "url": ORIGIN + "/staging/proofApply",
                "title": "证明申请",
            },
            "captured_apis": [{
                "reqId": "req_cert_list",
                "method": "GET",
                "urlPath": "/cert/application/list?pageNum=1&pageSize=10",
                "itemsPath": "rows",
                "totalCount": 399,
                "itemCount": 10,
                "sampleKeys": ["id", "dept", "status"],
                "detectedPageParam": "pageNum",
            }],
        })
        assert resp.status_code == 200
        events = _parse_sse_frames(resp.text)

    incomplete = [p for e, p in events if e == "turn.incomplete"]
    assert len(incomplete) == 1
    assert incomplete[0]["code"] == "WORKBENCH_FULL_SCOPE_UNVERIFIED"
    assert incomplete[0]["detail_key"] == "workbenchCollection.reason.COLLECTION_TIMEOUT"
    assert incomplete[0]["reason_code"] == "COLLECTION_TIMEOUT"
    # Analysis must be short-circuited on partial timed-out capture (0 workbench_analyze_dataset calls).
    analyzed_tools = [p for e, p in events if e == "tool.start" and p.get("tool_name") == "workbench_analyze_dataset"]
    assert analyzed_tools == []
    delivered = [p for e, p in events if e == "artifact.created"]
    assert delivered == []


async def test_p0b_all_empty_group_bounded_self_heal_and_guardrails(tmp_path, monkeypatch):
    """P0-B full HTTP end-to-end + guardrail verification:
    1. Full /turn run: initial bind picks 100%-empty `deptName` -> execute_data detects ALL_EMPTY_GROUP ->
       1-shot L2 heal (column names ONLY, zero business values / sensitive keys) -> swaps to `certDeptName` ->
       reuses ids[0] (1 browser capture only) -> rebinds observed run requirements -> passes validate_receipt
       & finish_data -> emits turn.done with Word artifact and healed recipe_candidate!
    2. rebind_empty_group_dimensions rejects hallucinated, sensitive, and colliding columns.
    """
    from unittest.mock import AsyncMock
    from jiuwenswarm.genesis_workbench.task_planning import rebind_empty_group_dimensions

    bridge, app = _setup_runtime(tmp_path, monkeypatch)
    prompt = "统计全部记录数，按颁证部门统计、按状态统计，生成word报告"
    initial_plan = {
        "route": "data",
        "full_scope": True,
        "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_cert_list", "all_pages": True}],
        "goals": [
            {"quote": "统计全部记录数", "kind": "metric", "metric": {"metric": "count"}},
            {"quote": "按颁证部门统计", "kind": "metric", "metric": {"metric": "count", "group_column": "deptName"}},
            {"quote": "按状态统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "生成word报告", "kind": "docx"},
        ],
    }

    heal_payloads: list[str] = []

    async def invoke(messages, max_tokens, temperature):
        sys_msg = messages[0]["content"]
        if "failed_group_metrics" in sys_msg:
            heal_payloads.append(messages[1]["content"])
            return SimpleNamespace(content=json.dumps({"replacements": {"deptName": "certDeptName"}}, ensure_ascii=False))
        return SimpleNamespace(content=json.dumps(initial_plan, ensure_ascii=False))

    capture_calls = {"n": 0}

    async def browser(tool: str, args: dict):
        if tool == "workbench_page_profile":
            return True, json.dumps({
                "ok": True,
                "url": ORIGIN + "/staging/proofApply",
                "title": "证明申请",
                "tables": [{"index": 1, "headers": ["颁证部门", "状态"], "row_count": 3}],
            }, ensure_ascii=False)
        if tool == "workbench_list_apis":
            return True, json.dumps({
                "ok": True,
                "seq": 5,
                "apis": [{
                    "reqId": "req_cert_list",
                    "method": "GET",
                    "urlPath": "/cert/list?pageNum=1&pageSize=10",
                    "itemsPath": "rows",
                    "totalCount": 3,
                    "itemCount": 3,
                    "sampleKeys": ["id", "deptName", "certDeptName", "status"],
                    "detectedPageParam": "pageNum",
                    "tableAlignment": {"columns": [{"header": "颁证部门", "field": "deptName", "match": "partition_match"}]},
                }],
            }, ensure_ascii=False)
        if tool == "workbench_capture_api":
            capture_calls["n"] += 1
            return True, json.dumps({
                "ok": True,
                "records": [
                    {"id": "1", "deptName": None, "certDeptName": "行政审批局", "status": "已办结", "secretToken": "tok"},
                    {"id": "2", "deptName": "", "certDeptName": "行政审批局", "status": "办理中", "secretToken": "tok"},
                    {"id": "3", "deptName": "   ", "certDeptName": "自然资源局", "status": "已办结", "secretToken": "tok"},
                ],
                "pages_fetched": 1,
                "source_url": ORIGIN + "/cert/list",
                "coverage": {
                    "status": "unknown",
                    "traversal": "exhausted",
                    "captured_pages": 1,
                    "captured_rows": 3,
                    "expected_rows": 3,
                    "channel": "api_capture",
                },
            }, ensure_ascii=False)
        return True, json.dumps({"ok": True})

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=invoke)
        collector.browser_snapshot_available = True
        collector.read_registered_browser = browser
        return SimpleNamespace()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        ctx = await _bind(client, "wb_p0b_heal_e2e")
        resp = await client.post(API + "/turn", json={
            **ctx,
            "turn_request_id": "req_p0b_1",
            "user_prompt": prompt,
            "page_snapshot": {"url": ORIGIN + "/staging/proofApply", "title": "证明申请"},
            "captured_apis": [{
                "reqId": "req_cert_list",
                "method": "GET",
                "urlPath": "/cert/list?pageNum=1&pageSize=10",
                "itemsPath": "rows",
                "totalCount": 3,
                "itemCount": 3,
                "sampleKeys": ["id", "deptName", "certDeptName", "status"],
                "detectedPageParam": "pageNum",
                "tableAlignment": {"columns": [{"header": "颁证部门", "field": "deptName", "match": "partition_match"}]},
            }],
        })
        assert resp.status_code == 200
        events = _parse_sse_frames(resp.text)

    assert capture_calls["n"] == 1  # Never re-fetches pages from browser!
    assert len(heal_payloads) == 1
    assert "行政审批局" not in heal_payloads[0]  # Zero raw business values leaked to LLM!
    assert "secretToken" not in heal_payloads[0]  # Sensitive column names filtered!
    done_events = [p for e, p in events if e == "turn.done"]
    assert len(done_events) == 1, f"Expected turn.done after P0-B heal, got events={[e for e, _ in events]}"
    artifacts = [p for e, p in events if e == "ui.artifact"]
    assert len(artifacts) == 1
    assert artifacts[0]["filename"].endswith(".docx")
    # Recipe candidate emitted at turn.done must record the HEALED column `certDeptName`, not broken `deptName`.
    recipe_cand = done_events[0].get("recipe_candidate")
    assert isinstance(recipe_cand, dict)
    assert any(m.get("group_column") == "certDeptName" for m in recipe_cand.get("metrics", []))
    assert not any(m.get("group_column") == "deptName" for m in recipe_cand.get("metrics", []))
    assert recipe_cand.get("field_labels", {}).get("certDeptName") == "颁证部门"

    # Guardrail test: reject hallucinated, sensitive, and colliding columns.
    bad_model = SimpleNamespace(invoke=AsyncMock(return_value=SimpleNamespace(content=json.dumps({
        "replacements": {
            "emptyA": "not_in_dataset",
            "emptyB": "userPassword",
            "emptyC": "status",  # collides with existing_group_columns
        },
    }))))
    rejected = await rebind_empty_group_dimensions(
        bad_model,
        prompt,
        failed_metrics=[
            {"group_column": "emptyA", "label": "A", "metric": "count"},
            {"group_column": "emptyB", "label": "B", "metric": "count"},
            {"group_column": "emptyC", "label": "C", "metric": "count"},
        ],
        populated_columns=["certDeptName", "status"],
        empty_columns=["emptyA", "emptyB", "emptyC"],
        existing_group_columns={"emptyA", "emptyB", "emptyC", "status"},
    )
    assert rejected == {}


async def test_p1_bounded_readonly_navigation_self_heal_and_safety_boundaries(tmp_path):
    """P1:
    1. Leaf menu typo repairs once using visible available_menus without re-clicking expanded parent.
    2. Parent menu typo repairs once and preserves remaining child menu path.
    3. Safety boundaries: NEVER triggers on unsafe_effect=True, AMBIGUOUS_MENU_TARGET, hallucinated/unsafe
       LLM menu labels, or when planner_model is None (ObservedRecipe deterministic fast-path).
    """
    from unittest.mock import AsyncMock
    from jiuwenswarm.genesis_workbench.runtime_bridge import _run_guided_navigation
    from jiuwenswarm.genesis_workbench.task_planning import NavigationTarget
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector

    async def _allow():
        return None

    def _make_collector(browser_fn):
        return WorkbenchTurnEventCollector(
            session_dir=tmp_path,
            app_id="app_cert",
            app_name="政务数据协同平台",
            allowed_origins=["https://app.example.test"],
            exec_mode="guided_auto",
            read_registered_browser=browser_fn,
            read_targets={"app_cert": ["https://app.example.test"]},
            context_tab_id=TAB_A,
            read_target_tabs={TAB_A: "app_cert"},
            check_runtime_access=_allow,
            runtime_permissions=frozenset({"navigate", "read_api_data", "inspect_page"}),
        )

    # 1. Leaf typo repair: ["云证明工作台", "证明申请统计"] -> ["云证明工作台", "证明申请"] (parent NOT re-clicked!)
    leaf_clicks: list[tuple[str, str]] = []

    async def leaf_browser(tool: str, args: dict):
        if tool == "workbench_list_apis":
            return True, json.dumps({"ok": True, "seq": 1, "apis": []})
        if tool == "workbench_list_visible_links":
            return True, json.dumps({"ok": True, "links": []})
        if tool == "workbench_navigate_menu":
            label = args.get("label", "")
            leaf_clicks.append((label, args.get("expected_parent", "")))
            if label == "云证明工作台":
                return True, json.dumps({"ok": True, "nav_start_seq": 2, "url": "https://app.example.test/index"})
            if label == "证明申请统计":
                return True, json.dumps({
                    "ok": False,
                    "error": "NOT_A_NAVIGATION_MENU",
                    "available_menus": ["首页", "云证明工作台", "证明申请", "删除记录"],
                })
            if label == "证明申请":
                return True, json.dumps({"ok": True, "nav_start_seq": 3, "url": "https://app.example.test/staging/proofApply"})
        return True, json.dumps({"ok": True})

    leaf_model = SimpleNamespace(invoke=AsyncMock(return_value=SimpleNamespace(
        content=json.dumps({"matched_menu": "证明申请", "replaces_entire_remaining": True}, ensure_ascii=False),
    )))
    ok, reason, meta = await _run_guided_navigation(
        _make_collector(leaf_browser),
        NavigationTarget(menu_path=["云证明工作台", "证明申请统计"], target_hint="证明申请统计"),
        planner_model=leaf_model,
        prompt="打开云证明工作台下的证明申请统计",
    )
    assert ok is True
    assert reason == ""
    assert leaf_clicks == [
        ("云证明工作台", ""),
        ("证明申请统计", "云证明工作台"),
        ("证明申请", "云证明工作台"),
    ]
    assert meta["resolved_menu_path"] == ["云证明工作台", "证明申请"]
    assert leaf_model.invoke.await_count == 1

    # 2. Parent typo repair: ["证明工作台", "证明申请"] -> ["云证明工作台", "证明申请"]
    parent_clicks: list[str] = []

    async def parent_browser(tool: str, args: dict):
        if tool == "workbench_list_apis":
            return True, json.dumps({"ok": True, "seq": 1, "apis": []})
        if tool == "workbench_list_visible_links":
            return True, json.dumps({"ok": True, "links": []})
        if tool == "workbench_navigate_menu":
            label = args.get("label", "")
            parent_clicks.append(label)
            if label == "证明工作台":
                return True, json.dumps({
                    "ok": False,
                    "error": "NOT_A_NAVIGATION_MENU",
                    "available_menus": ["首页", "云证明工作台"],
                })
            return True, json.dumps({"ok": True, "nav_start_seq": 4, "url": "https://app.example.test/staging/proofApply"})
        return True, json.dumps({"ok": True})

    parent_model = SimpleNamespace(invoke=AsyncMock(return_value=SimpleNamespace(
        content=json.dumps({"matched_menu": "云证明工作台", "replaces_entire_remaining": False}, ensure_ascii=False),
    )))
    ok2, _, meta2 = await _run_guided_navigation(
        _make_collector(parent_browser),
        NavigationTarget(menu_path=["证明工作台", "证明申请"], target_hint="证明申请"),
        planner_model=parent_model,
        prompt="打开证明工作台下的证明申请",
    )
    assert ok2 is True
    assert parent_clicks == ["证明工作台", "云证明工作台", "证明申请"]
    assert meta2["resolved_menu_path"] == ["云证明工作台", "证明申请"]

    # 3. Safety boundary: unsafe_effect=True MUST NEVER call planner_model and MUST record pending_operations.
    async def unsafe_browser(tool: str, args: dict):
        if tool == "workbench_list_apis":
            return True, json.dumps({"ok": True, "seq": 1, "apis": []})
        if tool == "workbench_list_visible_links":
            return True, json.dumps({"ok": True, "links": []})
        if tool == "workbench_navigate_menu":
            return True, json.dumps({
                "ok": False,
                "error": "UNSAFE_WRITE_REQUEST_DETECTED",
                "unsafe_effect": True,
                "available_menus": ["首页", "证明申请"],
            })
        return True, json.dumps({"ok": True})

    never_called_model = SimpleNamespace(invoke=AsyncMock())
    unsafe_collector = _make_collector(unsafe_browser)
    ok3, reason3, _ = await _run_guided_navigation(
        unsafe_collector,
        NavigationTarget(menu_path=["证明申请"], target_hint="证明申请"),
        planner_model=never_called_model,
        prompt="打开证明申请",
    )
    assert ok3 is False
    assert reason3 == "navigationBlocked"
    assert never_called_model.invoke.await_count == 0
    assert len(unsafe_collector.evidence.pending_operations) == 1

    # 4. Safety boundary: hallucinated or unsafe label from LLM is strictly rejected (0 extra clicks).
    hallucinate_clicks: list[str] = []

    async def miss_browser(tool: str, args: dict):
        if tool == "workbench_list_apis":
            return True, json.dumps({"ok": True, "seq": 1, "apis": []})
        if tool == "workbench_list_visible_links":
            return True, json.dumps({"ok": True, "links": []})
        if tool == "workbench_navigate_menu":
            hallucinate_clicks.append(args.get("label", ""))
            return True, json.dumps({
                "ok": False,
                "error": "NOT_A_NAVIGATION_MENU",
                "available_menus": ["首页", "证明申请", "删除记录"],
            })
        return True, json.dumps({"ok": True})

    bad_nav_model = SimpleNamespace(invoke=AsyncMock(return_value=SimpleNamespace(
        content=json.dumps({"matched_menu": "删除记录", "replaces_entire_remaining": True}, ensure_ascii=False),
    )))
    ok4, reason4, _ = await _run_guided_navigation(
        _make_collector(miss_browser),
        NavigationTarget(menu_path=["证明申请统计"], target_hint="证明申请统计"),
        planner_model=bad_nav_model,
        prompt="打开证明申请统计",
    )
    assert ok4 is False
    assert reason4 == "navigationBlocked"
    assert hallucinate_clicks == ["证明申请统计"]  # Rejected unsafe label -> never clicked!
