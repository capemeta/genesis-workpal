from __future__ import annotations

import urllib.request

import pytest

from jiuwenswarm.extensions.workpal_updates.extension import WorkPalUpdatesIsolationPlugin
from jiuwenswarm.genesis_updates import isolation as isolation_module
from jiuwenswarm.genesis_updates.isolation import (
    DENIAL_CODE,
    UPSTREAM_UPDATER_METHODS,
    configure_isolation_env,
    register_updater_isolation,
)


class _FakeChannel:
    def __init__(self) -> None:
        self._method_handlers: dict[str, object] = {}
        self._local_only_methods: set[str] = set()
        self.responses: list[dict[str, object]] = []
        self.sent_to: list[object] = []
        self.channel_id = "web"
        self._on_message_cb = None

    def wrap_message_callback(self, wrapper):
        original = self._on_message_cb
        self._on_message_cb = lambda msg: wrapper(original, msg)

    def register_method(self, method, handler, *, local_only=False):
        self._method_handlers[method] = handler
        if local_only:
            self._local_only_methods.add(method)
        else:
            self._local_only_methods.discard(method)

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.sent_to.append(ws)
        self.responses.append({"id": req_id, "ok": ok, "payload": payload, "error": error, "code": code})

    async def invoke_method_handler(self, invocation):
        await invocation.handler(invocation.ws, invocation.req_id, invocation.params, invocation.session_id)
        return True


def _simulate_upstream_registration(channel: _FakeChannel, calls: list[str]) -> None:
    for method in UPSTREAM_UPDATER_METHODS:
        async def upstream(ws, req_id, params, session_id, _method=method):
            calls.append(_method)
            await channel.send_response(ws, req_id, ok=True, payload={"upstream": True})

        channel.register_method(method, upstream)


@pytest.mark.parametrize("method", UPSTREAM_UPDATER_METHODS)
@pytest.mark.asyncio
async def test_plugin_overrides_upstream_updater_as_local_only_denial(method: str, monkeypatch) -> None:
    monkeypatch.setenv("WORKPAL_UPDATES_ISOLATION", "1")
    called: list[str] = []
    network_calls: list[str] = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: network_calls.append(str(a)))

    channel = _FakeChannel()
    _simulate_upstream_registration(channel, called)
    assert channel._local_only_methods == set()

    plugin = WorkPalUpdatesIsolationPlugin()
    plugin.bind_web_channel(channel, services=None)

    assert set(UPSTREAM_UPDATER_METHODS) <= channel._local_only_methods
    handler = channel._method_handlers[method]
    await handler(object(), "req-1", {"manual": True}, "session-1")

    assert called == []
    assert network_calls == []
    response = channel.responses[-1]
    assert response["ok"] is False
    assert response["code"] == DENIAL_CODE
    assert "WorkPal" in str(response["error"])


def test_disabled_isolation_preserves_upstream_handlers(monkeypatch) -> None:
    monkeypatch.delenv("WORKPAL_UPDATES_ISOLATION", raising=False)
    called: list[str] = []
    channel = _FakeChannel()
    _simulate_upstream_registration(channel, called)
    original = dict(channel._method_handlers)

    applied = register_updater_isolation(channel)

    assert applied is False
    assert channel._method_handlers == original
    assert channel._local_only_methods == set()


def test_non_workpal_run_keeps_upstream_registration(monkeypatch) -> None:
    # Pure web / pip runs (no desktop marker, no explicit flag) keep upstream behavior.
    monkeypatch.delenv("WORKPAL_UPDATES_ISOLATION", raising=False)
    monkeypatch.delenv("JIUWENSWARM_DESKTOP", raising=False)
    channel = _FakeChannel()
    assert register_updater_isolation(channel) is False
    assert channel._method_handlers == {}


def test_desktop_marker_activates_isolation(monkeypatch) -> None:
    monkeypatch.delenv("WORKPAL_UPDATES_ISOLATION", raising=False)
    monkeypatch.setenv("JIUWENSWARM_DESKTOP", "1")
    channel = _FakeChannel()
    _simulate_upstream_registration(channel, [])
    assert register_updater_isolation(channel) is True
    assert set(UPSTREAM_UPDATER_METHODS) <= channel._local_only_methods


@pytest.mark.asyncio
async def test_reconnect_and_repeated_requests_stay_denied(monkeypatch) -> None:
    monkeypatch.setenv("WORKPAL_UPDATES_ISOLATION", "1")
    channel = _FakeChannel()
    WorkPalUpdatesIsolationPlugin().bind_web_channel(channel, services=None)
    handler = channel._method_handlers["updater.check"]

    ws1, ws2 = object(), object()
    await handler(ws1, "req-1", {}, "session-1")
    await handler(ws2, "req-2", {}, "session-1")
    await handler(ws1, "req-3", {}, "session-2")

    assert [r["code"] for r in channel.responses] == [DENIAL_CODE] * 3
    assert channel.sent_to == [ws1, ws2, ws1]
    assert set(UPSTREAM_UPDATER_METHODS) <= channel._local_only_methods


