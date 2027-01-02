"""Unit tests for Genesis enterprise model catalog, proxy, and config overlay."""

from __future__ import annotations

import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest

from jiuwenswarm.common import config as config_mod
from jiuwenswarm.common import paths as paths_mod
from jiuwenswarm.genesis_auth import config as genesis_config
from jiuwenswarm.genesis_auth.config import GenesisAuthConfig
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_auth.oidc import GenesisAuthService
from jiuwenswarm.genesis_auth.store import GenesisSessionRecord, GenesisSessionStore, GenesisUserProfile
from jiuwenswarm.genesis_models.catalog import (
    DEFAULT_GENESIS_MAX_OUTPUT_TOKENS,
    GENESIS_PLATFORM_MODEL_SOURCE,
    GenesisEnterpriseModel,
    GenesisModelCatalogService,
    build_genesis_model_entry,
    clear_genesis_models_cache,
    is_genesis_model_entry,
    resolve_genesis_default_max_tokens,
)
from jiuwenswarm.genesis_models.proxy import GenesisModelProxy, sanitize_gateway_chat_payload
from jiuwenswarm.genesis_models.proxy_state import (
    get_local_proxy_config,
    register_local_proxy,
    verify_local_proxy_key,
)
from jiuwenswarm.genesis_workbench import history_store


@pytest.fixture
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(paths_mod, "_workspace_base_dir", tmp_path)
    paths_mod.reset_path_caches()
    clear_genesis_models_cache()
    yield tmp_path
    clear_genesis_models_cache()
    paths_mod.reset_path_caches()


def _seed_authenticated_service(isolated_data_dir: Path) -> GenesisAuthService:
    store = GenesisSessionStore()
    cfg = genesis_config.save_genesis_auth_config(
        {
            "auth_issuer": "http://127.0.0.1:9000",
            "platform_base_url": "http://127.0.0.1:8000",
            "client_id": "genesis-workpal-native",
        },
    )
    session = GenesisSessionRecord(
        issuer=cfg.auth_issuer,
        client_id=cfg.client_id,
        access_token="workpal-live-token",
        refresh_token="workpal-refresh-token",
        id_token="",
        token_type="Bearer",
        scope="openid profile offline_access platform.models.invoke",
        expires_at=time.time() + 3600,
        obtained_at=time.time(),
        user=GenesisUserProfile(
            sub="user-1",
            username="alice",
            display_name="Alice Zhang",
            tenant_id="tenant-1",
            tenant_name="Acme Corp",
        ),
        platform_connected=True,
        model_gateway_ready=True,
    )
    store.save(session)
    return GenesisAuthService(store=store)


class _FakeHandler:
    def __init__(self, headers: dict[str, str] | None = None, command: str = "POST") -> None:
        self.headers = headers or {}
        self.command = command
        self.status: int | None = None
        self.response_headers: dict[str, str] = {}
        self.wfile = io.BytesIO()

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, key: str, value: str) -> None:
        self.response_headers[key] = value

    def end_headers(self) -> None:
        return None


def test_proxy_state_persists_and_verifies_key(isolated_data_dir: Path) -> None:
    base_url, key = register_local_proxy(host="127.0.0.1", port=19199)
    assert base_url == "http://127.0.0.1:19199/api/genesis/model-proxy/v1"
    assert len(key) >= 32
    assert verify_local_proxy_key(key) is True
    assert verify_local_proxy_key("wrong-key") is False

    loaded_url, loaded_key = get_local_proxy_config()
    assert loaded_url == base_url
    assert loaded_key == key


def test_catalog_sync_caches_models_and_quota(isolated_data_dir: Path) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.headers["Authorization"] == "Bearer workpal-live-token"
        if request.url.path == "/api/model-gateway/v1/models":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {
                            "id": "11111111-1111-1111-1111-111111111111",
                            "display_name": "Qwen3-Enterprise",
                            "is_default": True,
                            "supports_stream": True,
                            "supports_tools": True,
                            "context_window": 131072,
                            "created": 1700000000,
                            "owned_by": "enterprise",
                        },
                    ],
                },
            )
        if request.url.path == "/api/model-gateway/v1/quota":
            return httpx.Response(
                200,
                json={
                    "month": "2026-12",
                    "user_used_tokens": 12000,
                    "user_limit_tokens": 100000,
                    "tenant_used_tokens": 50000,
                    "tenant_limit_tokens": 1000000,
                    "unlimited": False,
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    catalog_service = GenesisModelCatalogService(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout),
    )

    first = catalog_service.get_catalog(force_refresh=False)
    assert first["authenticated"] is True
    assert first["gateway_ready"] is True
    assert len(first["models"]) == 1
    assert first["models"][0]["display_name"] == "Qwen3-Enterprise"
    assert first["quota"]["user_used_tokens"] == 12000
    assert calls == ["/api/model-gateway/v1/models", "/api/model-gateway/v1/quota"]

    # Second call within TTL hits disk cache without network calls.
    second = catalog_service.get_catalog(force_refresh=False)
    assert second["models"][0]["id"] == "11111111-1111-1111-1111-111111111111"
    assert len(calls) == 2

    # Force refresh hits Platform again.
    third = catalog_service.get_catalog(force_refresh=True)
    assert third["gateway_ready"] is True
    assert len(calls) == 4


def test_cache_only_models_and_history_do_not_wait_for_login_mutation(isolated_data_dir, monkeypatch):
    auth = _seed_authenticated_service(isolated_data_dir)
    monkeypatch.setattr(history_store, "get_genesis_auth_service", lambda: auth)
    service = GenesisModelCatalogService(
        auth_service=auth,
        http_client_factory=lambda _: pytest.fail("cache-only model list tried to use the network"),
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        with auth._session_mutation():
            owner = pool.submit(history_store.resolve_active_owner_key)
            models = pool.submit(service.list_runtime_entries, allow_network=False)
            assert owner.result(timeout=2) != "local-personal"
            assert models.result(timeout=2) == []


@pytest.mark.parametrize("field", ["issuer", "tenant_id", "platform_base_url", "auth_issuer"])
def test_cache_only_models_are_scoped_to_platform_and_account(isolated_data_dir, field):
    auth = _seed_authenticated_service(isolated_data_dir)
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, json={"data": [{"id": "test-model", "display_name": "Test model"}]},
    ))
    service = GenesisModelCatalogService(
        auth_service=auth,
        http_client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout),
    )
    assert service.get_catalog(force_refresh=True)["models"]
    assert len(service.list_runtime_entries(allow_network=False)) == 1

    if field in {"platform_base_url", "auth_issuer"}:
        # Bypass update_config's eager cache invalidation to exercise read-side validation.
        genesis_config.save_genesis_auth_config({field: "http://127.0.0.1:8001"})
    else:
        session = auth._store.load()
        if field == "issuer":
            auth._store.save(replace(session, issuer="http://127.0.0.1:9001"))
        else:
            auth._store.save(replace(session, user=replace(session.user, tenant_id="tenant-2")))
    assert service.list_runtime_entries(allow_network=False) == []


