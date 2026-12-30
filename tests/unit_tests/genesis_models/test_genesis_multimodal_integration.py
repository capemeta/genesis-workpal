"""Unit tests for Genesis multimodal catalog, proxy, dynamic references, and tools (I-02 & I-03)."""

from __future__ import annotations

from pathlib import Path

import pytest
import requests
import yaml

from jiuwenswarm.common.multimodal_models import transition
from jiuwenswarm.common.multimodal_store import MultimodalStore
from jiuwenswarm.genesis_models.catalog import (
    GenesisEnterpriseModel,
    GenesisModelCatalogService,
    build_genesis_model_entry,
)
from jiuwenswarm.genesis_models.proxy import _normalize_content
from jiuwenswarm.genesis_models.proxy_headers import build_genesis_proxy_headers, is_genesis_proxy_url
from jiuwenswarm.server.personal_context.vision_config import resolve_vision_reference
from jiuwenswarm.server.runtime.gateway_adapter.multimodal_config_adapter import MultimodalConfigAdapter


def test_catalog_separates_chat_and_multimodal_pools_and_injects_supports_vision(monkeypatch):
    models = [
        GenesisEnterpriseModel(
            id="chat-vlm",
            display_name="Chat VLM",
            provider_code="minimax",
            provider_name="MiniMax",
            model_type="chat",
            capabilities=["chat", "vision"],
            supports_multimodal=True,
            supports_vision_input=True,
            is_default=True,
        ),
        GenesisEnterpriseModel(
            id="img-gen",
            display_name="Image Gen",
            provider_code="minimax",
            provider_name="MiniMax",
            model_type="image",
            capabilities=["image"],
            supports_multimodal=True,
            supports_reference_image=True,
        ),
        GenesisEnterpriseModel(
            id="vid-gen",
            display_name="Video Gen",
            provider_code="minimax",
            provider_name="MiniMax",
            model_type="video",
            capabilities=["video"],
            supports_multimodal=True,
        ),
        GenesisEnterpriseModel(
            id="vis-only",
            display_name="Vision Only",
            provider_code="qwen",
            provider_name="Qwen",
            model_type="vision",
            capabilities=["vision"],
            supports_multimodal=True,
            supports_vision_input=True,
        ),
    ]

    class _FakeAuth:
        def get_status(self, *, migrate_legacy: bool = True):
            return {
                "authenticated": True,
                "session": {
                    "issuer": "http://auth",
                    "user": {"sub": "u1", "tenant_id": "t1", "tenant_name": "Acme"},
                },
            }

        def get_config(self):
            return type("Cfg", (), {"auth_issuer": "http://auth", "platform_base_url": "http://platform"})()

    service = GenesisModelCatalogService(auth_service=_FakeAuth())  # type: ignore[arg-type]
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog.get_local_proxy_config",
        lambda: ("http://127.0.0.1:18080/api/genesis/model-proxy/v1", "proxy-secret"),
    )
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog._read_disk_cache",
        lambda: {
            "authenticated": True,
            "tenant_name": "Acme",
            "user_sub": "u1",
            "tenant_id": "t1",
            "issuer": "http://auth",
            "platform_base_url": "http://platform",
            "deployment_id": "",
            "login_ref": "",
            "policy_revision": 0,
            "models": [m.to_dict() for m in models],
        },
    )

    chat_entries = service.list_runtime_entries(allow_network=False)
    assert [e["model_id"] for e in chat_entries] == ["genesis_chat-vlm"]
    assert chat_entries[0]["model_client_config"]["supports_vision"] is True
    assert chat_entries[0]["genesis_meta"]["model_type"] == "chat"

    mm_entries = service.list_multimodal_runtime_entries(allow_network=False)
    assert {e["model_id"] for e in mm_entries} == {"genesis_img-gen", "genesis_vid-gen", "genesis_vis-only"}

    by_id = service.get_runtime_entry_by_id("genesis_img-gen", allow_network=False)
    assert by_id is not None
    assert by_id["genesis_meta"]["model_type"] == "image"
    assert by_id["genesis_meta"]["supports_reference_image"] is True

    direct_entry = build_genesis_model_entry(
        models[0],
        proxy_base_url="http://127.0.0.1:18080/api/genesis/model-proxy/v1",
        local_proxy_key="proxy-secret",
        tenant_name="Acme",
    )
    assert direct_entry["model_client_config"]["supports_vision"] is True