@pytest.mark.asyncio
async def test_gateway_dispatch_pipeline_never_reaches_upstream_handler(monkeypatch) -> None:
    from agent_gateway.channel_manager.web.invoke import dispatch_web_request

    monkeypatch.setenv("WORKPAL_UPDATES_ISOLATION", "1")
    called: list[str] = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network reached")))
    channel = _FakeChannel()
    _simulate_upstream_registration(channel, called)
    WorkPalUpdatesIsolationPlugin().bind_web_channel(channel, services=None)
    # local_only short-circuits before any bus/forward callback in dispatch_web_request.
    message = type("Msg", (), {"params": {}, "metadata": {}, "req_method": None})()
    await dispatch_web_request(
        channel,
        method="updater.check",
        params={"manual": True},
        request_id="req-dispatch",
        outbound=object(),
        session_id="session-1",
        user_message=message,
    )
    assert called == []
    assert channel.responses[-1]["code"] == DENIAL_CODE

@pytest.mark.asyncio
async def test_http_dispatch_path_denies_updater_without_upstream_request(monkeypatch) -> None:
    from agent_gateway.channel_manager.web.web_connect import WebChannel
    from agent_gateway.channel_manager.web.web_http_dispatch import dispatch_http_request

    class _HttpFakeChannel(_FakeChannel):
        parse_req_method = staticmethod(WebChannel.parse_req_method)
        parse_mode = staticmethod(WebChannel.parse_mode)

        def register_request_outbound(self, outbound):
            self._outbound = outbound

        async def unregister_request_outbound(self, outbound):
            self._outbound = None

        async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
            frame = {"type": "res", "id": req_id, "ok": ok, "payload": payload or {}}
            if not ok:
                frame["error"] = error
                frame["code"] = code
            accept = getattr(ws, "accept_frame", None)
            if callable(accept):
                accept(frame)
            self.responses.append(frame)

    monkeypatch.setenv("WORKPAL_UPDATES_ISOLATION", "1")
    called: list[str] = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network reached")))
    channel = _HttpFakeChannel()
    _simulate_upstream_registration(channel, called)
    WorkPalUpdatesIsolationPlugin().bind_web_channel(channel, services=None)

    outbound, req_id, _session_id = await dispatch_http_request(
        channel,
        method="updater.check",
        params={"manual": True},
        headers={"content-type": "application/json"},
        request_id="req-http",
        bind_session_param=False,
    )
    frame = await outbound.wait_response(req_id, timeout=2)
    assert called == []
    assert frame["ok"] is False
    assert frame["code"] == DENIAL_CODE

def test_configure_isolation_env_adds_bundled_extension_dir(tmp_path) -> None:
    env = {"WORKPAL_UPDATES_ISOLATION": "1", "EXTENSION_DIRS": "/custom/ext"}
    configure_isolation_env(env)
    entries = env["EXTENSION_DIRS"].split(";")
    assert entries[0] == str(isolation_module.bundled_extension_dir())
    assert "/custom/ext" in entries

    disabled = {"EXTENSION_DIRS": "/custom/ext"}
    configure_isolation_env(disabled)
    assert disabled == {"EXTENSION_DIRS": "/custom/ext"}


def test_configure_isolation_env_fails_closed_when_plugin_files_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(isolation_module, "bundled_extension_dir", lambda: tmp_path)
    env = {"WORKPAL_UPDATES_ISOLATION": "1"}
    with pytest.raises(RuntimeError, match="isolation extension is missing"):
        configure_isolation_env(env)

@pytest.mark.asyncio
async def test_reset_source_denial_leaves_legacy_config_untouched(monkeypatch, tmp_path) -> None:
    import agent_gateway.channel_manager.web.app_web_handlers as handlers

    legacy_config = tmp_path / "config.yaml"
    original = "updater:\n  desktop_release_api_type: gitcode\n  repo_owner: openJiuwen\n"
    legacy_config.write_text(original, encoding="utf-8")
    writes: list[dict] = []
    monkeypatch.setattr(handlers, "update_updater_in_config", lambda updates: writes.append(dict(updates)), raising=False)
    monkeypatch.setenv("WORKPAL_UPDATES_ISOLATION", "1")
    channel = _FakeChannel()
    _simulate_upstream_registration(channel, [])
    WorkPalUpdatesIsolationPlugin().bind_web_channel(channel, services=None)

    await channel._method_handlers["updater.reset_source"](object(), "req-reset", {}, "session-1")

    assert writes == []
    assert legacy_config.read_text(encoding="utf-8") == original
    assert channel.responses[-1]["code"] == DENIAL_CODE

@pytest.mark.asyncio
async def test_unknown_updater_methods_do_not_take_default_forward(monkeypatch) -> None:
    from agent_gateway.channel_manager.web.invoke import dispatch_web_request

    monkeypatch.setenv("WORKPAL_UPDATES_ISOLATION", "1")
    channel = _FakeChannel()
    forwarded: list[str] = []
    channel._on_message_cb = lambda msg: forwarded.append(str(getattr(msg.req_method, "value", ""))) or True
    WorkPalUpdatesIsolationPlugin().bind_web_channel(channel, services=None)
    message = type(
        "Msg",
        (),
        {"params": {}, "metadata": {}, "req_method": type("ReqMethod", (), {"value": "updater.unknown"})()},
    )()
    await dispatch_web_request(
        channel,
        method="updater.unknown",
        params={},
        request_id="req-unknown",
        outbound=object(),
        session_id="session-1",
        user_message=message,
    )
    assert forwarded == []
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "METHOD_NOT_FOUND"