def test_catalog_handles_401_gracefully(isolated_data_dir: Path) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    cfg = auth_service.get_config()

    def auth_response(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={
                "authorization_endpoint": f"{cfg.auth_issuer}/oauth2/authorize",
                "token_endpoint": f"{cfg.auth_issuer}/oauth2/token",
            })
        return httpx.Response(401, json={"error": "invalid_client"})

    auth_transport = httpx.MockTransport(auth_response)
    auth_service._http_factory = lambda timeout: httpx.Client(transport=auth_transport, timeout=timeout)
    transport = httpx.MockTransport(lambda request: httpx.Response(401, json={"detail": "invalid audience"}))
    catalog_service = GenesisModelCatalogService(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout),
    )

    res = catalog_service.get_catalog(force_refresh=True)
    assert res["authenticated"] is True
    assert res["gateway_ready"] is False
    assert res["models"] == []
    assert res["error"]["code"] == "GATEWAY_UNAUTHORIZED"


def test_sanitize_gateway_chat_payload_enforces_strict_contract() -> None:
    raw = {
        "model": "11111111-1111-1111-1111-111111111111",
        "messages": [
            {"role": "system", "content": "Rule A", "extra_field": "drop-me"},
            {"role": "user", "content": [{"type": "text", "text": "Hello"}]},
            {"role": "system", "content": "Rule B"},
            {"role": "assistant", "content": None, "tool_calls": []},
        ],
        "stream": False,
        "stream_options": {"include_usage": True},
        "max_tokens": 512,
        "max_completion_tokens": 1024,
        "tool_choice": "auto",
        "parallel_tool_calls": True,
        "n": 3,
        "extra_body": {"secret": "must-strip"},
        "reasoning_effort": "high",
    }

    cleaned = sanitize_gateway_chat_payload(raw)
    assert "extra_body" not in cleaned
    assert "reasoning_effort" not in cleaned
    assert "stream_options" not in cleaned
    assert "max_tokens" not in cleaned
    assert cleaned["max_completion_tokens"] == 1024
    assert "tool_choice" not in cleaned
    assert "parallel_tool_calls" not in cleaned
    assert cleaned["n"] == 1

    msgs = cleaned["messages"]
    assert msgs[0] == {"role": "system", "content": "Rule A\n\nRule B"}
    assert msgs[1] == {"role": "user", "content": [{"type": "text", "text": "Hello"}]}
    assert msgs[2] == {"role": "assistant", "content": ""}


def test_proxy_rejects_invalid_local_key_and_forwards_valid_chat(isolated_data_dir: Path) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    _, local_key = register_local_proxy(host="127.0.0.1", port=19199)
    seen_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer workpal-live-token"
        seen_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-123",
                "object": "chat.completion",
                "model": "11111111-1111-1111-1111-111111111111",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"}],
            },
        )

    proxy = GenesisModelProxy(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )

    bad_handler = _FakeHandler(headers={"Authorization": "Bearer wrong"})
    proxy.handle_chat_completions(bad_handler, b'{"model":"m","messages":[]}')
    assert bad_handler.status == 401

    good_handler = _FakeHandler(headers={"Authorization": f"Bearer {local_key}"})
    raw_body = json.dumps(
        {
            "model": "11111111-1111-1111-1111-111111111111",
            "messages": [{"role": "user", "content": "ping"}],
            "stream": False,
            "unknown_extra": 123,
        },
    ).encode("utf-8")
    proxy.handle_chat_completions(good_handler, raw_body)
    assert good_handler.status == 200
    assert json.loads(good_handler.wfile.getvalue().decode("utf-8"))["choices"][0]["message"]["content"] == "Hi"
    assert "unknown_extra" not in seen_payloads[0]


def test_proxy_streams_sse_chunks(isolated_data_dir: Path) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    _, local_key = register_local_proxy(host="127.0.0.1", port=19199)

    sse_payload = (
        b'data: {"id":"c1","choices":[{"delta":{"content":"Hello"}}]}\n\n'
        b"data: [DONE]\n\n"
    )
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_payload),
    )
    proxy = GenesisModelProxy(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout),
    )

    stream_handler = _FakeHandler(headers={"Authorization": f"Bearer {local_key}"})
    body = json.dumps({"model": "m1", "messages": [{"role": "user", "content": "hi"}], "stream": True}).encode("utf-8")
    proxy.handle_chat_completions(stream_handler, body)
    assert stream_handler.status == 200
    assert stream_handler.response_headers["Content-Type"].startswith("text/event-stream")
    assert b"Hello" in stream_handler.wfile.getvalue()
    assert b"[DONE]" in stream_handler.wfile.getvalue()


