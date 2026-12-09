"""Unit tests for unified model selection, global default, Symphony, Genesis vision proxy, and multimodal/topic bindings."""

from __future__ import annotations

from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock

import pytest

from jiuwenswarm.common import config as config_mod
from jiuwenswarm.common.model_config_validation import validate_models_config
from jiuwenswarm.common.symphony_config import load_symphony_model_selection, symphony_config_from_dict
from jiuwenswarm.genesis_models.proxy import sanitize_gateway_chat_payload
from jiuwenswarm.runtime.symphony.llm import (
    LLMConfig,
    _is_disabled_thinking_rejected,
    probe_model_connection,
)
from jiuwenswarm.server.runtime.gateway_adapter.multimodal_config_adapter import (
    _hydrate_source_model_connection,
)


def _sample_genesis_entry(model_id: str = "genesis_qwen-vl-max", model_name: str = "qwen-vl-max") -> dict:
    return {
        "model_id": model_id,
        "alias": "Qwen VL Max",
        "is_default": False,
        "source": "genesis-platform",
        "read_only": True,
        "is_free": False,
        "genesis_meta": {
            "gateway_model_id": model_name,
            "provider_code": "qwen",
            "provider_name": "通义千问",
            "resource_scope": "tenant",
            "is_org_default": True,
            "is_personal_default": False,
            "supports_stream": True,
            "supports_tools": True,
            "context_window": 131072,
            "tenant_name": "启元测试组织",
        },
        "model_client_config": {
            "client_provider": "OpenAI",
            "model_name": model_name,
            "api_base": "http://127.0.0.1:19199/api/genesis/model-proxy/v1",
            "api_key": "genesis-local-test-key",
            "verify_ssl": False,
            "vendor_key": "genesis-platform",
        },
        "model_config_obj": {"context_window": 131072},
    }


def _sample_local_entry(
    model_id: str = "mdl_local_1",
    model_name: str = "MiniMax-M3.1-Flash",
    is_default: bool = True,
) -> dict:
    return {
        "model_id": model_id,
        "alias": model_name,
        "is_default": is_default,
        "model_client_config": {
            "client_provider": "OpenAI",
            "model_name": model_name,
            "api_base": "https://api.minimaxi.com/v1",
            "api_key": "sk-local-secret",
            "verify_ssl": False,
        },
        "model_config_obj": {"context_window": 200000},
    }


def test_validate_models_config_allows_genesis_route_and_default_selection(monkeypatch):
    genesis_entry = _sample_genesis_entry()
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog.list_genesis_model_entries",
        lambda allow_network=False: [deepcopy(genesis_entry)],
    )
    models = {
        "defaults": [_sample_local_entry()],
        "groups": [
            {
                "model_group_id": "mgp_1",
                "display_name": "Mixed Group",
                "enabled": True,
                "routes": [
                    {"route_id": "rte_1", "model_id": "genesis_qwen-vl-max", "enabled": True},
                ],
            }
        ],
        "default_selection": {"type": "model", "id": "genesis_qwen-vl-max"},
    }
    assert validate_models_config(models) == []


def test_validate_models_config_rejects_invalid_default_selection():
    models = {
        "defaults": [_sample_local_entry()],
        "default_selection": {"type": "invalid", "id": ""},
    }
    errors = validate_models_config(models)
    assert any("default_selection" in err for err in errors)


def test_resolve_global_default_model_entry_supports_genesis_and_group(monkeypatch):
    genesis_entry = _sample_genesis_entry()
    local_entry = _sample_local_entry()
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog.list_genesis_model_entries",
        lambda allow_network=False: [deepcopy(genesis_entry)],
    )

    cfg_genesis_default = {
        "models": {
            "defaults": [deepcopy(local_entry)],
            "default_selection": {"type": "model", "id": "genesis_qwen-vl-max"},
        }
    }
    resolved = config_mod.resolve_global_default_model_entry(cfg_genesis_default)
    assert resolved is not None
    assert resolved["model_id"] == "genesis_qwen-vl-max"

    cfg_group_default = {
        "models": {
            "defaults": [deepcopy(local_entry)],
            "groups": [
                {
                    "model_group_id": "mgp_1",
                    "enabled": True,
                    "is_default": True,
                    "routes": [
                        {"route_id": "rte_1", "model_id": "genesis_qwen-vl-max", "enabled": True},
                    ],
                }
            ],
            "default_selection": {"type": "model_group", "id": "mgp_1"},
        }
    }
    resolved_from_group = config_mod.resolve_global_default_model_entry(cfg_group_default)
    assert resolved_from_group is not None
    assert resolved_from_group["model_id"] == "genesis_qwen-vl-max"


