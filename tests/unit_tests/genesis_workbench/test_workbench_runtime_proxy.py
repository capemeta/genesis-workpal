import asyncio
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread
from types import SimpleNamespace

import httpx

from jiuwenswarm.genesis_auth import dev_server
from jiuwenswarm.server import agent_http_server


def test_dev_proxy_forwards_workbench_sse_without_buffering(monkeypatch):
    finish = Event()
    received = []

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, self.headers["Host"], self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'event: turn.started\ndata: {}\n\n')
            self.wfile.flush()
            assert finish.wait(timeout=5)
            self.wfile.write(b'event: turn.done\ndata: {}\n\n')

    with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as upstream, ThreadingHTTPServer(
        ("127.0.0.1", 0), dev_server._GenesisAuthDevHandler,
    ) as proxy:
        monkeypatch.setattr(dev_server, "resolve_workbench_runtime_base", lambda: f"http://127.0.0.1:{upstream.server_port}")
        threads = [Thread(target=server.serve_forever, daemon=True) for server in (upstream, proxy)]
        for thread in threads:
            thread.start()
        conn = http.client.HTTPConnection("127.0.0.1", proxy.server_port, timeout=5)
        try:
            conn.request("POST", "/api/genesis/workbench/runtime/turn", body=b"{}", headers={
                "Host": "127.0.0.1:5173", "Origin": "http://127.0.0.1:5173", "Accept": "text/event-stream",
            })
            response = conn.getresponse()
            assert response.status == 200 and response.getheader("Content-Type") == "text/event-stream"
            assert response.readline() == b"event: turn.started\n"
            finish.set()
            assert b"event: turn.done" in response.read()
            assert received == [("/api/v1/genesis/workbench/turn", "127.0.0.1:5173", b"{}")]
            conn.request("POST", "/api/genesis/workbench/runtime/turn", body=b"{}", headers={
                "Host": "127.0.0.1:5173", "Origin": "https://external.example.test",
            })
            rejected = conn.getresponse()
            assert rejected.status == 403 and json.loads(rejected.read())["detail"] == "FORBIDDEN_ORIGIN"
            assert len(received) == 1
        finally:
            finish.set()
            conn.close()
            for server, thread in zip((upstream, proxy), threads):
                server.shutdown()
                thread.join()


async def test_workbench_only_listener_leaves_general_agent_http_routes_disabled(monkeypatch):
    monkeypatch.setenv("WORKBENCH_LOCAL_RUNTIME", "1")
    monkeypatch.setenv("AGENT_HTTP_ENABLED", "0")
    monkeypatch.setattr(agent_http_server, "_config_section", lambda: {"host": "0.0.0.0", "port": 8766})
    monkeypatch.setattr(agent_http_server, "_running", None)
    monkeypatch.setattr(agent_http_server, "build_http_app", _unexpected_general_app)
    started = []
    serve_should_exit = Event()

    class FixtureServer:
        def __init__(self, config):
            self.config = config
            self.started = False
            self.should_exit = False

        async def serve(self):
            started.append(self.config)
            self.started = True
            while not self.should_exit:
                await asyncio.sleep(0.001)
            serve_should_exit.set()

    monkeypatch.setattr(agent_http_server.uvicorn, "Server", FixtureServer)
    await agent_http_server.start_http_if_enabled(SimpleNamespace())
    try:
        assert started[0].host == "127.0.0.1"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=started[0].app), base_url="http://localhost",
        ) as client:
            response = await client.post("/api/v1/genesis/workbench/turn", json={})
            assert response.status_code == 200 and "EMPTY_PROMPT" in response.text
            assert (await client.post("/api/v1/chat/completions", json={})).status_code == 404
    finally:
        await agent_http_server.stop_http_server()
    assert serve_should_exit.is_set()


def _unexpected_general_app(_services):
    raise AssertionError("Workbench-only startup cannot build the full Agent HTTP application")