def test_proxy_normalize_content_preserves_video_url_and_drops_unknown():
    parts = [
        {"type": "text", "text": "describe"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
        {"type": "video_url", "video_url": {"url": "data:video/mp4;base64,AA=="}},
        {"type": "input_audio", "input_audio": {"data": "AA==", "format": "mp3"}},
        {"type": "bogus_part", "foo": "bar"},
    ]
    normalized = _normalize_content(parts)
    assert [p["type"] for p in normalized] == ["text", "image_url", "video_url", "input_audio"]


def test_proxy_headers_detects_local_proxy_and_mints_handle(monkeypatch):
    assert is_genesis_proxy_url("http://127.0.0.1:18080/api/genesis/model-proxy/v1") is True
    assert is_genesis_proxy_url("http://127.0.0.1:18080/api/genesis/model-proxy/v1/images/generations") is True
    assert is_genesis_proxy_url("https://api.openai.com/v1") is False

    counter = {"n": 0}

    def _mint(*, target_model: str, purpose: str):
        counter["n"] += 1
        return f"handle-{counter['n']}-{target_model}-{purpose}"

    monkeypatch.setattr("jiuwenswarm.genesis_models.proxy_headers.current_model_handle", _mint)
    h1 = build_genesis_proxy_headers(
        "http://127.0.0.1:18080/api/genesis/model-proxy/v1", target_model="m1", purpose="vision",
    )
    h2 = build_genesis_proxy_headers(
        "http://127.0.0.1:18080/api/genesis/model-proxy/v1", target_model="m1", purpose="vision",
    )
    assert h1["X-WorkPal-Local-Call"] == "handle-1-m1-vision"
    assert h2["X-WorkPal-Local-Call"] == "handle-2-m1-vision"
    assert build_genesis_proxy_headers("https://api.openai.com/v1", target_model="m1") == {}


def test_multimodal_auto_managed_bind_and_gc():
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
    payload1 = {
        "model_id": "mm_11111111-1111-4111-8111-111111111111",
        "display_name": "Genesis Vision A",
        "purpose": "understanding",
        "capabilities": ["vision"],
        "source_model_id": "genesis_m1",
        "auto_managed": True,
        "connection": {
            "provider": "OpenAI",
            "protocol": "openai",
            "api_base": "http://127.0.0.1:18080/api/genesis/model-proxy/v1",
            "api_key": "k",
            "model_name": "m1",
        },
    }
    state, res = transition(state, "tools.update", {
        "tool_id": "vision",
        "enabled": True,
        "source_model_payload": payload1,
    })
    assert res["changed"] is True
    assert state["tools"]["vision"]["enabled"] is True
    assert state["tools"]["vision"]["model_id"] == payload1["model_id"]
    assert len(state["models"]) == 1

    # Rebind vision to another auto_managed model -> old unreferenced auto_managed must be GC'd
    payload2 = {
        "model_id": "mm_22222222-2222-4222-8222-222222222222",
        "display_name": "Genesis Vision B",
        "purpose": "understanding",
        "capabilities": ["vision"],
        "source_model_id": "genesis_m2",
        "auto_managed": True,
        "connection": {
            "provider": "OpenAI",
            "protocol": "openai",
            "api_base": "http://127.0.0.1:18080/api/genesis/model-proxy/v1",
            "api_key": "k",
            "model_name": "m2",
        },
    }
    state, _ = transition(state, "tools.update", {
        "tool_id": "vision",
        "source_model_payload": payload2,
    })
    assert state["tools"]["vision"]["model_id"] == payload2["model_id"]
    assert [m["model_id"] for m in state["models"]] == [payload2["model_id"]]


def test_multimodal_store_dynamically_refreshes_local_and_genesis_references(tmp_path: Path, monkeypatch):
    cfg_path = tmp_path / "config.yaml"
    cfg_data = {
        "models": {
            "defaults": [
                {
                    "model_id": "mdl_local_1",
                    "alias": "Local Vision Updated",
                    "model_client_config": {
                        "client_provider": "OpenAI",
                        "api_base": "https://new-endpoint.example.com/v1",
                        "api_key": "sk-updated",
                        "model_name": "gpt-4o-mini",
                    },
                }
            ]
        },
        "multimodal": {
            "schema_version": 1,
            "vision_auto_enable_consumed": True,
            "models": [
                {
                    "model_id": "mm_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    "display_name": "Old Name",
                    "purpose": "understanding",
                    "capabilities": ["vision"],
                    "source_model_id": "mdl_local_1",
                    "auto_managed": False,
                    "connection": {
                        "provider": "OpenAI",
                        "protocol": "openai",
                        "api_base": "https://old-endpoint.example.com/v1",
                        "api_key": "sk-old",
                        "model_name": "old-model",
                    },
                },
                {
                    "model_id": "mm_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                    "display_name": "Missing Genesis",
                    "purpose": "generation",
                    "capabilities": ["visual_gen"],
                    "source_model_id": "genesis_removed_model",
                    "auto_managed": False,
                    "connection": {
                        "provider": "OpenAI",
                        "protocol": "genesis-platform",
                        "api_base": "http://127.0.0.1:9999/api/genesis/model-proxy/v1",
                        "api_key": "old-key",
                        "model_name": "removed_model",
                    },
                },
            ],
            "tools": {
                "vision": {"model_id": "mm_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "enabled": True},
                "audio": {"model_id": None, "enabled": False},
                "video": {"model_id": None, "enabled": False},
                "visual_gen": {"model_id": "mm_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", "enabled": False},
                "video_gen": {"model_id": None, "enabled": False},
            },
        },
    }
    cfg_path.write_text(yaml.safe_dump(cfg_data, sort_keys=False), encoding="utf-8")

    monkeypatch.setattr("jiuwenswarm.genesis_models.catalog.get_genesis_runtime_entry", lambda *_a, **_k: None)
    monkeypatch.setattr("jiuwenswarm.genesis_models.proxy_state.get_local_proxy_config", lambda: ("", ""))
    monkeypatch.setattr("jiuwenswarm.common.multimodal_store.get_config_file", lambda: cfg_path)

    store = MultimodalStore()
    snap = store.read()
    local_pub = next(m for m in snap["models"] if m["source_model_id"] == "mdl_local_1")
    assert local_pub["api_base"] == "https://new-endpoint.example.com/v1"
    assert local_pub["model_name"] == "gpt-4o-mini"
    assert local_pub["source_available"] is True

    missing_pub = next(m for m in snap["models"] if m["source_model_id"] == "genesis_removed_model")
    assert missing_pub["source_available"] is False


def test_multimodal_config_adapter_hydrates_genesis_generation_on_tools_update(monkeypatch):
    from jiuwenswarm.server.runtime.gateway_adapter.multimodal_config_adapter import (
        _hydrate_tools_update_source_model,
    )

    fake_entry = {
        "model_id": "genesis_img_1",
        "alias": "Genesis Image Studio",
        "model_client_config": {
            "client_provider": "OpenAI",
            "api_base": "http://127.0.0.1:18080/api/genesis/model-proxy/v1",
            "api_key": "proxy-secret",
            "model_name": "img_1",
        },
        "model_config_obj": {},
        "genesis_meta": {
            "gateway_model_id": "img_1",
            "model_type": "image",
            "capabilities": ["image"],
        },
    }

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.gateway_adapter.multimodal_config_adapter.get_genesis_runtime_entry",
        lambda mid, **_: fake_entry if mid == "genesis_img_1" else None,
    )

    hydrated = _hydrate_tools_update_source_model(
        {"tool_id": "visual_gen", "source_model_id": "genesis_img_1", "enabled": True}
    )
    assert "source_model_id" not in hydrated
    src_payload = hydrated["source_model_payload"]
    assert src_payload["purpose"] == "generation"
    assert src_payload["capabilities"] == ["visual_gen"]
    assert src_payload["auto_managed"] is True
    assert src_payload["source_model_id"] == "genesis_img_1"
    assert src_payload["connection"]["protocol"] == "genesis-platform"


def test_resolve_vision_reference_supports_genesis_dedicated_vision_model(monkeypatch):
    fake_entry = build_genesis_model_entry(
        GenesisEnterpriseModel(
            id="vis_dedicated",
            display_name="Genesis Vision Dedicated",
            provider_code="qwen",
            provider_name="Qwen",
            model_type="vision",
            capabilities=["vision"],
            supports_multimodal=True,
            supports_vision_input=True,
        ),
        proxy_base_url="http://127.0.0.1:18080/api/genesis/model-proxy/v1",
        local_proxy_key="proxy-secret",
        tenant_name="Acme",
    )

    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.catalog.get_genesis_runtime_entry",
        lambda mid, **_: fake_entry if mid == "genesis_vis_dedicated" else None,
    )

    resolved = resolve_vision_reference("genesis_vis_dedicated", swarm_config={}, models=[])
    assert resolved is not None
    assert resolved["model"] == "vis_dedicated"
    assert resolved["base_url"] == "http://127.0.0.1:18080/api/genesis/model-proxy/v1"
    assert resolved["model_client"]["supports_vision"] is True


