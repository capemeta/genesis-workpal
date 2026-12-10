# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import (
    build_code_normal_sections,
    build_code_system_prompt,
)


def test_code_base_uses_existing_identity_and_task_producers():
    sections = build_code_normal_sections()
    assert [section.name for section in sections] == [
        "agent_role",
        "task_execution_and_verification",
    ]
    prompt = build_code_system_prompt()
    assert "software engineering tasks" in prompt
    assert "URLs provided by the user" in prompt
    assert prompt.count("# Task execution") == 1
    assert "Read its implementation" in prompt
    assert "Stop exploring once the change and its check are clear" in prompt
    assert "Preserve unrelated code and comments" in prompt
    assert "validate untrusted input" in prompt.lower()
    assert "confirm readiness" in prompt
    assert "inspect live status and diffs" in prompt


def test_code_base_drops_rules_moved_to_runtime_and_tool_cards():
    prompt = build_code_system_prompt()
    for moved in (
        "# Harness", "# Context management", "When the conversation grows long",
        "file_path:line_number", "subagent_spawn", "todo_write", "Report outcomes faithfully",
    ):
        assert moved not in prompt


def test_code_graph_uses_the_same_task_section():
    default = build_code_system_prompt()
    graph = build_code_system_prompt(code_graph_profile="graph")
    assert "Code Graph tools" not in default
    assert graph.count("Code Graph tools") == 1
    assert graph.count("# Task execution") == 1


def test_code_prompt_includes_workpal_app_publication_guidance():
    text = build_code_system_prompt()

    assert "load workswarm-builtin and follow its workswarm-app-builder capability" in text
    assert "发布为应用, 发布为小应用, 上架到应用中心, 上架到我的应用" in text
    assert "similar phrases mean local registration in Workbench > Mini Apps > My Apps" in text
    assert "Hub publication requires explicit authorization for that destination" in text
    assert "For questions or plans, give guidance without publishing" in text