def test_append_genesis_enterprise_models_preserves_local_models(
    isolated_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_entry = {
        "model_id": "local-1",
        "model_client_config": {"model_name": "gpt-4o", "api_base": "https://api.example.com", "api_key": "k"},
        "model_config_obj": {"model_name": "gpt-4o", "model_provider": "OpenAI"},
    }
    enterprise_entry = build_genesis_model_entry(
        GenesisEnterpriseModel(id="uuid-1", display_name="Org Qwen", is_default=True, context_window=65536),
        proxy_base_url="http://127.0.0.1:19199/api/genesis/model-proxy/v1",
        local_proxy_key="secret-key",
        tenant_name="Acme",
    )
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog.list_genesis_model_entries",
        lambda allow_network=False: [enterprise_entry],
    )

    merged = config_mod._append_genesis_enterprise_models([local_entry])
    assert len(merged) == 2
    assert merged[0]["model_id"] == "local-1"
    assert is_genesis_model_entry(merged[1]) is True
    assert merged[1]["source"] == GENESIS_PLATFORM_MODEL_SOURCE
    assert merged[1]["read_only"] is True
    assert merged[1]["alias"] == "Org Qwen"


def test_model_catalog_and_selection_resolver_compile_genesis_enterprise_model(
    isolated_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.common.model_selection import ModelSelection
    from jiuwenswarm.common.model_catalog import ModelCatalog
    from jiuwenswarm.common.model_errors import MODEL_SELECTION_FORBIDDEN, ModelSelectionError
    from jiuwenswarm.common.model_routing_registry import ModelSelectionResolver
    from jiuwenswarm.server.runtime.agent_adapter.model_factory import build_model_from_entry
    from jiuwenswarm.server.runtime.model_compiler_adapter import build_model_from_selection, compile_model_selection
    import inspect
    import openai

    enterprise_entry = build_genesis_model_entry(
        GenesisEnterpriseModel(
            id="11111111-1111-1111-1111-111111111111",
            display_name="Org Qwen",
            provider_code="tongyi_qianwen",
            provider_name="阿里云百炼",
            is_default=True,
            context_window=65536,
        ),
        proxy_base_url="http://127.0.0.1:19199/api/genesis/model-proxy/v1",
        local_proxy_key="secret-local-proxy-key",
        tenant_name="Acme",
    )
    assert enterprise_entry["genesis_meta"]["provider_code"] == "tongyi_qianwen"
    assert enterprise_entry["genesis_meta"]["provider_name"] == "阿里云百炼"
    assert enterprise_entry["genesis_meta"]["resource_scope"] == "tenant"

    personal_model = GenesisEnterpriseModel.from_dict(
        {
            "id": "22222222-2222-2222-2222-222222222222",
            "display_name": "My Qwen Coder",
            "provider_code": "tongyi_qianwen",
            "provider_name": "我的百炼",
            "resource_scope": "user",
            "owned_by": "user",
            "is_default": True,
        },
    )
    assert personal_model is not None
    personal_entry = build_genesis_model_entry(
        personal_model,
        proxy_base_url="http://127.0.0.1:19199/api/genesis/model-proxy/v1",
        local_proxy_key="secret-local-proxy-key",
        tenant_name="Acme",
    )
    assert personal_entry["genesis_meta"]["resource_scope"] == "user"
    assert personal_entry["genesis_meta"]["is_personal_default"] is True
    assert personal_entry["genesis_meta"]["is_org_default"] is False
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog.list_genesis_model_entries",
        lambda allow_network=False: [enterprise_entry],
    )

    catalog = ModelCatalog({"models": {"defaults": [], "groups": []}})
    public = catalog.list_public_models()
    assert len(public) == 1
    expected_id = "genesis_11111111-1111-1111-1111-111111111111"
    assert public[0]["model_id"] == expected_id
    assert ":" not in public[0]["model_id"]
    assert public[0]["source"] == GENESIS_PLATFORM_MODEL_SOURCE

    detail = catalog.get_public_model_detail(expected_id, include_api_key=True)
    assert detail["read_only"] is True
    assert "api_key" not in detail["model_client_config"]

    # Verify JiuwenSwarm wire selection string "model:<model_id>" parses with split(":", 2) without route_id collision.
    wire_ref = f"model:{expected_id}"
    kind, identifier, *route_parts = wire_ref.split(":", 2)
    selection = ModelSelection(type=kind, id=identifier, route_id=route_parts[0] if route_parts else None)
    assert selection.type == "model"
    assert selection.id == expected_id
    assert selection.route_id is None

    resolved = ModelSelectionResolver(catalog).resolve(selection)
    assert resolved.model_name == "11111111-1111-1111-1111-111111111111"
    assert resolved.api_base == "http://127.0.0.1:19199/api/genesis/model-proxy/v1"
    assert resolved.api_key == "secret-local-proxy-key"

    compiled = compile_model_selection(resolved)
    assert compiled.model_client_config.api_base == "http://127.0.0.1:19199/api/genesis/model-proxy/v1"

    # Regression: model_config_obj must never leak non-OpenAI kwargs (like model_provider / api_base / api_key)
    # into OpenAI AsyncCompletions.create(**params).
    valid_openai_params = set(inspect.signature(openai.resources.chat.completions.AsyncCompletions.create).parameters)
    for model_instance in (
        build_model_from_selection(resolved),
        build_model_from_entry(enterprise_entry["model_client_config"], enterprise_entry["model_config_obj"]),
    ):
        req_params = model_instance._client._build_request_params(
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            temperature=None,
            top_p=None,
            model=None,
            stop=None,
            max_tokens=None,
            stream=True,
        )
        unexpected = [key for key in req_params if key not in valid_openai_params]
        assert unexpected == [], f"Unexpected OpenAI SDK kwargs leaked: {unexpected}"
        assert req_params["model"] == "11111111-1111-1111-1111-111111111111"

    with pytest.raises(ModelSelectionError) as exc_info:
        config_mod._require_editable_model(catalog.snapshot, expected_id)
    assert exc_info.value.code == MODEL_SELECTION_FORBIDDEN


