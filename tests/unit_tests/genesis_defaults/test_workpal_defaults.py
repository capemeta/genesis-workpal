"""Unit tests for WorkPal standalone installation defaults (I-04)."""

from __future__ import annotations

from pathlib import Path

import yaml

from jiuwenswarm.common.multimodal_models import transition
from jiuwenswarm.common.multimodal_store import MultimodalStore
from jiuwenswarm.genesis_defaults import (
    apply_workpal_config_defaults,
    apply_workpal_env_defaults,
    get_desktop_defaults,
    get_personal_context_defaults,
    load_workpal_defaults,
    maybe_auto_enable_vision_tool,
    reset_vision_auto_enable_state,
)


def test_workpal_defaults_json_covers_all_required_keys():
    defaults = load_workpal_defaults()
    cfg = defaults["config_yaml"]
    env = defaults["env"]
    pc = defaults["personal_context"]
    mm = defaults["multimodal"]

    # 1. Memory management off
    assert cfg["memory"]["builtin"]["jiuwen"]["portal"]["enabled"] is False
    # 2 & 3. DuckDuckGo & Bing on
    assert env["FREE_SEARCH_DDG_ENABLED"] == "true"
    assert env["FREE_SEARCH_BING_ENABLED"] == "true"
    # 4. Skill auto retrieval on
    assert cfg["symphony"]["retrieval"]["enabled"] is True
    # 5. Local skill auto evolution off
    assert cfg["react"]["evolution"]["skill_evolution"] is False
    # 6. Local env facts & task experience auto evolution off
    assert cfg["react"]["ttse"]["enabled"] is False
    # 7. Browser foreground (headless=False)
    assert cfg["browser"]["headless"] is False
    # 8. Browser decision mode LLM only
    assert cfg["browser"]["decision"]["mode"] == "llm"
    # 9. Personal context off
    assert pc == {
        "master_enabled": False,
        "collection_enabled": False,
        "agent_use_enabled": False,
    }
    # 10. A2UI on
    assert cfg["a2ui"]["enabled"] is True
    # 11. Trajectory & diagnosis off by default
    assert cfg["trajectory_ui"]["enabled"] is False
    assert cfg["trajectory_ui"]["diagnosis_enabled"] is False
    # 12. Swarm Organization UI on
    assert cfg["experimental"]["team_organization_ui_enabled"] is True
    # 13. Computer Use (CUA) on
    assert cfg["react"]["subagents"]["cua_agent"]["enabled"] is True
    # 14. Progressive tool retrieval optimization on
    assert cfg["progressive_tool_enabled"] is True
    assert cfg["progressive_tool_optimize"] is True
    # 15. Team scheduled dispatch mode off (autonomous)
    assert cfg["modes"]["team"]["jiuwen_team"]["dispatch_mode"] == "autonomous"
    # 16. Discover skill packs on by default (both JSON file and built-in fallback)
    from jiuwenswarm.genesis_defaults.loader import _FALLBACK_DEFAULTS

    assert cfg["symphony"]["orchestration"]["experience"]["enabled"] is True
    assert _FALLBACK_DEFAULTS["config_yaml"]["symphony"]["orchestration"]["experience"]["enabled"] is True
    # 17. REA off
    assert cfg["rea"]["enabled"] is False
    # 18. RSI off
    assert cfg["rsi"]["enabled"] is False
    # 19. Vision tool two-phase auto-enable flags
    assert mm["vision_auto_enable"] is True
    assert mm["vision_auto_bind_from_genesis"] is True
    # 20. Desktop launch-at-login default enabled
    assert defaults["desktop"]["auto_launch"] is True
    assert get_desktop_defaults() == {"auto_launch": True}


def test_apply_workpal_config_defaults_deep_merges_into_fresh_config(tmp_path: Path):
    cfg_path = tmp_path / "config.yaml"
    base = {
        "browser": {"headless": True, "chrome_path": "/usr/bin/chrome"},
        "rea": {"enabled": True},
        "custom_section": {"keep": 42},
    }
    cfg_path.write_text(yaml.safe_dump(base, sort_keys=False), encoding="utf-8")

    assert apply_workpal_config_defaults(cfg_path) is True
    merged = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert merged["browser"]["headless"] is False
    assert merged["browser"]["chrome_path"] == "/usr/bin/chrome"
    assert merged["browser"]["decision"]["mode"] == "llm"
    assert merged["rea"]["enabled"] is False
    assert merged["rsi"]["enabled"] is False
    assert merged["symphony"]["orchestration"]["experience"]["enabled"] is True
    assert merged["trajectory_ui"]["enabled"] is False
    assert merged["trajectory_ui"]["diagnosis_enabled"] is False
    assert merged["a2ui"]["enabled"] is True
    assert merged["memory"]["builtin"]["jiuwen"]["portal"]["enabled"] is False
    assert merged["custom_section"]["keep"] == 42


def test_apply_workpal_env_defaults_writes_search_flags(tmp_path: Path):
    env_path = tmp_path / ".env"
    env_path.write_text("# FREE_SEARCH_DDG_ENABLED=false\nCUSTOM_KEY=abc\n", encoding="utf-8")

    assert apply_workpal_env_defaults(env_path) is True
    text = env_path.read_text(encoding="utf-8")
    lines = {
        line.split("=", 1)[0]: line.split("=", 1)[1].strip('"')
        for line in text.splitlines()
        if "=" in line and not line.strip().startswith("#")
    }
    assert lines["FREE_SEARCH_DDG_ENABLED"] == "true"
    assert lines["FREE_SEARCH_BING_ENABLED"] == "true"
    assert lines["CUSTOM_KEY"] == "abc"


