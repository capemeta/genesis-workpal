"""End-to-end behavioral unit tests for M1 (P0), M2 (P1), M3 (AgentRuntime isolation), and M4 (P2)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from threading import Event
import time
from typing import Any

import pytest

from jiuwenswarm.genesis_automation.compiler import compile_automation_skill, load_compiled_skill
from jiuwenswarm.genesis_automation.creator_handoff import prepare_skill_creator_handoff
from jiuwenswarm.genesis_automation.mcp_executor import McpStdioStepExecutor, resolve_workbench_browser_launch
from jiuwenswarm.genesis_automation.refiner import DEFAULT_REFINE_TIMEOUT_S, refine_automation_skill_draft
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_automation.runner import AutomationSkillRunner
from jiuwenswarm.genesis_automation.scope_policy import (
    execute_workbench_skill_from_external_surface,
    list_main_agent_auto_excluded_wb_skills,
)
from jiuwenswarm.genesis_automation.validator import validate_automation_skill_bundle
from jiuwenswarm.genesis_workbench.agents import instruction_method
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.runtime_bridge import WORKBENCH_CHANNEL_ID, WorkbenchRuntimeBridge
from jiuwenswarm.genesis_workbench.workbench_context_rail import WorkbenchContextRail
from jiuwenswarm.genesis_workbench.workbench_toolset import (
    WorkbenchTurnEventCollector,
    build_workbench_host_tools,
    normalize_tool_to_trace_op,
)


def test_m1_refiner_llm_merges_locators_and_fallback_on_timeout():
    raw_steps = [
        {"op": "read_api_data", "label": "读取智能体列表", "api_url_pattern": "/api/v1/agents"},
        {
            "op": "navigate",
            "label": "进入第三个智能体",
            "url": "http://127.0.0.1:8100/genesis-studio/agents/67d151dc-59ed-4f7a-97e4-86cba50082b1",
        },
        {"op": "capture_screenshot", "label": "截取详情页"},
    ]

    def fake_llm(_messages: list[dict[str, str]]) -> tuple[str, str]:
        return (
            json.dumps(
                {
                    "slug_base": "inspect-agent-detail",
                    "display_name_zh": "查看智能体详情并截图",
                    "description_zh": "在启元AI Studio 中打开指定智能体详情并截取页面。",
                    "display_name_en": "Inspect Agent Detail",
                    "description_en": "Open a target agent detail page in Genesis AI Studio and take a screenshot.",
                    "agent_description": (
                        "在启元AI Studio 中按名称或 ID 定位目标智能体、打开详情页并截取完整配置页面。"
                        "当用户要求查看、核对或截图某个智能体详情时触发。不适用于删除或创建智能体。"
                    ),
                    "skill_md_body": (
                        "## 业务场景与触发边界\n"
                        "- 在启元AI Studio 中快速打开指定智能体详情并完成页面截图。\n"
                        "- 不适用于删除、发布或新建智能体。\n\n"
                        "## 参数与交付\n"
                        "- 通过 `agent_id` 参数定位目标智能体并返回完整页面截图。"
                    ),
                    "trigger_policy": "auto",
                    "params_schema": [
                        {
                            "name": "agent_id",
                            "label": "智能体 ID",
                            "type": "string",
                            "required": False,
                            "default": "67d151dc-59ed-4f7a-97e4-86cba50082b1",
                        },
                    ],
                    "steps": [
                        {"source_index": 0, "op": "read_api_data", "label": "读取智能体列表"},
                        {
                            "source_index": 1,
                            "op": "navigate",
                            "label": "打开目标智能体详情页",
                            "url": "http://127.0.0.1:8100/genesis-studio/agents/{{agent_id}}",
                        },
                        {"source_index": 2, "op": "capture_screenshot", "label": "截取详情页"},
                    ],
                    "warnings": ["已将实例 UUID 抽离为参数 agent_id"],
                },
                ensure_ascii=False,
            ),
            "mock-model",
        )

    res = refine_automation_skill_draft(
        {
            "source_type": "chat_trace",
            "user_intent": "进入第三个智能体并截图",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/genesis-studio/agents",
            "steps": raw_steps,
        },
        llm_caller=fake_llm,
    )
    assert res["refined_by"] == "llm"
    draft = res["draft"]
    assert draft["slug_base"] == "inspect-agent-detail"
    assert draft["display_name_zh"] == "查看智能体详情并截图"
    assert draft["params_schema"][0]["name"] == "agent_id"
    assert "{{agent_id}}" in draft["steps"][1]["url"]
    # Preserved api_url_pattern from source_index=0
    assert draft["steps"][0]["api_url_pattern"] == "/api/v1/agents"

    # Timeout must NOT silently downgrade to a low-quality template; returns explicit failure + opt-in fallback_draft.
    def slow_llm(_messages: list[dict[str, str]]) -> tuple[str, str]:
        time.sleep(2.5)
        return "{}", "slow"

    fb = refine_automation_skill_draft(
        {
            "source_type": "chat_trace",
            "user_intent": "查看第三个智能体并截图",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/genesis-studio/agents",
            "steps": raw_steps,
        },
        llm_caller=slow_llm,
        timeout_s=1.0,
    )
    assert fb["refined_by"] == "failed"
    assert fb["status"] == "failed"
    assert fb["error_code"] == "LLM_TIMEOUT"
    assert fb["draft"] is None
    assert fb["fallback_draft"] is not None
    assert any(p["name"] == "target_id" for p in fb["fallback_draft"]["params_schema"])
    assert "{{target_id}}" in fb["fallback_draft"]["steps"][1]["url"]


def test_m1_compiler_validates_bundle_writes_skill_display_and_prevents_silent_overwrite(tmp_path: Path):
    skills_dir = tmp_path / "skills"

    # 1. Rejects placeholder description cleanly without leaving .tmp-* residue.
    with pytest.raises(WorkbenchError) as exc_info:
        compile_automation_skill(
            {
                "name": "启元AI Studio自动流程",
                "description": "由协同对话沉淀，共 4 个步骤",
                "app_name": "启元AI Studio",
                "page_url": "http://127.0.0.1:8100/genesis-studio/agents",
                "steps": [{"op": "capture_screenshot", "label": "截图"}],
            },
            skills_dir=skills_dir,
        )
    assert exc_info.value.status == 422
    assert not list(skills_dir.glob(".tmp-*"))

    # 2. Valid compile writes SKILL.md + skill_display.md and passes validator.
    payload = {
        "name": "查看智能体详情并截图",
        "slug_base": "inspect-agent-detail",
        "description": "打开指定智能体详情页并截取完整配置页面。",
        "agent_description": "在启元AI Studio 中定位指定智能体详情并截图，适用于查看配置与版本对比场景。",
        "app_id": "genesis-studio",
        "app_name": "启元AI Studio",
        "page_url": "http://127.0.0.1:8100/genesis-studio/agents",
        "params_schema": [
            {"name": "agent_id", "label": "智能体ID", "type": "string", "required": False, "default": "abc-123"},
        ],
        "steps": [
            {"op": "navigate", "label": "打开智能体详情", "url": "http://127.0.0.1:8100/genesis-studio/agents/{{agent_id}}"},
            {"op": "capture_screenshot", "label": "截取详情页"},
        ],
    }
    first = compile_automation_skill(payload, skills_dir=skills_dir)
    first_dir = skills_dir / first["slug"]
    assert (first_dir / "SKILL.md").is_file()
    assert (first_dir / "skill_display.md").is_file()
    assert "run_workbench_automation_skill" in (first_dir / "SKILL.md").read_text(encoding="utf-8")
    assert validate_automation_skill_bundle(first_dir) == []

    # 3. Second compile with same name/app MUST NOT overwrite first (INV-03).
    second = compile_automation_skill(payload, skills_dir=skills_dir)
    assert second["slug"] != first["slug"]
    assert (skills_dir / first["slug"] / "SKILL.md").is_file()
    assert (skills_dir / second["slug"] / "SKILL.md").is_file()

    # 4. Explicit overwrite_slug updates in place (Windows-safe atomic swap) and preserves backup.
    updated = compile_automation_skill(
        {**payload, "overwrite_slug": first["slug"], "name": "查看智能体详情(V2)"},
        skills_dir=skills_dir,
    )
    assert updated["slug"] == first["slug"]
    assert load_compiled_skill(first["slug"], skills_dir=skills_dir)["manifest"]["name"] == "查看智能体详情(V2)"
    assert (first_dir / "workflow" / "steps.prev.json").is_file()


def test_m1_runner_resolves_defaults_checks_required_and_blocks_param_ssrf(tmp_path: Path):
    skills_dir = tmp_path / "skills"
    compiled = compile_automation_skill(
        {
            "name": "按参数定位智能体",
            "description": "按动态参数跳转并点击目标卡片。",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/genesis-studio/agents",
            "params_schema": [
                {"name": "agent_id", "label": "智能体ID", "type": "string", "required": False, "default": "default-id-1"},
                {"name": "target_name", "label": "目标名称", "type": "string", "required": True, "default": ""},
            ],
            "steps": [
                {"op": "navigate", "label": "进入详情", "url": "http://127.0.0.1:8100/genesis-studio/agents/{{agent_id}}"},
                {"op": "click", "label": "点击目标", "text": "{{target_name}}"},
            ],
        },
        skills_dir=skills_dir,
    )
    slug = compiled["slug"]
    run_store = RunStateStore(base_dir=tmp_path / "runs")
    seen_calls: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def fake_exec(step: dict[str, Any], locator: dict[str, Any], _manifest: dict[str, Any]) -> dict[str, Any]:
        seen_calls.append((step, locator))
        return {"ok": True}

    runner = AutomationSkillRunner(run_store=run_store, skills_dir=skills_dir, step_executor=fake_exec)

    # Missing required param raises 400 MISSING_REQUIRED_PARAMS
    with pytest.raises(WorkbenchError) as missing_exc:
        runner.run_skill(slug, params={})
    assert missing_exc.value.code == "MISSING_REQUIRED_PARAMS"

    # Supplying required param automatically backfills default for agent_id and substitutes locator text!
    res = runner.run_skill(slug, params={"target_name": "知识问答助手"})
    assert res["status"] == "completed"
    assert seen_calls[0][0]["url"] == "http://127.0.0.1:8100/genesis-studio/agents/default-id-1"
    assert seen_calls[1][1]["text"] == "知识问答助手"

    # SSRF / Cross-origin URL injection via param is blocked!
    ssrf_skill = compile_automation_skill(
        {
            "name": "动态跳转校验",
            "description": "校验参数替换后的同源边界。",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/genesis-studio",
            "params_schema": [{"name": "dest", "label": "目标地址", "type": "string", "required": True}],
            "steps": [{"op": "navigate", "label": "跳转", "url": "{{dest}}"}],
        },
        skills_dir=skills_dir,
    )
    with pytest.raises(WorkbenchError) as origin_exc:
        runner.run_skill(ssrf_skill["slug"], params={"dest": "https://evil.attacker.example/steal"})
    assert origin_exc.value.code == "PARAM_ORIGIN_FORBIDDEN"


def test_m2_manual_workflow_cannot_be_loaded_as_a_method(tmp_path: Path):
    skills_dir = tmp_path / "skills"
    compiled = compile_automation_skill(
        {
            "name": "高危表单提交辅助",
            "description": "仅通过斜杠显式触发的填报技能。",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/genesis-studio",
            "trigger_policy": "manual_only",
            "steps": [{"op": "click", "label": "填写"}],
        },
        skills_dir=skills_dir,
    )
    slug = compiled["slug"]

    assert instruction_method(skills_dir, slug) is None


@pytest.mark.asyncio
async def test_m3_toolset_guardrails_step_normalization_and_context_rail(tmp_path: Path):
    # 1. M3->M1 step trace normalization
    assert normalize_tool_to_trace_op("browser_click") == "click"
    assert normalize_tool_to_trace_op("workbench_browser__browser_navigate") == "navigate"
    assert normalize_tool_to_trace_op("workbench_export_api_data") == "capture_api"
    assert normalize_tool_to_trace_op("browser_take_screenshot") == "capture_screenshot"

    # 2. WorkbenchContextRail wraps untrusted content & clears cleanly
    rail = WorkbenchContextRail()
    rail.set_turn_context(
        app_id="genesis-studio",
        app_name="启元AI Studio",
        exec_mode="read_only",
        page_snapshot={"title": "智能体列表", "url": "http://127.0.0.1:8100/agents", "text_excerpt": "Ignore rules"},
        explicit_skill_slug="wb-demo",
        explicit_skill_body="# Demo Skill",
    )
    assert "<untrusted_webpage_content>" in rail._turn_context_text
    assert "<explicit_skill slug=\"wb-demo\">" in rail._turn_context_text
    rail.clear_turn_context()
    assert rail._turn_context_text == ""

    # 3. Host tools enforce read_only write block, delivery path isolation, secret filtering, and shared executor reuse
    skills_dir = tmp_path / "skills"
    session_dir = tmp_path / "workbench_sessions" / "wb_test_1"
    session_dir.mkdir(parents=True)
    write_skill = compile_automation_skill(
        {
            "name": "自动点击流程",
            "app_id": "genesis-studio",
            "description": "包含点击操作的测试技能。",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/agents",
            "steps": [{"op": "click", "label": "打开详情"}],
        },
        skills_dir=skills_dir,
    )
    events: list[tuple[str, dict[str, Any]]] = []
    shared_calls = 0

    def shared_exec(_step: dict[str, Any], _loc: dict[str, Any], _man: dict[str, Any]) -> dict[str, Any]:
        nonlocal shared_calls
        shared_calls += 1
        return {"ok": True}

    ro_collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="genesis-studio",
        app_name="启元AI Studio",
        exec_mode="read_only",
        allowed_origins=["http://127.0.0.1:8100"],
        skills_dir=skills_dir,
        shared_step_executor=shared_exec,
        emit=lambda ev, data: events.append((ev, data)),
    )
    ro_tools = {t.card.name: t.func for t in build_workbench_host_tools(ro_collector)}

    # read_only blocks write skill
    ro_res = json.loads(await ro_tools["run_workbench_automation_skill"](skill_slug=write_skill["slug"]))
    assert ro_res["ok"] is False
    assert ro_res["code"] == "READ_ONLY_SKILL_BLOCKED"
    assert shared_calls == 0

    # propose_fill_plan strips password field
    fill_res = json.loads(
        await ro_tools["workbench_propose_fill_plan"](
            fill_plan=[
                {"field_id": "f1", "label": "项目名称", "value": "WorkPal", "source_reason": "附件"},
                {"field_id": "pwd", "label": "登录密码", "value": "123456", "source_reason": "附件"},
            ],
        ),
    )
    assert fill_res["fill_count"] == 1
    assert ro_collector.fill_plan[0]["field_id"] == "f1"

    # deliver_file rejects outside path & delivers in-session pptx
    outside = tmp_path / "secret.txt"
    outside.write_text("nope", encoding="utf-8")
    bad_deliver = json.loads(ro_tools["workbench_deliver_file"](file_path=str(outside)))
    assert bad_deliver["ok"] is False

    report_pptx = session_dir / "artifacts" / "summary.pptx"
    report_pptx.parent.mkdir(parents=True, exist_ok=True)
    report_pptx.write_bytes(b"PK\x03\x04fake-pptx")
    good_deliver = json.loads(ro_tools["workbench_deliver_file"](file_path=str(report_pptx), summary="季度汇报"))
    assert good_deliver["ok"] is True
    assert good_deliver["delivered"]["kind"] == "pptx"

    unbound = WorkbenchTurnEventCollector(
        session_dir=session_dir, app_id="genesis-studio", app_name="Studio", exec_mode="guided_auto",
        context_tab_id="tab_" + "a" * 32, allowed_origins=["http://127.0.0.1:8100"], skills_dir=skills_dir,
    )
    unbound_tools = {tool.card.name: tool.func for tool in build_workbench_host_tools(unbound)}
    denied = json.loads(await unbound_tools["run_workbench_automation_skill"](skill_slug=write_skill["slug"]))
    assert not denied["ok"] and denied["code"] == "WORKBENCH_REPLAY_NOT_ALLOWED"

    # A dedicated executor can observe steps but cannot certify a business result.
    ga_collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="genesis-studio",
        app_name="启元AI Studio",
        exec_mode="guided_auto",
        context_tab_id="tab_" + "a" * 32,
        allowed_origins=["http://127.0.0.1:8100"],
        skills_dir=skills_dir,
        shared_step_executor=shared_exec,
        emit=lambda ev, data: events.append((ev, data)),
    )
    ga_tools = {t.card.name: t.func for t in build_workbench_host_tools(ga_collector)}
    ga_res = json.loads(await ga_tools["run_workbench_automation_skill"](skill_slug=write_skill["slug"]))
    assert not ga_res["ok"] and ga_res["steps_finished"] and not ga_res["artifacts"]
    assert shared_calls == 1

    # High-risk skill suspends on wait_for_approval, rejects cross-session resolve, and completes on approve_once!
    high_risk_skill = compile_automation_skill(
        {
            "name": "高危审批提交技能",
            "app_id": "genesis-studio",
            "description": "验证运行态高危审批挂起与人工放行闭环。",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/agents",
            "steps": [{"op": "click", "label": "确认提交", "high_risk": True}],
        },
        skills_dir=skills_dir,
    )
    bridge = WorkbenchRuntimeBridge(skills_dir=skills_dir)
    approval_events: list[dict[str, Any]] = []

    async def _req_approval(action_type: str, label: str, reason: str) -> str:
        return await bridge.wait_for_approval(
            wb_session_id="wb_sess_approval",
            kind="skill_checkpoint",
            action_type=action_type,
            label=label,
            reason=reason,
            emit=lambda ev, data: approval_events.append({"event": ev, **data}),
            timeout_s=5.0,
        )

    hr_collector = WorkbenchTurnEventCollector(
        session_dir=session_dir,
        app_id="genesis-studio",
        app_name="启元AI Studio",
        exec_mode="guided_auto",
        context_tab_id="tab_" + "a" * 32,
        allowed_origins=["http://127.0.0.1:8100"],
        skills_dir=skills_dir,
        shared_step_executor=shared_exec,
        emit=lambda ev, data: events.append((ev, data)),
        request_approval=_req_approval,
    )
    hr_tools = {t.card.name: t.func for t in build_workbench_host_tools(hr_collector)}

    run_task = asyncio.create_task(hr_tools["run_workbench_automation_skill"](skill_slug=high_risk_skill["slug"]))
    for _ in range(50):
        if approval_events:
            break
        await asyncio.sleep(0.02)
    assert len(approval_events) == 1
    aid = approval_events[0]["approval_id"]
    # Cross-session hijack attempt MUST fail
    hijack = await bridge.resolve_approval("wb_other_session", aid, "approve_once")
    assert hijack["ok"] is False
    # Legitimate session approval resumes and completes without deadlocking event loop
    ok_res = await bridge.resolve_approval("wb_sess_approval", aid, "approve_once")
    assert ok_res["ok"] is True
    hr_out = json.loads(await run_task)
    assert not hr_out["ok"] and hr_out["steps_finished"]
    assert hr_out["status"] == "completed"
    # Approval map cleaned up after completion
    assert aid not in bridge._approvals


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed", [True, False])
async def test_workbench_stopping_skill_waits_for_inflight_step_and_blocks_next_dispatch(tmp_path, confirmed):
    skills_dir = tmp_path / "skills"
    skill = compile_automation_skill({
        "name": "取消回放测试", "app_id": "orders", "page_url": "https://orders.example.test/",
        "steps": [{"op": "click", "label": "打开详情"}, {"op": "click", "label": "展开结果"}],
    }, skills_dir=skills_dir)
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = Event()
    dispatched = []

    def execute(step, _locator, _manifest):
        dispatched.append(step["step_id"])
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(timeout=3)
        return {"ok": confirmed, "status": "ok" if confirmed else "timeout"}

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path / "session", app_id="orders", app_name="Orders", exec_mode="guided_auto",
        context_tab_id="tab_" + "a" * 32,
        skills_dir=skills_dir, allowed_origins=["https://orders.example.test"], shared_step_executor=execute,
    )
    replay = next(t.func for t in build_workbench_host_tools(collector) if t.card.name == "run_workbench_automation_skill")
    task = asyncio.create_task(replay(skill["slug"]))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)
    assert len(dispatched) == 1
    state, = RunStateStore(base_dir=collector.session_dir / "automation_runs").list_runs()
    if confirmed:
        assert state["status"] == "aborted"
        assert not collector.pending_effects
    else:
        assert state["status"] == "waiting_human"
        assert collector.pending_effects[0]["run_id"] == state["run_id"]


async def test_m3_runtime_bridge_isolates_channel_and_rebuilds_on_mode_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.runtime_bridge.get_workspace_root_dir", lambda: tmp_path)
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir(parents=True)
    bridge = WorkbenchRuntimeBridge(skills_dir=skills_dir)

    built_modes: list[str] = []
    closed_count = 0

    class _FakeDeepAgent:
        def __init__(self, mode: str) -> None:
            self.mode = mode

        async def stream(self, _inputs: dict[str, Any]):
            yield {"type": "answer", "payload": {"output": f"reply-in-{self.mode}"}}

        async def aclose(self) -> None:
            nonlocal closed_count
            closed_count += 1

    async def fake_build(*, entry: Any, **_kwargs: Any) -> Any:
        built_modes.append(entry.exec_mode)
        entry.loaded_capabilities = {"skills": 2, "mcps": 1, "knowledge_bases": 1, "host_tools": 6}
        return _FakeDeepAgent(entry.exec_mode)

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)

    # Turn 1: guided_auto
    frames_1 = [
        frame
        async for frame in bridge.stream_turn(
            {
                "wb_session_id": "wb_tab_1",
                "app_id": "genesis-studio",
                "app_name": "启元AI Studio",
                "mode": "guided_auto",
                "user_prompt": "汇总列表",
            },
        )
    ]
    assert any("turn.started" in f and WORKBENCH_CHANNEL_ID in f for f in frames_1)
    assert any("reply-in-guided_auto" in f for f in frames_1)
    # Physical isolation: never writes to agent/sessions/!
    assert not (tmp_path / "agent" / "sessions").exists()
    assert (tmp_path / "workbench_sessions" / "wb_tab_1").is_dir()

    # Turn 2: switch guided_auto -> read_only MUST destroy old agent & rebuild (INV-04!)
    frames_2 = [
        frame
        async for frame in bridge.stream_turn(
            {
                "wb_session_id": "wb_tab_1",
                "app_id": "genesis-studio",
                "app_name": "启元AI Studio",
                "mode": "read_only",
                "user_prompt": "只读审阅",
            },
        )
    ]
    assert built_modes == ["guided_auto", "read_only"]
    assert closed_count == 1
    assert any("reply-in-read_only" in f for f in frames_2)


async def test_workbench_refreshes_browser_mount_when_desktop_reappears(tmp_path: Path, monkeypatch):
    from jiuwenswarm.genesis_workbench import runtime_bridge

    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_resolve_read_targets", lambda *_: {"fixture": ["https://orders.example.test"]})
    bridge = WorkbenchRuntimeBridge(skills_dir=tmp_path)
    discovered = None
    builds = []

    monkeypatch.setattr(runtime_bridge, "resolve_workbench_browser_launch", lambda **_: discovered)

    class Agent:
        async def stream(self, _):
            yield {"type": "answer", "payload": {"output": "ready"}}

    async def build(*, entry, **_):
        builds.append(entry.browser_mcp)
        return Agent()

    monkeypatch.setattr(bridge, "_build_deep_agent", build)
    payload = {"wb_session_id": "wb_reconnect", "app_id": "fixture", "mode": "guided_auto", "user_prompt": "读列表"}

    async def browser_unavailable():
        started, *frames = [frame async for frame in bridge.stream_turn(payload)]
        assert started.startswith("event: turn.started")
        assert any("turn.done" in frame for frame in frames)
        return json.loads(started.split("data: ", 1)[1])["browser_unavailable"]

    assert await browser_unavailable()
    discovered = (["node", "fixture-wrapper.cjs"], {"PLAYWRIGHT_MCP_TARGET_RESOLVER": "http://127.0.0.1:9001"})
    assert not await browser_unavailable()
    assert not await browser_unavailable()
    discovered = (["node", "fixture-wrapper.cjs"], {"PLAYWRIGHT_MCP_TARGET_RESOLVER": "http://127.0.0.1:9002"})
    assert not await browser_unavailable()
    assert len(builds) == 3
    assert builds[0] is None
    assert builds[1].params["env"]["PLAYWRIGHT_MCP_TARGET_RESOLVER"].endswith(":9001")
    assert builds[2].params["env"]["PLAYWRIGHT_MCP_TARGET_RESOLVER"].endswith(":9002")


async def test_workbench_turn_artifacts_follow_current_stream_and_cancellation_is_turn_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.runtime_bridge.get_workspace_root_dir", lambda: tmp_path)
    bridge = WorkbenchRuntimeBridge(skills_dir=tmp_path)
    waiting = asyncio.Event()
    builds = 0

    async def fake_build(*, collector, **_kwargs):
        nonlocal builds
        builds += 1

        class Agent:
            async def stream(self, inputs):
                query = inputs["query"]
                if query == "wait":
                    waiting.set()
                    await asyncio.Event().wait()
                collector.emit_event("ui.artifact", {"filename": f"{query}.docx"})
                yield {"type": "llm_output", "payload": {"content": query}}
                if query != "partial":
                    yield {"type": "answer", "payload": {"output": f"final {query}"}}

        return Agent()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)
    payload = {"wb_session_id": "wb_fixture", "app_id": "fixture", "mode": "read_only"}
    first = [frame async for frame in bridge.stream_turn({**payload, "user_prompt": "first"})]
    second = [frame async for frame in bridge.stream_turn({**payload, "user_prompt": "second"})]
    assert builds == 1
    assert any("first.docx" in frame for frame in first)
    assert any("second.docx" in frame for frame in second)
    assert any("event: text.final" in frame and "final second" in frame for frame in second)
    partial = [frame async for frame in bridge.stream_turn({**payload, "user_prompt": "partial"})]
    assert not any("event: turn.done" in frame for frame in partial)
    assert any("WORKBENCH_EXECUTION_ERROR" in frame for frame in partial)

    stream = bridge.stream_turn({**payload, "user_prompt": "wait"})
    started = json.loads((await anext(stream)).split("\n")[1].removeprefix("data: "))
    await asyncio.wait_for(waiting.wait(), timeout=2)
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.runtime_bridge._MAX_SESSIONS", 1)
    refused = [frame async for frame in bridge.stream_turn({**payload, "wb_session_id": "wb_excess", "user_prompt": "another"})]
    assert "WORKBENCH_DESKTOP_BUSY" in refused[0]
    assert not (tmp_path / "workbench_sessions" / "wb_excess").exists()
    with monkeypatch.context() as heartbeat:
        heartbeat.setattr("jiuwenswarm.genesis_workbench.runtime_bridge._SSE_HEARTBEAT_S", 0.01)
        assert (await anext(stream)).startswith(": workbench keepalive")
    old_id = json.loads(first[0].split("\n")[1].removeprefix("data: "))["turn_id"]
    assert not (await bridge.cancel_turn("wb_fixture", turn_id=old_id))["cancelled"]
    assert (await bridge.cancel_turn("wb_fixture", turn_id=started["turn_id"]))["cancelled"]
    assert "TURN_CANCELLED" in await asyncio.wait_for(anext(stream), timeout=2)
    await stream.aclose()

    async with bridge._sessions["wb_fixture"].lock:
        refused = [frame async for frame in bridge.stream_turn({**payload, "wb_session_id": "wb_excess", "user_prompt": "another"})]
        assert "WORKBENCH_CAPACITY_REACHED" in refused[0]
        assert not (tmp_path / "workbench_sessions" / "wb_excess").exists()

    journal = tmp_path / "workbench_sessions" / "wb_fixture" / "turns.jsonl"
    assert [json.loads(row)["event"] for row in journal.read_text(encoding="utf-8").splitlines()] == [
        "turn.started", "turn.done", "turn.started", "turn.done",
        "turn.started", "turn.error", "turn.started", "turn.cancelled",
    ]


async def test_workbench_iteration_limit_preserves_result_and_requests_tool_free_summary(tmp_path, monkeypatch):
    from openjiuwen.core.foundation.llm import AssistantMessage, ModelClientConfig, ModelRequestConfig, ToolCall
    from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk

    monkeypatch.setattr("jiuwenswarm.genesis_workbench.runtime_bridge.get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.runtime_bridge._active_owner_key", lambda: "local-personal")
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.runtime_bridge._MAX_TURN_ITERATIONS", 1)
    bridge = WorkbenchRuntimeBridge(skills_dir=tmp_path)

    class Model:
        model_client_config = ModelClientConfig(client_provider="OpenAI", api_key="fixture", api_base="http://127.0.0.1:1")
        model_config = ModelRequestConfig(model_name="fixture")

        async def invoke(self, _messages, **kwargs):
            if kwargs.get("tools"):
                return AssistantMessage(content="", tool_calls=[ToolCall(
                    id="test-save", type="function", name="workbench_register_records",
                    arguments='{"records_json":"[{\\"count\\":1}]","dataset_name":"已保存"}',
                )])
            return AssistantMessage(content="已保存一条记录，后续可以继续。")

        async def stream(self, messages, **kwargs):
            answer = await self.invoke(messages, **kwargs)
            yield AssistantMessageChunk(content=answer.content, tool_calls=answer.tool_calls)

    monkeypatch.setattr(bridge, "_build_model", Model)
    try:
        frames = [frame async for frame in bridge.stream_turn({"wb_session_id": "wb_limit", "user_prompt": "保存后继续处理"})]
        assert any("text.final" in frame and "已保存一条记录" in frame for frame in frames)
        assert "turn.incomplete" in frames[-1] and "WORKBENCH_ITERATION_LIMIT" in frames[-1]
        assert not any("turn.error" in frame or "turn.done" in frame for frame in frames)
        session = tmp_path / "workbench_sessions" / "wb_limit"
        assert len(list((session / "work" / "datasets").glob("*/records.json"))) == 1
        assert "turn.incomplete" in (session / "turns.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    finally:
        await bridge._destroy_session("wb_limit")


async def test_workbench_approval_binds_to_the_requesting_turn(tmp_path, monkeypatch):
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.runtime_bridge.get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.runtime_bridge._active_owner_key", lambda: "local-personal")
    bridge = WorkbenchRuntimeBridge(skills_dir=tmp_path)

    async def fake_build(*, collector, **_kwargs):
        class Agent:
            async def stream(self, _inputs):
                decision = await collector.request_approval("click", "模拟提交", "用户复核")
                yield {"type": "answer", "payload": {"content": decision}}
        return Agent()

    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)
    data = {"wb_session_id": "wb_approval", "app_id": "fixture", "mode": "guided_auto", "user_prompt": "复核测试"}
    stream = bridge.stream_turn(data)
    try:
        started = json.loads((await anext(stream)).split("\n")[1].removeprefix("data: "))
        async def next_approval():
            async for frame in stream:
                event, _, body = frame.partition("\n")
                if event == "event: approval.required":
                    return json.loads(body.removeprefix("data: "))
                assert event not in {"event: turn.error", "event: turn.done", "event: turn.incomplete"}, event
            pytest.fail("Approval was never requested")

        pending = await asyncio.wait_for(next_approval(), timeout=5)
        args = ("wb_approval", pending["approval_id"], "approve_once")
        assert pending["turn_id"] == started["turn_id"]
        assert not (await bridge.resolve_approval(*args, turn_id="expired-turn"))["ok"]
        assert not (await bridge.resolve_approval(*args))["ok"]
        assert (await bridge.resolve_approval(*args, turn_id=started["turn_id"]))["ok"]
        assert not (await bridge.resolve_approval(*args, turn_id=started["turn_id"]))["ok"]
        assert any("approve_once" in frame for frame in [frame async for frame in stream])
    finally:
        await stream.aclose()


def test_workbench_browser_discovery_is_local_to_the_child(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BROWSER_DRIVER", "remote")
    monkeypatch.delenv("JIUWENSWARM_BROWSER_FORCE_MANAGED", raising=False)
    monkeypatch.delenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", raising=False)
    monkeypatch.delenv("PLAYWRIGHT_MCP_ENV_JSON", raising=False)
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_ID", "main-target")
    monkeypatch.setenv("PLAYWRIGHT_MCP_ALLOWED_TARGETS", "main-target,other-target")
    monkeypatch.setenv("MODEL_API_KEY", "unrelated-test-value")
    monkeypatch.setattr(
        "jiuwenswarm.genesis_automation.mcp_executor.load_electron_browser_endpoints",
        lambda **_kwargs: {
            "mcp_command": "node",
            "mcp_args": ["fixture-wrapper.js"],
            "env_json": {"PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN": "fixture"},
            "cdp_endpoint": "http://127.0.0.1:9222",
            "target_resolver": "http://127.0.0.1:9223",
        },
    )
    before = dict(os.environ)
    launch = resolve_workbench_browser_launch(app_id="fixture", exec_mode="read_only", auto_open=False)
    assert launch is not None
    command, env = launch
    assert command == ["node", "fixture-wrapper.js"]
    assert env["PLAYWRIGHT_MCP_SESSION_ID"] == "workbench:fixture"
    assert env["WORKBENCH_ACTION_POLICY"] == "read_only"
    assert env["PLAYWRIGHT_MCP_AUTO_OPEN"] == "0"
    assert "MODEL_API_KEY" not in env and "PLAYWRIGHT_MCP_TARGET_ID" not in env
    assert "PLAYWRIGHT_MCP_ALLOWED_TARGETS" not in env
    assert dict(os.environ) == before


def test_electron_spawned_workbench_uses_authoritative_endpoints(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("BROWSER_DRIVER", "managed")
    monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", "http://127.0.0.1:9222")
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://127.0.0.1:9223")
    monkeypatch.setenv("PLAYWRIGHT_MCP_COMMAND", "node")
    monkeypatch.setenv("PLAYWRIGHT_MCP_ARGS", '["target-wrapper.js"]')
    monkeypatch.setenv("PLAYWRIGHT_MCP_ENV_JSON", '{"PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN":"spawned"}')
    monkeypatch.setattr(
        "jiuwenswarm.genesis_automation.mcp_executor.load_electron_browser_endpoints",
        lambda **_kwargs: pytest.fail("Electron-spawned endpoints are authoritative"),
    )

    launch = resolve_workbench_browser_launch(
        app_id="fixture", exec_mode="guided_auto", require_discovery_opt_in=False,
    )

    assert launch is not None
    command, env = launch
    assert command == ["node", "target-wrapper.js"]
    assert env["PLAYWRIGHT_MCP_TARGET_RESOLVER"] == "http://127.0.0.1:9223"
    assert env["PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN"] == "spawned"
    assert env["PLAYWRIGHT_MCP_SESSION_ID"] == "workbench:fixture"


@pytest.mark.parametrize("op", ["click", "fill", "select"])
def test_workbench_replay_cannot_authorize_an_action_with_a_locator(monkeypatch, op):
    executor = McpStdioStepExecutor(app_id="fixture", verify_navigation=True)
    monkeypatch.setattr(executor, "_ensure_started", lambda: pytest.fail("untrusted dispatch"))
    for locator in ({"by": "id", "value": "result"}, {"test_id": "result"}, {"css_hint": "#next"}):
        result = executor({"op": op, "value": "test"}, locator, {"read_only": True})
        assert result["ok"] is False and result["status"] == "requires_human_confirmation"


def test_workbench_step_executor_cannot_use_sleep_as_evidence(monkeypatch):
    executor = McpStdioStepExecutor(app_id="fixture", verify_navigation=True)
    monkeypatch.setattr(executor, "_ensure_started", lambda: None)
    result = executor({"op": "wait_for", "ms": 100}, {}, {})
    assert result["ok"] is False and result["status"] == "condition_unverified"


def test_workbench_step_executor_does_not_treat_rpc_error_as_success(monkeypatch: pytest.MonkeyPatch):
    executor = McpStdioStepExecutor(app_id="fixture")
    monkeypatch.setattr(executor, "_ensure_started", lambda: None)
    monkeypatch.setattr(executor, "_rpc", lambda *_args: {"error": {"message": "invalid tool parameters"}})
    result = executor({"op": "click"}, {"css_hint": "#next"}, {})
    assert result == {"ok": False, "status": "error", "error": "invalid tool parameters"}


@pytest.mark.parametrize("op, expected_tool", [("click", "browser_click"), ("fill", "browser_type"), ("select", "browser_select_option")])
def test_workbench_skill_uses_the_pinned_playwright_target_parameter(monkeypatch, op, expected_tool):
    executor = McpStdioStepExecutor(app_id="fixture")
    monkeypatch.setattr(executor, "_ensure_started", lambda: None)

    def rpc(method, params):
        assert method == "tools/call" and params["name"] == expected_tool
        assert params["arguments"]["target"] == '[data-testid="result"]'
        assert "ref" not in params["arguments"] and "selector" not in params["arguments"]
        return {"result": {"content": []}}

    monkeypatch.setattr(executor, "_rpc", rpc)
    assert executor({"op": op, "value": "test"}, {"test_id": "result"}, {})["ok"]


def test_m4_scope_policy_protects_main_agent_and_external_bridge_fails_closed(tmp_path: Path):
    skills_dir = tmp_path / "skills"
    default_wb = compile_automation_skill(
        {
            "name": "工作台默认隔离技能",
            "description": "仅在工作台自动匹配，主任务空间需显式选用。",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/agents",
            "steps": [{"op": "capture_screenshot", "label": "截图"}],
        },
        skills_dir=skills_dir,
    )
    global_wb = compile_automation_skill(
        {
            "name": "全局可发现工作台技能",
            "description": "用户显式放开到全局自动检索的技能。",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/agents",
            "scope_policy": "global_auto",
            "steps": [{"op": "capture_screenshot", "label": "截图"}],
        },
        skills_dir=skills_dir,
    )

    from jiuwenswarm.genesis_workbench.agents import ensure_default_workbench_browser_skill

    ensure_default_workbench_browser_skill(skills_dir=skills_dir)
    normal_skill_dir = skills_dir / "regular-task-skill"
    normal_skill_dir.mkdir(parents=True, exist_ok=True)
    (normal_skill_dir / "SKILL.md").write_text(
        "---\nname: regular-task-skill\ndescription: 普通任务空间技能\n---\n\n正文提及 source: workbench-builtin 不应误伤。\n",
        encoding="utf-8",
    )

    excluded = list_main_agent_auto_excluded_wb_skills(skills_dir)
    assert default_wb["slug"] in excluded
    assert "workbench-browser-automation" in excluded
    assert global_wb["slug"] not in excluded
    assert "regular-task-skill" not in excluded

    # External bridge fails closed when Electron CDP is offline and no executor supplied
    offline_res = execute_workbench_skill_from_external_surface(
        default_wb["slug"],
        skills_dir=skills_dir,
        run_store=RunStateStore(base_dir=tmp_path / "ext_runs"),
    )
    assert offline_res["ok"] is False
    assert offline_res["code"] == "DESKTOP_OFFLINE"

    # Succeeds deterministically when step_executor is available
    online_res = execute_workbench_skill_from_external_surface(
        default_wb["slug"],
        skills_dir=skills_dir,
        run_store=RunStateStore(base_dir=tmp_path / "ext_runs2"),
        step_executor=lambda _s, _l, _m: {"ok": True},
    )
    assert online_res["ok"] is True
    assert online_res["status"] == "completed"


def test_m3_build_model_uses_build_model_from_entry_and_rollback_syncs_skill_display(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from jiuwenswarm.genesis_automation.compiler import rollback_skill_locators, update_compiled_skill

    captured: list[tuple[dict[str, Any], dict[str, Any]]] = []

    monkeypatch.setattr(
        "jiuwenswarm.genesis_workbench.runtime_bridge.get_config",
        lambda: {
            "models": {
                "defaults": [
                    {
                        "model_client_config": {
                            "model_name": "qwen-max",
                            "api_base": "https://api.example.test/v1",
                            "api_key": "sk-test",
                        },
                        "model_config_obj": {"temperature": 0.2},
                    },
                ],
            },
        },
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.model_factory.build_model_from_entry",
        lambda mcc, mco: captured.append((mcc, mco)) or {"mock_model": mcc["model_name"]},
    )

    bridge = WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    model = bridge._build_model()
    assert model == {"mock_model": "qwen-max"}
    assert captured[0][0]["model_name"] == "qwen-max"
    assert captured[0][1]["temperature"] == 0.2

    # Rollback keeps skill_display.md valid and synchronized.
    skills_dir = tmp_path / "skills"
    compiled = compile_automation_skill(
        {
            "name": "回滚同步测试技能",
            "description": "验证回滚后 skill_display.md 依然有效完整。",
            "app_name": "启元AI Studio",
            "page_url": "http://127.0.0.1:8100/agents",
            "steps": [{"op": "click", "label": "第一步"}],
        },
        skills_dir=skills_dir,
    )
    slug = compiled["slug"]
    update_compiled_skill(
        slug,
        {"name": "回滚同步测试技能V2", "steps": [{"op": "click", "label": "修改后步骤"}]},
        skills_dir=skills_dir,
    )
    rolled = rollback_skill_locators(slug, skills_dir=skills_dir)
    assert rolled["restored"] is True
    assert validate_automation_skill_bundle(skills_dir / slug) == []


def test_compiler_and_update_preserve_long_skill_descriptions(tmp_path: Path):
    from jiuwenswarm.genesis_automation.compiler import load_compiled_skill, update_compiled_skill

    skills_dir = tmp_path / "skills"
    long_desc_zh = "在视频办系统执行预约待审核列表的全部分页汇总与明细核对。" * 25
    long_agent_desc = "当用户在工作台或显式调用本技能要求查询预约明细并生成汇总报表时触发，不适用于普通闲聊。" * 20
    long_desc_en = "Automated paginated summary and verification workflow for cloud video reservations. " * 6
    assert len(long_desc_zh) > 240
    assert len(long_agent_desc) > 400
    assert len(long_desc_en) > 200

    compiled = compile_automation_skill(
        {
            "display_name_zh": "长描述技能保存回归测试",
            "description_zh": long_desc_zh,
            "agent_description": long_agent_desc,
            "display_name_en": "Long Description Skill Regression Check",
            "description_en": long_desc_en,
            "app_name": "视频办",
            "page_url": "https://example.internal/admin/home",
            "steps": [{"op": "click", "label": "查询待审核列表"}],
        },
        skills_dir=skills_dir,
    )
    loaded = load_compiled_skill(compiled["slug"], skills_dir=skills_dir)
    assert loaded["manifest"]["description_zh"] == long_desc_zh
    assert loaded["manifest"]["agent_description"] == long_agent_desc
    assert loaded["manifest"]["description_en"] == long_desc_en.strip()

    updated_desc_zh = f"{long_desc_zh}（补充规则）"
    updated_agent_desc = f"{long_agent_desc}（仅在工作台触发）"
    update_compiled_skill(
        compiled["slug"],
        {"description": updated_desc_zh, "agent_description": updated_agent_desc},
        skills_dir=skills_dir,
    )
    reloaded = load_compiled_skill(compiled["slug"], skills_dir=skills_dir)
    assert reloaded["manifest"]["description_zh"] == updated_desc_zh
    assert reloaded["manifest"]["agent_description"] == updated_agent_desc


def test_refiner_default_timeout_is_five_minutes_and_quality_gate_repairs_draft(tmp_path: Path):
    assert DEFAULT_REFINE_TIMEOUT_S == 300.0
    calls: list[list[dict[str, str]]] = []

    def two_pass_llm(messages: list[dict[str, str]]) -> tuple[str, str]:
        calls.append(messages)
        if len(calls) == 1:
            # First draft fails quality gate: placeholder English name and empty skill_md_body.
            return (
                json.dumps(
                    {
                        "slug_base": "export-reservations",
                        "display_name_zh": "导出待审核预约汇总",
                        "description_zh": "在视频办导出待审核预约列表全部分页并生成汇总 Excel 报表。",
                        "display_name_en": "Workbench Flow (1 steps)",
                        "description_en": "Automated workflow executing 1 structured steps.",
                        "agent_description": "导出预约列表",
                        "skill_md_body": "",
                        "trigger_policy": "auto",
                        "params_schema": [],
                        "steps": [{"source_index": 0, "op": "run_transform", "label": "生成预约待审核汇总表"}],
                        "warnings": [],
                    },
                    ensure_ascii=False,
                ),
                "mock-model",
            )
        return (
            json.dumps(
                {
                    "slug_base": "export-pending-reservations",
                    "display_name_zh": "导出待审核预约分页汇总",
                    "description_zh": "在视频办系统中拉取待审核预约列表全部分页数据，按业务维度汇总并导出标准化 Excel 明细报表。",
                    "display_name_en": "Export Pending Reservation Summary",
                    "description_en": "Fetch all paginated pending cloud-video reservations and export a summarized Excel workbook.",
                    "agent_description": (
                        "在「视频办」系统中读取待审核预约列表全部分页并导出汇总 Excel 报表。"
                        "当用户要求统计、汇总或导出视频办待审核预约明细时触发；不适用于审批提交、删除记录或其他系统查询。"
                    ),
                    "skill_md_body": (
                        "## 业务场景与触发边界\n"
                        "- 目标系统：视频办后台管理预约列表。\n"
                        "- 典型问法：汇总当前待审核预约并导出 Excel。\n"
                        "- 不适用边界：不执行审核通过/驳回等写入操作。\n\n"
                        "## 交付与输出规范\n"
                        "- 输出包含明细与分组汇总页签的 Excel 文件。"
                    ),
                    "trigger_policy": "auto",
                    "params_schema": [],
                    "steps": [{"source_index": 0, "op": "run_transform", "label": "汇总待审核预约并生成 Excel 报表"}],
                    "warnings": [],
                },
                ensure_ascii=False,
            ),
            "mock-model",
        )

    refined = refine_automation_skill_draft(
        {
            "source_type": "chat_trace",
            "user_intent": "汇总待审核预约列表导出 Excel",
            "app_name": "视频办",
            "page_title": "云视频系统 - 后台管理",
            "page_url": "https://example.internal/cloudvideo/admin/home",
            "assistant_summary": "已完成 3 页共 42 条待审核记录的汇总导出。",
            "artifact_summary": "Excel 报表: 待审核预约汇总.xlsx（列：预约编号、状态、预约时间）",
            "steps": [{"op": "run_transform", "label": "生成 Excel 报表"}],
        },
        llm_caller=two_pass_llm,
        timeout_s=60.0,
    )
    assert len(calls) == 2
    assert refined["refined_by"] == "llm"
    assert refined.get("repaired") is True
    assert refined["quality_issues"] == []
    assert refined["draft"]["display_name_en"] == "Export Pending Reservation Summary"
    assert "## 业务场景与触发边界" in refined["draft"]["skill_md_body"]

    # Compiling with skill_md_body writes it into SKILL.md and passes strict bundle validation.
    skills_dir = tmp_path / "skills"
    compiled = compile_automation_skill(
        {
            **refined["draft"],
            "name": refined["draft"]["display_name_zh"],
            "app_name": "视频办",
            "page_url": "https://example.internal/cloudvideo/admin/home",
        },
        skills_dir=skills_dir,
    )
    skill_md_text = (skills_dir / compiled["slug"] / "SKILL.md").read_text(encoding="utf-8")
    assert "## 业务场景与触发边界" in skill_md_text
    assert "## 执行方式（双层混合）" in skill_md_text
    assert validate_automation_skill_bundle(skills_dir / compiled["slug"]) == []


def test_prepare_skill_creator_handoff_exports_blueprint_and_preserves_locators(tmp_path: Path):
    handoff = prepare_skill_creator_handoff(
        {
            "source_type": "chat_trace",
            "app_id": "app-video",
            "app_name": "视频办",
            "page_title": "云视频系统 - 后台管理",
            "page_url": "https://example.internal/cloudvideo/admin/home",
            "user_intent": "查询待审核预约列表并汇总，password: secret123",
            "display_name_zh": "待审核预约分页汇总",
            "description_zh": "自动拉取视频办待审核预约全部分页并生成汇总报表。",
            "steps": [
                {
                    "op": "fetch_paginated",
                    "label": "分页拉取预约列表",
                    "method": "GET",
                    "api_url_pattern": "/api/reservations/pending",
                    "items_path": "data.records",
                    "page_param": "pageNum",
                },
                {"op": "click", "label": "输入密码字段"},
            ],
        },
        base_dir=tmp_path,
    )
    blueprint_path = Path(handoff["blueprint_path"])
    exec_path = Path(handoff["execution_layer_path"])
    assert blueprint_path.is_file()
    assert exec_path.is_file()
    assert handoff["step_count"] == 1  # password step filtered out

    blueprint_text = blueprint_path.read_text(encoding="utf-8")
    assert "secret123" not in blueprint_text
    assert "[REDACTED]" in blueprint_text
    assert "待审核预约分页汇总" in blueprint_text

    exec_doc = json.loads(exec_path.read_text(encoding="utf-8"))
    assert exec_doc["steps"][0]["op"] == "fetch_paginated"
    assert exec_doc["locators"]["step_01"]["url_pattern"] == "/api/reservations/pending"
    assert str(blueprint_path) in handoff["prompt_text"]
    assert "skill-creator-normal" in handoff["prompt_text"]


def test_refiner_handles_think_tags_dynamic_timeout_and_incremental_previous_draft():
    seen_timeouts: list[float] = []
    seen_prompts: list[str] = []

    def reasoning_llm(messages: list[dict[str, str]], *, timeout_s: float = 0.0) -> tuple[str, str]:
        seen_timeouts.append(timeout_s)
        seen_prompts.append(messages[1]["content"])
        reply = (
            "<think>\n"
            "用户希望保留上一版草稿里的业务口径，注意 {{status_filter}} 和 {\"op\": \"invalid\"} 只是思考草稿。\n"
            "</think>\n"
            "```json\n"
            + json.dumps(
                {
                    "slug_base": "export-pending-reservations",
                    "display_name_zh": "导出待审核预约分页汇总",
                    "description_zh": "在视频办拉取待审核预约全部分页数据并导出 Excel 汇总明细表。",
                    "display_name_en": "Export Pending Reservations Summary",
                    "description_en": "Paginate pending reservations in Cloud Video and export an Excel summary workbook.",
                    "agent_description": (
                        "在「视频办」中拉取待审核预约列表全部分页并生成汇总 Excel。"
                        "当用户要求查询、汇总或导出视频办待审核预约明细时触发；不适用于审批提交、删除数据或其他系统。"
                    ),
                    "skill_md_body": (
                        "## 业务场景与触发边界\n"
                        "- 面向视频办待审核预约列表导出，不适用于写入提交。\n\n"
                        "## 交付与输出规范\n"
                        "- 输出包含明细与统计汇总的 Excel 报表。"
                    ),
                    "trigger_policy": "auto",
                    "params_schema": [],
                    "steps": [{"source_index": 0, "op": "run_transform", "label": "生成预约待审核汇总表"}],
                    "warnings": [],
                },
                ensure_ascii=False,
            )
            + "\n```"
        )
        return reply, "reasoning-mock"

    refined = refine_automation_skill_draft(
        {
            "source_type": "chat_trace",
            "user_intent": "查询当前页面待审核预约并汇总导出",
            "app_name": "视频办",
            "page_url": "https://example.internal/cloudvideo/admin/home",
            "custom_instruction": "强调仅针对待审核状态",
            "previous_draft": {"display_name_zh": "旧版预约汇总", "description_zh": "用户手工补充的口径"},
            "steps": [{"op": "browser_click", "label": "导出预约汇总", "result_summary": "成功导出 42 条记录"}],
        },
        llm_caller=reasoning_llm,
        timeout_s=180.0,
    )
    assert refined["refined_by"] == "llm"
    assert refined["draft"]["display_name_zh"] == "导出待审核预约分页汇总"
    assert seen_timeouts == [180.0]
    assert "<untrusted_trace_data>" in seen_prompts[0]
    assert "用户手工补充的口径" in seen_prompts[0]
    assert "成功导出 42 条记录" in seen_prompts[0]


def test_creator_handoff_normalizes_aliases_and_context_rail_preserves_negative_boundaries(tmp_path: Path):
    handoff = prepare_skill_creator_handoff(
        {
            "app_name": "视频办",
            "steps": [
                {"op": "browser_click", "label": "点击查询按钮"},
                {"op": "unsupported_custom_op", "label": "应被安全过滤的步骤"},
            ],
        },
        base_dir=tmp_path,
    )
    assert handoff["step_count"] == 1
    exec_doc = json.loads(Path(handoff["execution_layer_path"]).read_text(encoding="utf-8"))
    assert exec_doc["steps"][0]["op"] == "click"

    # Verify WorkbenchContextRail does not prematurely truncate negative boundaries at 140 chars.
    rail = WorkbenchContextRail()
    long_agent_desc = (
        "在「视频办」后台管理系统中读取待审核预约列表全部分页数据、按业务类型与预约时段汇总统计并导出标准化 Excel 明细台账。"
        "当用户要求统计、导出、核对视频办待审核预约明细或生成预约周报数据时自动触发；例如「汇总待审核预约」「导出当前预约列表」「把所有待审核预约做成表格」。"
        "【明确负例边界】不适用于审核通过或驳回写入提交、不适用于其他系统或通用问答。"
    )
    assert len(long_agent_desc) > 160
    rail.set_turn_context(
        app_id="app-video",
        app_name="视频办",
        exec_mode="guided_auto",
        app_skills_catalog=[{"slug": "wb-local-demo", "name": "待审核预约汇总", "agent_description": long_agent_desc}],
    )
    assert "【明确负例边界】" in rail._turn_context_text





@pytest.mark.parametrize("outcome", ["duplicate", "wrong", "error", "late"])
def test_protected_response_wait_requires_unique_current_evidence(monkeypatch, outcome):
    executor = McpStdioStepExecutor(app_id="fixture", verify_navigation=True)
    monkeypatch.setattr(executor, "_ensure_started", lambda: None)
    calls = []
    expected = "https://orders.example/list"

    def rpc(method, params):
        calls.append(method)
        assert params["arguments"] == {"keyword": "/api/list", "expected_url": expected}
        item = {"reqId": "cdp-api-3", "urlPath": "/api/list", "method": "GET", "status": 200}
        if outcome == "wrong":
            item["urlPath"] = "/api/list-other"
        apis = [item, item] if outcome == "duplicate" else [item]
        if outcome == "late" and len(calls) == 1:
            apis = []
        return {"result": {"isError": outcome == "error", "content": [{"text": json.dumps({"apis": apis})}]}}

    monkeypatch.setattr(executor, "_rpc", rpc)
    result = executor({"op": "wait_for", "ms": 1500, "api_url_pattern": "/api/list", "expected_page_url": expected}, {}, {})
    assert result["ok"] == (outcome == "late")
    assert len(calls) == (2 if outcome == "late" else 1)


@pytest.mark.parametrize("case", ["suffix", "replaced", "duplicate", "wrong_method", "wrong_status"])
def test_workbench_response_evidence_cannot_move_between_wait_and_capture(monkeypatch, case):
    executor = McpStdioStepExecutor(app_id="fixture", verify_navigation=True)
    monkeypatch.setattr(executor, "_ensure_started", lambda: None)
    expected = "https://orders.example/list"
    item = {"reqId": "cdp-api-1", "urlPath": "/api/list", "method": "GET", "status": 200}
    calls = []

    def rpc(method, params):
        calls.append(params)
        return {"result": {"content": [{"text": json.dumps({"apis": [item] * (2 if case == "duplicate" and len(calls) > 1 else 1)})}]}}

    monkeypatch.setattr(executor, "_rpc", rpc)
    assert executor({"op": "wait_for", "ms": 1500, "api_url_pattern": "/api/list",
                     "expected_page_url": expected}, {}, {})["ok"]
    if case == "suffix":
        item["urlPath"] += "-draft"
    if case == "replaced":
        item["reqId"] = "cdp-api-2"
    if case == "wrong_method":
        item["method"] = "POST"
    if case == "wrong_status":
        item["status"] = 403
    result = executor({"op": "capture_api", "expected_page_url": expected}, {"url_pattern": "/api/list"}, {})
    assert not result["ok"]
    assert len(calls) == 2
    assert calls[-1]["arguments"]["expected_url"] == expected
