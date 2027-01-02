"""Unit tests for main-agent on_max_iterations graceful final_answer default."""

from __future__ import annotations

from types import SimpleNamespace

from openjiuwen.harness.schema.config import DeepAgentConfig

from jiuwenswarm.server.runtime.agent_adapter.interface_deep import _resolve_on_max_iterations


def test_resolve_on_max_iterations_defaults_to_final_answer() -> None:
    assert _resolve_on_max_iterations(None) == "final_answer"
    assert _resolve_on_max_iterations({}) == "final_answer"
    assert _resolve_on_max_iterations({"on_max_iterations": None}) == "final_answer"
    assert _resolve_on_max_iterations({"on_max_iterations": "invalid_value"}) == "final_answer"


def test_resolve_on_max_iterations_respects_valid_overrides() -> None:
    assert _resolve_on_max_iterations({"on_max_iterations": "error"}) == "error"
    assert _resolve_on_max_iterations({"on_max_iterations": "final_answer"}) == "final_answer"
    assert _resolve_on_max_iterations({"on_max_iterations": "return_observations"}) == "return_observations"
    assert _resolve_on_max_iterations({"on_max_iterations": "  ERROR  "}) == "error"


def test_deep_agent_config_accepts_final_answer_with_task_loop() -> None:
    cfg = DeepAgentConfig(
        model=SimpleNamespace(),
        enable_task_loop=True,
        max_iterations=300,
        on_max_iterations=_resolve_on_max_iterations({}),
    )
    assert cfg.on_max_iterations == "final_answer"
    assert cfg.max_iterations == 300