def test_image_tool_inlines_remote_url_and_enforces_size_limit(monkeypatch):
    from jiuwenswarm.agents.harness.common.tools import image_tools

    class _FakeResp:
        def __init__(self, chunks):
            self.headers = {"content-type": "image/png"}
            self._chunks = chunks

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=65536):
            yield from self._chunks

    monkeypatch.setattr(requests, "get", lambda *a, **kw: _FakeResp([b"\x89PNG\r\n\x1a\nfake"]))
    data_url = image_tools._download_image_as_data_uri("https://example.com/pic.png")
    assert data_url.startswith("data:image/png;base64,")

    # Exceeding 10MB raises ValueError cleanly
    monkeypatch.setattr(requests, "get", lambda *a, **kw: _FakeResp([b"x" * (11 * 1024 * 1024)]))
    with pytest.raises(ValueError, match="10 MB"):
        image_tools._download_image_as_data_uri("https://example.com/huge.png")


def test_genesis_router_media_routes_and_input_validation():
    from io import BytesIO
    from urllib.parse import urlparse

    from jiuwenswarm.genesis_models.router import dispatch_genesis_models_request

    calls: list[tuple] = []

    class _FakeProxy:
        def handle_media_post(self, handler, body, *, upstream_subpath, purpose, timeout):
            calls.append(("POST", upstream_subpath, purpose, len(body)))
            handler.send_response(200)
            handler.end_headers()

        def handle_media_get(self, handler, *, upstream_subpath, query="", stream_binary=False):
            calls.append(("GET", upstream_subpath, query, stream_binary))
            handler.send_response(200)
            handler.end_headers()

    class _FakeHandler:
        def __init__(self, method: str, body: bytes = b""):
            self.command = method
            self.headers = {"Content-Length": str(len(body))}
            self.rfile = BytesIO(body)
            self.wfile = BytesIO()
            self.status = None

        def send_response(self, code):
            self.status = code

        def send_header(self, _k, _v):
            return None

        def end_headers(self):
            return None

    proxy = _FakeProxy()
    valid_uuid = "11111111-1111-4111-8111-111111111111"

    h1 = _FakeHandler("POST", b'{"model":"img1","prompt":"cat"}')
    assert dispatch_genesis_models_request(h1, urlparse("/api/genesis/model-proxy/v1/images/generations"), proxy=proxy) is True
    assert h1.status == 200

    h2 = _FakeHandler("POST", b'{"model":"vid1","prompt":"wave"}')
    assert dispatch_genesis_models_request(h2, urlparse("/api/genesis/model-proxy/v1/videos"), proxy=proxy) is True
    assert h2.status == 200

    h3 = _FakeHandler("GET")
    assert dispatch_genesis_models_request(h3, urlparse(f"/api/genesis/model-proxy/v1/videos/{valid_uuid}/content?index=0"), proxy=proxy) is True
    assert h3.status == 200

    # Invalid index query rejected with 400
    h_bad_idx = _FakeHandler("GET")
    assert dispatch_genesis_models_request(h_bad_idx, urlparse(f"/api/genesis/model-proxy/v1/videos/{valid_uuid}/content?index=abc"), proxy=proxy) is True
    assert h_bad_idx.status == 400

    # Non-UUID path rejected with 404 (no path traversal)
    h_bad_id = _FakeHandler("GET")
    assert dispatch_genesis_models_request(h_bad_id, urlparse("/api/genesis/model-proxy/v1/videos/../secret"), proxy=proxy) is True
    assert h_bad_id.status == 404

    assert calls == [
        ("POST", "/images/generations", "image_gen", 31),
        ("POST", "/videos", "video_gen", 32),
        ("GET", f"/videos/{valid_uuid}/content", "index=0", True),
    ]