def test_build_models_defaults_filters_out_genesis_models(isolated_data_dir: Path) -> None:
    from jiuwenswarm.common.config_panel.models_handlers import build_models_defaults_from_frontend

    items = [
        {
            "model_name": "gpt-4o",
            "api_base": "https://api.openai.com/v1",
            "api_key": "sk-user",
            "model_provider": "OpenAI",
            "is_default": True,
        },
        {
            "model_id": "genesis_11111111-1111-1111-1111-111111111111",
            "model_name": "11111111-1111-1111-1111-111111111111",
            "api_base": "http://127.0.0.1:19199/api/genesis/model-proxy/v1",
            "api_key": "",
            "model_provider": "OpenAI",
            "source": GENESIS_PLATFORM_MODEL_SOURCE,
            "read_only": True,
        },
    ]
    defaults = build_models_defaults_from_frontend(items)
    assert len(defaults) == 1
    assert defaults[0]["model_client_config"]["model_name"] == "gpt-4o"


def test_sanitize_named_tool_choice_strips_extra_keys() -> None:
    raw = {
        "model": "11111111-1111-1111-1111-111111111111",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"type": "function", "function": {"name": "search", "description": "s"}}],
        "tool_choice": {"type": "function", "function": {"name": "search", "extra": "drop"}, "unknown": 1},
    }
    cleaned = sanitize_gateway_chat_payload(raw)
    assert cleaned["tool_choice"] == {"type": "function", "function": {"name": "search"}}


def test_proxy_emits_sse_error_when_stream_breaks_midway(isolated_data_dir: Path) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    _, local_key = register_local_proxy(host="127.0.0.1", port=19199)

    class _FailingStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"id":"c1","choices":[{"delta":{"content":"part"}}]}\n\n'
            raise httpx.ReadTimeout("mid-stream timeout")

    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_FailingStream()),
    )
    proxy = GenesisModelProxy(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout),
    )

    stream_handler = _FakeHandler(headers={"Authorization": f"Bearer {local_key}"})
    body = json.dumps({"model": "m1", "messages": [{"role": "user", "content": "hi"}], "stream": True}).encode("utf-8")
    proxy.handle_chat_completions(stream_handler, body)
    assert stream_handler.status == 200
    assert stream_handler.response_headers.get("Connection") == "close"
    output = stream_handler.wfile.getvalue().decode("utf-8")
    assert "part" in output
    assert "upstream_timeout" in output
    assert "HTTP/1." not in output


def test_proxy_rotates_token_and_retries_once_on_401(isolated_data_dir: Path) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    _, local_key = register_local_proxy(host="127.0.0.1", port=19199)

    # Simulate another process already having rotated the session on disk when forced refresh runs,
    # OR auth_service.refresh_session returning a rotated access_token.
    original_refresh = auth_service.refresh_session

    def fake_refresh(
        force: bool = False,
        *,
        stale_access_token: str | None = None,
        probe_platform: bool | None = None,
        expected_identity: tuple[str, str, str, str, str] | None = None,
    ):
        current = auth_service._store.load()
        assert current is not None
        assert force is True
        assert stale_access_token == "workpal-live-token"
        assert probe_platform is False
        assert expected_identity == current.auth_identity
        current.access_token = "workpal-rotated-token"
        current.expires_at = time.time() + 7200
        auth_service._store.save(current)
        return current

    auth_service.refresh_session = fake_refresh  # type: ignore[method-assign]
    seen_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers["Authorization"])
        if request.headers["Authorization"] == "Bearer workpal-live-token":
            return httpx.Response(401, json={"error": {"code": "unauthorized"}})
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"id":"c2","choices":[{"delta":{"content":"Recovered"}}]}\n\ndata: [DONE]\n\n',
        )

    proxy = GenesisModelProxy(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )
    stream_handler = _FakeHandler(headers={"Authorization": f"Bearer {local_key}"})
    body = json.dumps({"model": "m1", "messages": [{"role": "user", "content": "hi"}], "stream": True}).encode("utf-8")
    proxy.handle_chat_completions(stream_handler, body)
    auth_service.refresh_session = original_refresh  # type: ignore[method-assign]

    assert seen_auth == ["Bearer workpal-live-token", "Bearer workpal-rotated-token"]
    assert stream_handler.status == 200
    assert b"Recovered" in stream_handler.wfile.getvalue()


def test_proxy_reports_auth_outage_as_retryable(isolated_data_dir: Path) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)

    def refresh_unavailable(**_kwargs: Any) -> GenesisSessionRecord:
        raise GenesisAuthError(code="AUTH_UNREACHABLE", message="暂时不可用", http_status=503)

    auth_service.refresh_session = refresh_unavailable
    _, local_key = register_local_proxy(host="127.0.0.1", port=19199)
    transport = httpx.MockTransport(lambda _request: httpx.Response(401))
    proxy = GenesisModelProxy(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout),
    )
    handler = _FakeHandler(headers={"Authorization": f"Bearer {local_key}"})

    proxy.handle_models_list(handler)

    assert handler.status == 503
    assert json.loads(handler.wfile.getvalue())["error"]["type"] == "api_error"
    assert auth_service.get_status()["authenticated"]


def test_proxy_does_not_retry_with_a_replacement_login(isolated_data_dir: Path) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    access_tokens: list[str] = []

    def account_changed(request: httpx.Request) -> httpx.Response:
        access_tokens.append(request.headers["Authorization"])
        current = auth_service._store.load()
        assert current is not None
        current.access_token = "replacement-access"
        current.login_generation = "new-login"
        auth_service._store.save(current)
        return httpx.Response(401)

    _, local_key = register_local_proxy(host="127.0.0.1", port=19199)
    transport = httpx.MockTransport(account_changed)
    proxy = GenesisModelProxy(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout),
    )
    handler = _FakeHandler(headers={"Authorization": f"Bearer {local_key}"})

    proxy.handle_models_list(handler)

    assert handler.status == 401
    assert access_tokens == ["Bearer workpal-live-token"]
    assert auth_service.get_valid_access_token() == "replacement-access"