def test_personal_context_defaults_helper():
    pc = get_personal_context_defaults()
    assert pc["master_enabled"] is False
    assert pc["collection_enabled"] is False
    assert pc["agent_use_enabled"] is False


def test_vision_auto_enable_activates_once_and_respects_manual_disable(tmp_path: Path, monkeypatch):
    reset_vision_auto_enable_state()
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump({"models": {"defaults": []}}, sort_keys=False), encoding="utf-8")

    fake_entry = {
        "model_id": "genesis_m_vis",
        "alias": "Genesis Vision",
        "model_client_config": {
            "client_provider": "OpenAI",
            "api_base": "http://127.0.0.1:18080/api/genesis/model-proxy/v1",
            "api_key": "local-proxy-key",
            "model_name": "m_vis",
            "supports_vision": True,
        },
        "genesis_meta": {
            "gateway_model_id": "m_vis",
            "model_type": "vision",
            "supports_vision_input": True,
            "capabilities": ["vision"],
            "is_org_default": True,
        },
    }

    monkeypatch.setattr("jiuwenswarm.genesis_models.catalog.list_genesis_model_entries", lambda **_: [])
    monkeypatch.setattr("jiuwenswarm.genesis_models.catalog.list_genesis_multimodal_entries", lambda **_: [fake_entry])
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog.get_genesis_runtime_entry",
        lambda mid, **_: fake_entry if mid == "genesis_m_vis" else None,
    )
    monkeypatch.setattr("jiuwenswarm.common.utils.get_config_file", lambda: cfg_path)
    monkeypatch.setattr("jiuwenswarm.common.multimodal_store.get_config_file", lambda: cfg_path)

    # First run: auto-enables vision once
    assert maybe_auto_enable_vision_tool() is True
    store = MultimodalStore()
    snap = store.read()
    assert snap["tools"]["vision"]["enabled"] is True
    assert snap["tools"]["vision"]["model_id"] is not None
    bound_model = next(m for m in snap["models"] if m["model_id"] == snap["tools"]["vision"]["model_id"])
    assert bound_model["source_model_id"] == "genesis_m_vis"
    assert bound_model["auto_managed"] is True

    # Second run: already consumed -> idempotent False
    assert maybe_auto_enable_vision_tool() is False

    # User manually disables vision -> consumed flag stays True and next sync must NOT re-enable
    store.mutate("tools.update", {"tool_id": "vision", "enabled": False})
    assert store.read()["tools"]["vision"]["enabled"] is False
    reset_vision_auto_enable_state()
    assert maybe_auto_enable_vision_tool() is False
    assert store.read()["tools"]["vision"]["enabled"] is False


def test_vision_auto_enable_skips_existing_populated_catalogue(tmp_path: Path, monkeypatch):
    reset_vision_auto_enable_state()
    cfg_path = tmp_path / "config.yaml"
    existing_catalogue = {
        "multimodal": {
            "schema_version": 1,
            "models": [
                {
                    "model_id": "mm_12345678-1234-4123-8123-1234567890ab",
                    "display_name": "Existing User Vision",
                    "purpose": "understanding",
                    "capabilities": ["vision"],
                    "connection": {
                        "provider": "OpenAI",
                        "protocol": "openai",
                        "api_base": "https://api.example.com/v1",
                        "api_key": "sk-test",
                        "model_name": "gpt-4o",
                    },
                }
            ],
            "tools": {
                "vision": {"model_id": "mm_12345678-1234-4123-8123-1234567890ab", "enabled": False},
                "audio": {"model_id": None, "enabled": False},
                "video": {"model_id": None, "enabled": False},
                "visual_gen": {"model_id": None, "enabled": False},
                "video_gen": {"model_id": None, "enabled": False},
            },
        }
    }
    cfg_path.write_text(yaml.safe_dump(existing_catalogue, sort_keys=False), encoding="utf-8")

    fake_entry = {
        "model_id": "genesis_m_vis",
        "alias": "Genesis Vision",
        "model_client_config": {
            "client_provider": "OpenAI",
            "api_base": "http://127.0.0.1:18080/api/genesis/model-proxy/v1",
            "api_key": "local-proxy-key",
            "model_name": "m_vis",
            "supports_vision": True,
        },
        "genesis_meta": {"model_type": "vision", "supports_vision_input": True},
    }
    monkeypatch.setattr("jiuwenswarm.genesis_models.catalog.list_genesis_model_entries", lambda **_: [])
    monkeypatch.setattr("jiuwenswarm.genesis_models.catalog.list_genesis_multimodal_entries", lambda **_: [fake_entry])
    monkeypatch.setattr("jiuwenswarm.common.utils.get_config_file", lambda: cfg_path)
    monkeypatch.setattr("jiuwenswarm.common.multimodal_store.get_config_file", lambda: cfg_path)

    # Existing user kept vision disabled; auto-enable must NOT turn it on
    assert maybe_auto_enable_vision_tool() is False
    store = MultimodalStore()
    assert store.read()["tools"]["vision"]["enabled"] is False


def test_noop_tools_update_does_not_mark_vision_consumed():
    state = {
        "schema_version": 1,
        "models": [],
        "tools": {
            "vision": {"model_id": None, "enabled": False},
            "audio": {"model_id": None, "enabled": False},
            "video": {"model_id": None, "enabled": False},
            "visual_gen": {"model_id": None, "enabled": False},
            "video_gen": {"model_id": None, "enabled": False},
        },
    }
    candidate, result = transition(state, "tools.update", {"tool_id": "vision", "enabled": False})
    assert result["changed"] is False
    assert "vision_auto_enable_consumed" not in candidate