@pytest.mark.asyncio
async def test_genesis_gen_toolkits_video_transient_poll_recovery(tmp_path: Path, monkeypatch):
    import httpx
    from jiuwenswarm.agents.harness.common.tools import gen_toolkits

    tid = "22222222-2222-4222-8222-222222222222"
    poll_attempts = {"n": 0}
    downloaded_urls: list[str] = []

    class _FakeResp:
        def __init__(self, status_code: int, json_data=None, chunks=None):
            self.status_code = status_code
            self._json = json_data
            self._chunks = chunks or []
            self.text = ""

        def json(self):
            return self._json

        async def aread(self):
            return b""

        async def aiter_bytes(self, chunk_size=65536):
            for chunk in self._chunks:
                yield chunk

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            return _FakeResp(200, {"id": tid, "status": "queued", "assets": []})

        async def get(self, url, headers=None):
            poll_attempts["n"] += 1
            if poll_attempts["n"] == 1:
                raise httpx.ReadTimeout("temporary blip")
            return _FakeResp(200, {"id": tid, "status": "completed", "assets": [{"mime_type": "video/mp4"}]})

        def stream(self, method, url, headers=None):
            downloaded_urls.append(url)
            return _FakeResp(200, chunks=[b"MP4DATA"])

    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: _FakeClient())
    monkeypatch.setattr(gen_toolkits, "_POLL_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.proxy_state.get_local_proxy_config",
        lambda: ("http://127.0.0.1:18080/api/genesis/model-proxy/v1", "local-key"),
    )

    target = gen_toolkits.GenerationTarget(
        backend=gen_toolkits.GENESIS_PLATFORM,
        api_base="http://127.0.0.1:18080/api/genesis/model-proxy/v1",
        api_key="local-key",
        model="vid-model",
    )
    req = gen_toolkits.VideoRequest(
        prompt="a sunset over ocean",
        aspect_ratio="16:9",
        resolution="720p",
        duration_seconds=5,
    )
    result = await gen_toolkits.submit_video(target, req, str(tmp_path))
    assert "Video generated successfully!" in result
    assert poll_attempts["n"] == 2
    assert downloaded_urls == [f"http://127.0.0.1:18080/api/genesis/model-proxy/v1/videos/{tid}/content?index=0"]
    assert (tmp_path / f"video_{tid}.mp4").read_bytes() == b"MP4DATA"