def test_symphony_config_strips_host_model_selection():
    raw = {
        "model_selection": "genesis_qwen-vl-max",
        "orchestration": {"enabled": True},
    }
    parsed = symphony_config_from_dict(raw)
    assert parsed.orchestration.enabled is True
    assert load_symphony_model_selection({"symphony": raw}) == "genesis_qwen-vl-max"


def test_symphony_llm_from_symphony_config_resolves_genesis_model(monkeypatch):
    genesis_entry = _sample_genesis_entry()
    local_entry = _sample_local_entry()
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog.list_genesis_model_entries",
        lambda allow_network=False: [deepcopy(genesis_entry)],
    )
    cfg = {
        "models": {"defaults": [deepcopy(local_entry)]},
        "symphony": {"model_selection": "genesis_qwen-vl-max"},
    }
    llm_cfg = LLMConfig.from_symphony_config(cfg)
    assert llm_cfg.model == "qwen-vl-max"
    assert llm_cfg.base_url == "http://127.0.0.1:19199/api/genesis/model-proxy/v1"


@pytest.mark.asyncio
async def test_symphony_probe_retries_without_disabled_thinking_for_minimax(monkeypatch):
    err = RuntimeError(
        'BadRequestError: Error code: 400 - invalid params, model "MiniMax-M3.1-Flash" '
        'requires adaptive thinking; thinking.type="disabled" (including reasoning.effort=none) is not allowed (2013)'
    )
    assert _is_disabled_thinking_rejected(err) is True

    calls: list[dict] = []

    async def fake_probe(model, **kwargs):
        extra = (model.request_kwargs or {}).get("extra_body")
        calls.append({"extra_body": deepcopy(extra)})
        if isinstance(extra, dict) and extra.get("thinking") == {"type": "disabled"}:
            raise err
        return MagicMock()

    monkeypatch.setattr(
        "jiuwenswarm.runtime.symphony.llm.probe_configured_model_connection",
        fake_probe,
    )

    llm_cfg = LLMConfig.from_model_entry(_sample_local_entry())

    def fake_create_model(self):
        return MagicMock(request_kwargs=self.model_request_kwargs())

    monkeypatch.setattr(LLMConfig, "create_model", fake_create_model)

    effective = await probe_model_connection(llm_cfg)
    assert len(calls) == 2
    assert calls[0]["extra_body"]["thinking"] == {"type": "disabled"}
    assert calls[1]["extra_body"] is None
    assert "thinking" not in ((effective.model_config_obj or {}).get("extra_body") or {})


def test_genesis_proxy_preserves_image_url_and_audio_content_parts():
    payload = {
        "model": "qwen-vl-max",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Describe this screenshot"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,AAAA", "detail": "high"},
                    },
                    {
                        "type": "input_audio",
                        "input_audio": {"data": "BBBB", "format": "wav"},
                    },
                    {"type": "unsupported_block", "foo": "bar"},
                ],
            }
        ],
    }
    cleaned = sanitize_gateway_chat_payload(payload)
    parts = cleaned["messages"][0]["content"]
    assert parts == [
        {"type": "text", "text": "Describe this screenshot"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA", "detail": "high"}},
        {"type": "input_audio", "input_audio": {"data": "BBBB", "format": "wav"}},
    ]


def test_multimodal_hydrate_source_model_connection_supports_genesis(monkeypatch):
    genesis_entry = _sample_genesis_entry()
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog.list_genesis_model_entries",
        lambda allow_network=False: [deepcopy(genesis_entry)],
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.model_catalog.get_config",
        lambda: {"models": {"defaults": [_sample_local_entry()]}},
    )
    params = {
        "mode": "create",
        "model": {
            "model_id": "mm_11111111-1111-4111-8111-111111111111",
            "display_name": "Qwen VL Max",
            "purpose": "understanding",
            "capabilities": ["vision"],
            "source_model_id": "genesis_qwen-vl-max",
        },
    }
    hydrated = _hydrate_source_model_connection(params)
    model = hydrated["model"]
    assert "source_model_id" not in model
    conn = model["connection"]
    assert conn["protocol"] == "openai"
    assert conn["model_name"] == "qwen-vl-max"
    assert conn["api_base"] == "http://127.0.0.1:19199/api/genesis/model-proxy/v1"
    assert conn["api_key"] == "genesis-local-test-key"
    assert conn["vendor_key"] == "genesis-platform"
    assert conn["provider"] == "启元AI · 通义千问"