def test_cross_process_stale_token_check_prevents_duplicate_refresh_call(isolated_data_dir: Path) -> None:
    store = GenesisSessionStore()
    cfg = genesis_config.save_genesis_auth_config(
        {
            "auth_issuer": "http://127.0.0.1:9000",
            "platform_base_url": "http://127.0.0.1:8000",
            "client_id": "genesis-workpal-native",
        },
    )
    # Disk already contains token B (rotated by another WorkPal process).
    store.save(
        GenesisSessionRecord(
            issuer=cfg.auth_issuer,
            client_id=cfg.client_id,
            access_token="token-B-fresh",
            refresh_token="rt-B",
            expires_at=time.time() + 7200,
            obtained_at=time.time(),
            user=GenesisUserProfile(sub="u1", display_name="Alice"),
        ),
    )
    http_calls = 0

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(500)

    service = GenesisAuthService(
        store=store,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(fail_if_called), timeout=timeout),
    )
    result = service.refresh_session(force=True, stale_access_token="token-A-old")
    assert result.access_token == "token-B-fresh"
    assert http_calls == 0


def test_proactive_refresh_falls_back_to_unexpired_token_on_auth_outage(isolated_data_dir: Path) -> None:
    store = GenesisSessionStore()
    cfg = genesis_config.save_genesis_auth_config(
        {
            "auth_issuer": "http://127.0.0.1:9000",
            "platform_base_url": "http://127.0.0.1:8000",
            "client_id": "genesis-workpal-native",
        },
    )
    now = time.time()
    # Token obtained 117 min ago, expires in 3 min -> inside 5 min proactive window, but still unexpired!
    store.save(
        GenesisSessionRecord(
            issuer=cfg.auth_issuer,
            client_id=cfg.client_id,
            access_token="still-valid-3m-token",
            refresh_token="rt-1",
            obtained_at=now - 7020,
            expires_at=now + 180,
            user=GenesisUserProfile(sub="u1", display_name="Alice"),
        ),
    )

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("auth server restarting")

    service = GenesisAuthService(
        store=store,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(unreachable), timeout=timeout),
    )
    token = service.get_valid_access_token()
    assert token == "still-valid-3m-token"
    assert store.load() is not None


def test_fast_path_refresh_persists_rotated_token_without_platform_probes(isolated_data_dir: Path) -> None:
    store = GenesisSessionStore()
    cfg = genesis_config.save_genesis_auth_config(
        {
            "auth_issuer": "http://127.0.0.1:9000",
            "platform_base_url": "http://127.0.0.1:8000",
            "client_id": "genesis-workpal-native",
        },
    )
    now = time.time()
    store.save(
        GenesisSessionRecord(
            issuer=cfg.auth_issuer,
            client_id=cfg.client_id,
            access_token="expired-token",
            refresh_token="rt-old",
            obtained_at=now - 7300,
            expires_at=now - 10,
            user=GenesisUserProfile(sub="u1", display_name="Alice"),
        ),
    )
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": cfg.auth_issuer,
                    "authorization_endpoint": f"{cfg.auth_issuer}/oauth2/authorize",
                    "token_endpoint": f"{cfg.auth_issuer}/oauth2/token",
                },
            )
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(
                200,
                json={
                    "access_token": "fresh-2h-token",
                    "refresh_token": "rt-new-rotated",
                    "token_type": "Bearer",
                    "expires_in": 7200,
                },
            )
        raise AssertionError(f"Unexpected probe request during fast-path refresh: {request.url}")

    service = GenesisAuthService(
        store=store,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )
    token = service.get_valid_access_token()
    assert token == "fresh-2h-token"
    persisted = store.load()
    assert persisted is not None
    assert persisted.access_token == "fresh-2h-token"
    assert persisted.refresh_token == "rt-new-rotated"
    assert all("8000" not in u for u in seen_urls)


def test_catalog_403_governance_wakeup_triggers_verifying_and_returns_not_ready(
    isolated_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    wakeup_reasons: list[str] = []

    monkeypatch.setattr(
        "jiuwenswarm.genesis_governance.remote.notify_agent_session_changed",
        lambda reason="": wakeup_reasons.append(reason) or True,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/model-gateway/v1/models":
            return httpx.Response(
                403,
                headers={"X-WorkPal-Governance-Required": "1"},
                json={"code": "GOVERNANCE_ENROLLMENT_REQUIRED", "detail": "需要完成终端受管流协商"},
            )
        return httpx.Response(404)

    catalog_service = GenesisModelCatalogService(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )
    res = catalog_service.get_catalog(force_refresh=True)
    assert res["gateway_ready"] is False
    assert res["error"]["code"] == "GOVERNANCE_NOT_READY"
    assert wakeup_reasons == ["wakeup"]
    persisted = auth_service._store.load()
    assert persisted is not None
    assert persisted.governance_session_mode == "verifying"
    assert persisted.governance_pending is True


def test_catalog_403_preserves_safe_upstream_reason_and_filters_paths(
    isolated_data_dir: Path,
) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)

    def reason_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={"code": "MODEL_GATEWAY_DISABLED", "detail": "租户未开通企业模型网关"},
        )

    catalog_service = GenesisModelCatalogService(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(reason_handler), timeout=timeout),
    )
    res = catalog_service.get_catalog(force_refresh=True)
    assert res["error"]["code"] == "GATEWAY_FORBIDDEN"
    assert "租户未开通企业模型网关" in res["error"]["hint"]
    assert "MODEL_GATEWAY_DISABLED" in res["error"]["hint"]

    def path_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={"code": "DENIED", "detail": "C:\\Users\\secret\\config.json"},
        )

    catalog_service2 = GenesisModelCatalogService(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(path_handler), timeout=timeout),
    )
    res2 = catalog_service2.get_catalog(force_refresh=True)
    assert res2["error"]["code"] == "GATEWAY_FORBIDDEN"
    assert "C:\\Users" not in res2["error"]["hint"]
    assert "DENIED" in res2["error"]["hint"]