@pytest.mark.asyncio
async def test_genesis_gen_toolkits_image_generation_and_safe_download_path(tmp_path: Path, monkeypatch):
    import httpx
    from jiuwenswarm.agents.harness.common.tools import gen_toolkits

    tid = "33333333-3333-4333-8333-333333333333"
    downloaded_urls: list[str] = []

    class _FakeResp:
        def __init__(self, status_code: int, json_data=None, chunks=None):
            self.status_code = status_code
            self._json = json_data
            self._chunks = chunks or []
            self.text = ""

        def json(self):
            return self._json

        async def aread(self):
            return b""

        async def aiter_bytes(self, chunk_size=65536):
            for chunk in self._chunks:
                yield chunk

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            return _FakeResp(
                200,
                {
                    "id": tid,
                    "status": "completed",
                    # Unsafe download_path must fall back to canonical /media/tasks/{id}/assets/{idx}
                    "assets": [{"mime_type": "image/png", "download_path": "/../evil"}],
                },
            )

        def stream(self, method, url, headers=None):
            downloaded_urls.append(url)
            return _FakeResp(200, chunks=[b"\x89PNGDATA"])

    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: _FakeClient())
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.proxy_state.get_local_proxy_config",
        lambda: ("http://127.0.0.1:18080/api/genesis/model-proxy/v1", "local-key"),
    )

    target = gen_toolkits.GenerationTarget(
        backend=gen_toolkits.GENESIS_PLATFORM,
        api_base="http://127.0.0.1:18080/api/genesis/model-proxy/v1",
        api_key="local-key",
        model="img-model",
    )
    result = await gen_toolkits.generate_image(
        target,
        "a minimalist studio lamp",
        "1:1",
        str(tmp_path),
        gen_toolkits.ImageOptions(size="1024x1024"),
    )
    assert "Image generated successfully!" in result
    assert downloaded_urls == [f"http://127.0.0.1:18080/api/genesis/model-proxy/v1/media/tasks/{tid}/assets/0"]


