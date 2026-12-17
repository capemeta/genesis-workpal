"""models.list must never wait on enterprise catalog network refresh."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_models_list_reads_enterprise_models_from_cache_only(monkeypatch):
    from jiuwenswarm.common.config_panel import models_handlers
    from jiuwenswarm.genesis_models import catalog

    local_model = {
        "model_id": "mdl_local",
        "model_client_config": {
            "model_name": "local",
            "api_base": "https://example.com/v1",
            "api_key": "local-key",
            "client_provider": "OpenAI",
        },
    }
    cached_enterprise_model = {
        "model_id": "genesis_enterprise_model",
        "alias": "Enterprise",
        "source": "genesis-platform",
        "is_default": False,
        "model_client_config": {
            "model_name": "enterprise_model",
            "api_base": "http://127.0.0.1:18080/v1",
            "api_key": "local-proxy-key",
            "client_provider": "OpenAI",
        },
        "model_config_obj": {},
        "genesis_meta": {"gateway_model_id": "enterprise_model"},
    }
    network_calls: list[bool] = []

    def fake_list_genesis_model_entries(*, allow_network: bool = True):
        network_calls.append(allow_network)
        if allow_network:
            raise AssertionError("models.list must not trigger enterprise network refresh")
        return [cached_enterprise_model]

    monkeypatch.setattr(models_handlers, "get_config", lambda: {"models": {"defaults": [], "groups": []}})
    monkeypatch.setattr(models_handlers, "get_default_models", lambda config: [local_model])
    monkeypatch.setattr(models_handlers, "raw_model_credential_references_by_id", lambda: {})
    monkeypatch.setattr(catalog, "list_genesis_model_entries", fake_list_genesis_model_entries)
    channel = SimpleNamespace(send_response=AsyncMock())

    await models_handlers.models_list_handler(channel, SimpleNamespace(), "req", {}, "session")

    response = channel.send_response.call_args.kwargs
    assert response["ok"] is True
    assert network_calls
    assert not any(network_calls)
    assert [row["model_id"] for row in response["payload"]["models"]] == [
        "mdl_local",
        "genesis_enterprise_model",
    ]