def test_oidc_probe_403_governance_wakeup_does_not_claim_gateway_unconfigured(
    isolated_data_dir: Path,
) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    cfg = auth_service.get_config()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/api/model-gateway/v1/models":
            return httpx.Response(
                403,
                headers={"X-WorkPal-Governance-Required": "1"},
                json={"code": "GOVERNANCE_ENROLLMENT_REQUIRED"},
            )
        return httpx.Response(404)

    probe_service = GenesisAuthService(
        store=auth_service._store,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )
    ok, msg, gw_ready, degraded, _ = probe_service._probe_platform_after_login(
        cfg,
        "workpal-live-token",
        include_models=True,
    )
    assert ok is True
    assert msg == "启元平台连接正常"
    assert gw_ready is False
    assert degraded is False


def test_catalog_sanitizes_billing_badge_and_preserves_quota_billing(
    isolated_data_dir: Path,
) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/model-gateway/v1/models":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {
                            "id": "ent-ds",
                            "display_name": "DeepSeek-V3",
                            "resource_scope": "tenant",
                            "owned_by": "enterprise",
                            "billing_badge": {
                                "pricing_source": "tenant_override",
                                "billing_mode": "token",
                                "multiplier_bps": 1800,
                                "multiplier_label": "0.18x",
                                "multiplier_source": "auto",
                                "promo_label": "闲时5折",
                                "tone": "emerald",
                                "is_free": False,
                                "is_priced": True,
                                "credit_unit_name": "积分",
                                "base_multiplier_bps": 3500,
                                "base_multiplier_label": "0.35x",
                                "price_status": "discounted",
                                "promo_detail": "生效时段：每日 00:00–08:00",
                                "schedule_hint": "每日 00:00–08:00 闲时5折（约 0.18x）",
                                "input_micros": 2_000_000,  # must be stripped by whitelist
                                "base_currency": "CNY",  # must be stripped by whitelist
                            },
                        },
                        {
                            "id": "my-gpt",
                            "display_name": "My Key Model",
                            "resource_scope": "user",
                            "owned_by": "user",
                            "billing_badge": {
                                "pricing_source": "tenant_override",
                                "multiplier_bps": 10000,
                                "multiplier_label": "1x",
                                "is_priced": True,
                            },
                        },
                    ],
                },
            )
        if request.url.path == "/api/model-gateway/v1/quota":
            return httpx.Response(
                200,
                json={
                    "period": "2026-12",
                    "reset_at": "2027-01-01T00:00:00+08:00",
                    "user_used_tokens": 120_000,
                    "user_limit_tokens": 1_000_000,
                    "user_remaining_tokens": 880_000,
                    "tenant_used_tokens": None,
                    "tenant_limit_tokens": None,
                    "tenant_remaining_tokens": None,
                    "billing": {
                        "period_key": "2026-12",
                        "accounting_mode": "credits",
                        "display_mode": "credits_only",
                        "credit_unit_name": "积分",
                        "show_currency": False,
                        "show_credits": True,
                        "base_currency": None,
                        "month_cost_micros": None,
                        "today_cost_micros": None,
                        "month_credit_micros": 128_000_000,
                        "today_credit_micros": 24_000_000,
                        "allowances": [
                            {
                                "id": "allow-1",
                                "name": "月度体验积分",
                                "scope_label": "个人独享",
                                "unit": "credit_micros",
                                "total_amount": 500_000_000,
                                "used_amount": 100_000_000,
                                "remaining_amount": 400_000_000,
                                "reset_window": "monthly",
                                "expires_at": None,
                            }
                        ],
                        "top_models": [
                            {
                                "tenant_model_id": "ent-ds",
                                "display_name": "DeepSeek-V3",
                                "multiplier_label": "0.25x",
                                "multiplier_bps": 2500,
                                "credit_micros": 128_000_000,
                                "cost_micros": None,
                                "share_pct": 100.0,
                            }
                        ],
                    },
                },
            )
        return httpx.Response(404)

    svc = GenesisModelCatalogService(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )
    catalog = svc.get_catalog(force_refresh=True)
    assert catalog["gateway_ready"] is True
    assert len(catalog["models"]) == 2

    ent_model = catalog["models"][0]
    badge = ent_model["billing_badge"]
    assert badge["multiplier_label"] == "0.18x"
    assert badge["multiplier_source"] == "auto"
    assert badge["promo_label"] == "闲时5折"
    assert badge["base_multiplier_bps"] == 3500
    assert badge["base_multiplier_label"] == "0.35x"
    assert badge["price_status"] == "discounted"
    assert badge["promo_detail"] == "生效时段：每日 00:00–08:00"
    assert badge["schedule_hint"] == "每日 00:00–08:00 闲时5折（约 0.18x）"
    assert "input_micros" not in badge
    assert "base_currency" not in badge

    # Personal model never carries enterprise billing badge
    personal_model = catalog["models"][1]
    assert personal_model["billing_badge"] is None

    # Quota billing summary preserved intact
    assert catalog["quota"]["billing"]["month_credit_micros"] == 128_000_000
    assert catalog["quota"]["billing"]["today_credit_micros"] == 24_000_000
    assert catalog["quota"]["billing"]["base_currency"] is None
    assert len(catalog["quota"]["billing"]["allowances"]) == 1
    assert catalog["quota"]["billing"]["top_models"][0]["display_name"] == "DeepSeek-V3"

    # Runtime entry overlays billing_badge into genesis_meta
    parsed = GenesisEnterpriseModel.from_dict(ent_model)
    assert parsed is not None
    runtime_entry = build_genesis_model_entry(
        parsed,
        proxy_base_url="http://127.0.0.1:19199/api/genesis/model-proxy/v1",
        local_proxy_key="k" * 32,
        tenant_name="Acme Corp",
    )
    assert runtime_entry["genesis_meta"]["billing_badge"]["multiplier_label"] == "0.18x"
    assert runtime_entry["genesis_meta"]["billing_badge"]["base_multiplier_label"] == "0.35x"
    assert runtime_entry["genesis_meta"]["billing_badge"]["price_status"] == "discounted"