def test_resolve_genesis_proxy_credentials_tracks_live_port_after_restart(monkeypatch):
    from jiuwenswarm.genesis_models.proxy_headers import resolve_genesis_proxy_credentials

    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.proxy_state.get_local_proxy_config",
        lambda: ("http://127.0.0.1:29999/api/genesis/model-proxy/v1", "fresh-key-999"),
    )
    # Stale port from previous Electron session is transparently refreshed
    live_base, live_key = resolve_genesis_proxy_credentials(
        "http://127.0.0.1:18080/api/genesis/model-proxy/v1",
        "stale-key-000",
    )
    assert live_base == "http://127.0.0.1:29999/api/genesis/model-proxy/v1"
    assert live_key == "fresh-key-999"

    # External vendor endpoint is never modified
    ext_base, ext_key = resolve_genesis_proxy_credentials("https://api.openai.com/v1", "sk-user")
    assert ext_base == "https://api.openai.com/v1"
    assert ext_key == "sk-user"


def test_design_mode_accepts_genesis_platform_protocol_and_refreshes_proxy(monkeypatch):
    from jiuwenswarm.common.design_generation_selection import design_generation_protocol_supported
    from jiuwenswarm.server.runtime.designer import media_generation

    assert design_generation_protocol_supported("genesis-platform") is True
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.proxy_state.get_local_proxy_config",
        lambda: ("http://127.0.0.1:31001/api/genesis/model-proxy/v1", "live-design-key"),
    )
    slot = media_generation._slot_from_model(
        {
            "connection": {
                "protocol": "genesis-platform",
                "api_base": "http://127.0.0.1:18080/api/genesis/model-proxy/v1",
                "api_key": "old-key",
                "model_name": "img-model-uuid",
            }
        }
    )
    assert slot.backend == "genesis-platform"
    assert slot.api_base == "http://127.0.0.1:31001/api/genesis/model-proxy/v1"
    assert slot.api_key == "live-design-key"
    assert slot.complete is True


@pytest.mark.asyncio
async def test_genesis_gen_toolkits_inlines_remote_reference_image_before_submit(tmp_path: Path, monkeypatch):
    import httpx
    from jiuwenswarm.agents.harness.common.tools import gen_toolkits

    tid = "44444444-4444-4444-8444-444444444444"
    posted_bodies: list[dict] = []

    class _FakeResp:
        def __init__(self, status_code: int, json_data=None, chunks=None, headers=None):
            self.status_code = status_code
            self._json = json_data
            self._chunks = chunks or []
            self.headers = headers or {}
            self.text = ""

        def raise_for_status(self):
            return None

        def json(self):
            return self._json

        async def aread(self):
            return b""

        async def aiter_bytes(self, chunk_size=65536):
            for chunk in self._chunks:
                yield chunk

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, timeout=None, **_kwargs):
            if url.startswith("https://cdn.example.com/"):
                return _FakeResp(200, chunks=[b"\x89PNGREF"], headers={"content-type": "image/png"})
            return _FakeResp(200, chunks=[b"\x89PNGOUT"])

        async def post(self, url, headers=None, json=None):
            posted_bodies.append(json)
            return _FakeResp(
                200,
                {"id": tid, "status": "completed", "assets": [{"mime_type": "image/png"}]},
            )

    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: _FakeClient())
    monkeypatch.setattr(
        "jiuwenswarm.genesis_models.proxy_state.get_local_proxy_config",
        lambda: ("http://127.0.0.1:28888/api/genesis/model-proxy/v1", "live-key"),
    )

    target = gen_toolkits.GenerationTarget(
        backend=gen_toolkits.GENESIS_PLATFORM,
        api_base="http://127.0.0.1:18080/api/genesis/model-proxy/v1",
        api_key="stale-key",
        model="img-model",
    )
    res = await gen_toolkits.generate_image(
        target,
        "remix this photo",
        "1:1",
        str(tmp_path),
        gen_toolkits.ImageOptions(reference_image_uris=("https://cdn.example.com/ref.png",)),
    )
    assert "Image generated successfully!" in res
    assert len(posted_bodies) == 1
    assert posted_bodies[0]["reference_images"][0].startswith("data:image/png;base64,")