def test_refresh_quota_only_skips_models_and_preserves_scoped_windows(
    isolated_data_dir: Path,
) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    called_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_paths.append(request.url.path)
        if request.url.path == "/api/model-gateway/v1/quota":
            return httpx.Response(
                200,
                json={
                    "period": "2026-12",
                    "reset_at": "2027-01-01T00:00:00+08:00",
                    "user_used_tokens": 50_000,
                    "user_limit_tokens": None,
                    "user_remaining_tokens": None,
                    "tenant_used_tokens": None,
                    "tenant_limit_tokens": None,
                    "tenant_remaining_tokens": None,
                    "has_personal_limits": True,
                    "windows": [],
                    "scoped_windows": [
                        {
                            "model_scope_type": "all_enterprise",
                            "metric_type": "credit_micros",
                            "window_type": "monthly",
                            "window_key": "2026-12",
                            "used_tokens": 300_000_000,
                            "base_limit_tokens": 1_000_000_000,
                            "effective_limit_tokens": 1_000_000_000,
                            "remaining_tokens": 700_000_000,
                            "exceed_action": "degrade",
                            "status": "normal",
                        }
                    ],
                },
            )
        raise AssertionError(f"refresh_quota_only must not call {request.url.path}")

    svc = GenesisModelCatalogService(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )
    res = svc.refresh_quota_only()
    assert res["authenticated"] is True
    assert called_paths == ["/api/model-gateway/v1/quota"]
    assert res["quota"]["scoped_windows"][0]["metric_type"] == "credit_micros"
    assert res["quota"]["scoped_windows"][0]["remaining_tokens"] == 700_000_000
    assert res["quota"]["scoped_windows"][0]["exceed_action"] == "degrade"


def test_usage_proxy_service_and_router_endpoints(
    isolated_data_dir: Path,
) -> None:
    from io import BytesIO
    from urllib.parse import urlparse

    from jiuwenswarm.genesis_models.router import dispatch_genesis_models_request
    from jiuwenswarm.genesis_models.usage import GenesisUsageProxyService

    auth_service = _seed_authenticated_service(isolated_data_dir)
    seen: list[tuple[str, str]] = []
    req_id = "11111111-2222-3333-4444-555555555555"

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/api/model-gateway/v1/usage/query":
            return httpx.Response(200, json={"data": {"meta": {"pool": "enterprise"}, "summary": None, "series": [], "ranking": {"group_by": "model", "items": [], "next_cursor": None}}})
        if request.method == "GET" and request.url.path == "/api/model-gateway/v1/quota/requests":
            return httpx.Response(200, json={"data": {"items": [{"id": req_id, "status": "pending"}], "total": 1, "page": 1, "page_size": 20}})
        if request.method == "POST" and request.url.path == "/api/model-gateway/v1/quota/requests":
            return httpx.Response(200, json={"data": {"id": req_id, "status": "pending"}})
        if request.method == "POST" and request.url.path == f"/api/model-gateway/v1/quota/requests/{req_id}/cancel":
            return httpx.Response(200, json={"data": {"id": req_id, "status": "cancelled"}})
        return httpx.Response(404)

    usage_svc = GenesisUsageProxyService(
        auth_service=auth_service,
        http_client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )

    # Reject non-UUID cancel path safely before touching upstream
    bad_status, bad_payload = usage_svc.cancel_quota_request("../etc/passwd")
    assert bad_status == 400
    assert bad_payload["error"]["code"] == "invalid_request"

    class _FakeHandler:
        def __init__(self, method: str, body: bytes = b"") -> None:
            self.command = method
            self.headers = {"Content-Length": str(len(body))}
            self.rfile = BytesIO(body)
            self.wfile = BytesIO()
            self.status: int | None = None
            self.out_headers: dict[str, str] = {}

        def send_response(self, status: int) -> None:
            self.status = status

        def send_header(self, k: str, v: str) -> None:
            self.out_headers[k] = v

        def end_headers(self) -> None:
            pass

    h1 = _FakeHandler("POST", b'{"start_date":"2026-12-24","end_date":"2026-12-31","group_by":"model","pool":"enterprise"}')
    assert dispatch_genesis_models_request(h1, urlparse("/api/genesis/models/usage/query"), usage_service=usage_svc)
    assert h1.status == 200

    h2 = _FakeHandler("GET")
    assert dispatch_genesis_models_request(h2, urlparse("/api/genesis/models/quota/requests?page=1&page_size=10"), usage_service=usage_svc)
    assert h2.status == 200

    h3 = _FakeHandler("POST", b'{"window_type":"monthly","metric_type":"credit_micros","requested_amount":500000000,"reason":"project sprint"}')
    assert dispatch_genesis_models_request(h3, urlparse("/api/genesis/models/quota/requests"), usage_service=usage_svc)
    assert h3.status == 200

    h4 = _FakeHandler("POST")
    assert dispatch_genesis_models_request(h4, urlparse(f"/api/genesis/models/quota/requests/{req_id}/cancel"), usage_service=usage_svc)
    assert h4.status == 200

    assert seen == [
        ("POST", "/api/model-gateway/v1/usage/query"),
        ("GET", "/api/model-gateway/v1/quota/requests"),
        ("POST", "/api/model-gateway/v1/quota/requests"),
        ("POST", f"/api/model-gateway/v1/quota/requests/{req_id}/cancel"),
    ]


@pytest.mark.parametrize(
    ("model_type", "context_window", "max_input_tokens", "max_output_tokens", "expected"),
    [
        ("chat", 1_048_576, None, 393_216, DEFAULT_GENESIS_MAX_OUTPUT_TOKENS),
        ("chat", 131_072, None, 65_536, DEFAULT_GENESIS_MAX_OUTPUT_TOKENS),
        ("chat", 131_072, None, 16_384, 16_384),
        ("chat", 65_536, None, 8_192, 8_192),
        ("chat", 65_536, None, 65_536, 16_384),
        ("chat", 32_768, None, 32_768, 8_192),
        ("chat", 8_192, None, 4_096, 2_048),
        ("chat", 2_048, None, 2_048, 1_024),
        ("chat", 8_192, None, 1_024, 1_024),
        ("chat", 131_072, 100_000, 65_536, 31_072),
        ("chat", 131_072, 98_304, 65_536, DEFAULT_GENESIS_MAX_OUTPUT_TOKENS),
        ("chat", 32_768, 32_768, 16_384, 16_384),
        ("chat", None, None, 393_216, DEFAULT_GENESIS_MAX_OUTPUT_TOKENS),
        ("chat", 131_072, None, None, None),
        ("vision", 131_072, None, 65_536, DEFAULT_GENESIS_MAX_OUTPUT_TOKENS),
        ("image", 131_072, None, 65_536, None),
        ("video", 131_072, None, 65_536, None),
    ],
)
def test_resolve_genesis_default_max_tokens_policy(
    model_type: str,
    context_window: int | None,
    max_input_tokens: int | None,
    max_output_tokens: int | None,
    expected: int | None,
) -> None:
    model = GenesisEnterpriseModel(
        id="m-policy",
        display_name="Policy Model",
        model_type=model_type,
        context_window=context_window,
        max_input_tokens=max_input_tokens,
        max_output_tokens=max_output_tokens,
    )
    assert resolve_genesis_default_max_tokens(model) == expected


def test_genesis_model_from_dict_rejects_boolean_token_limits() -> None:
    parsed = GenesisEnterpriseModel.from_dict(
        {
            "id": "m-bool",
            "display_name": "Bool Guard",
            "context_window": True,
            "max_input_tokens": True,
            "max_output_tokens": True,
        },
    )
    assert parsed is not None
    assert parsed.context_window is None
    assert parsed.max_input_tokens is None
    assert parsed.max_output_tokens is None
    entry = build_genesis_model_entry(
        parsed,
        proxy_base_url="http://127.0.0.1:19199/api/genesis/model-proxy/v1",
        local_proxy_key="k" * 32,
    )
    assert "context_window" not in entry["model_config_obj"]
    assert "max_tokens" not in entry["model_config_obj"]


def test_genesis_model_default_max_tokens_propagates_end_to_end_and_allows_explicit_override(
    isolated_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.common.model_selection import ModelSelection
    from jiuwenswarm.common.model_catalog import ModelCatalog
    from jiuwenswarm.common.model_routing_registry import ModelSelectionResolver
    from jiuwenswarm.server.runtime.agent_adapter.model_factory import build_model_from_entry
    from jiuwenswarm.server.runtime.model_compiler_adapter import build_model_from_selection

    parsed = GenesisEnterpriseModel.from_dict(
        {
            "id": "0d397ea6-7636-454d-9d7f-7323a68bdcfb",
            "display_name": "DeepSeek-Flash",
            "provider_code": "minimax",
            "provider_name": "MiniMax",
            "context_window": 1_048_576,
            "max_output_tokens": 393_216,
            "supports_reasoning": True,
            "reasoning_mode": "custom",
        },
    )
    assert parsed is not None

    entry = build_genesis_model_entry(
        parsed,
        proxy_base_url="http://127.0.0.1:19199/api/genesis/model-proxy/v1",
        local_proxy_key="secret-local-proxy-key",
        tenant_name="Acme Corp",
    )
    assert entry["model_config_obj"] == {
        "context_window": 1_048_576,
        "max_tokens": DEFAULT_GENESIS_MAX_OUTPUT_TOKENS,
    }
    assert entry["genesis_meta"]["max_output_tokens"] == 393_216

    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog.list_genesis_model_entries",
        lambda allow_network=False: [entry],
    )
    catalog = ModelCatalog({"models": {"defaults": [], "groups": []}})
    resolved = ModelSelectionResolver(catalog).resolve(
        ModelSelection(type="model", id=entry["model_id"]),
    )

    for model_instance in (
        build_model_from_selection(resolved),
        build_model_from_entry(entry["model_client_config"], entry["model_config_obj"]),
    ):
        default_params = model_instance._client._build_request_params(
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            temperature=None,
            top_p=None,
            model=None,
            stop=None,
            max_tokens=None,
            stream=True,
        )
        assert default_params["max_tokens"] == DEFAULT_GENESIS_MAX_OUTPUT_TOKENS
        sanitized = sanitize_gateway_chat_payload(default_params)
        assert sanitized["max_tokens"] == DEFAULT_GENESIS_MAX_OUTPUT_TOKENS

        override_params = model_instance._client._build_request_params(
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            temperature=None,
            top_p=None,
            model=None,
            stop=None,
            max_tokens=16,
            stream=False,
        )
        assert override_params["max_tokens"] == 16


def test_catalog_surfaces_distinct_governance_gate_errors_and_skips_empty_filter(
    isolated_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth_service = _seed_authenticated_service(isolated_data_dir)
    filter_calls = {"count": 0}

    def _spy_filter(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
        filter_calls["count"] += 1
        return models

    monkeypatch.setattr("jiuwenswarm.genesis_governance.model_bridge.filter_managed_models", _spy_filter)
    catalog_service = GenesisModelCatalogService(
        auth_service=auth_service,
        http_client_factory=lambda _t: pytest.fail("should not hit model gateway when governance gate blocks"),
    )

    for gate_code, expected_phrase in (
        ("GOVERNANCE_REAUTH_REQUIRED", "重新登录"),
        ("GOVERNANCE_HANDSHAKING", "正在同步"),
        ("GOVERNANCE_NOTICE_REQUIRED", "告知"),
        ("GOVERNANCE_UPGRADE_REQUIRED", "升级"),
    ):
        monkeypatch.setattr(
            "jiuwenswarm.genesis_governance.model_bridge.managed_stream_headers",
            lambda code=gate_code: (True, {}, code),
        )
        res = catalog_service.get_catalog(force_refresh=True)
        assert res["authenticated"] is True
        assert res["gateway_ready"] is False
        assert res["models"] == []
        assert res["error"]["code"] == gate_code
        assert expected_phrase in res["error"]["message"] or expected_phrase in res["error"]["hint"]
    assert filter_calls["count"] == 0


