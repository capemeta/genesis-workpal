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
            assert response.status_code == 200 and "INVALID_SESSION_ID" in response.text
            assert (await client.post("/api/v1/chat/completions", json={})).status_code == 404
    finally:
        await agent_http_server.stop_http_server()
    assert serve_should_exit.is_set()


def _unexpected_general_app(_services):
    raise AssertionError("Workbench-only startup cannot build the full Agent HTTP application")


def test_p54_dev_proxy_roundtrips_catalog_teaching_and_activation(monkeypatch):
    seen = []

    class Upstream(BaseHTTPRequestHandler):
        def reply(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            seen.append((self.command, self.path, body))
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        do_GET = do_POST = reply

    with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as upstream, ThreadingHTTPServer(
        ("127.0.0.1", 0), dev_server._GenesisAuthDevHandler,
    ) as proxy:
        monkeypatch.setattr(dev_server, "resolve_workbench_runtime_base", lambda: f"http://127.0.0.1:{upstream.server_port}")
        for server in (upstream, proxy):
            Thread(target=server.serve_forever, daemon=True).start()
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{proxy.server_port}", trust_env=False) as client:
                root = "/api/genesis/workbench/runtime/"
                for method, endpoint in [
                    ("GET", "task-drafts?app_id=a%2Fb&agent_id=expert&mode=read_only"),
                    ("POST", "task-drafts/teaching"),
                    ("POST", "task-drafts/activation"),
                    ("POST", "task-drafts/revisions"),
                    ("POST", "task-drafts/favorites"),
                    ("POST", "task-drafts/repair"),
                    ("GET", "runs/run_req_123?wb_session_id=wb_test"),
                    ("POST", "runs/run_req_123/cancel"),
                ]:
                    body = b"{}" if method == "POST" else b""
                    result = client.request(method, root + endpoint, content=body)
                    assert result.status_code == 200 and result.json()["ok"]
                    assert result.headers["Cache-Control"] == "no-store"
                    assert seen[-1] == (method, "/api/v1/genesis/workbench/" + endpoint, body)
                for _ in range(5):
                    blocked = client.post(root + "task-drafts/activation", content=b"{}",
                                          headers={"Origin": "https://external.example.test"})
                    assert blocked.status_code == 403
                assert client.get(root + "task-drafts/activation").status_code in (404, 405)
                assert client.get(root + "task-drafts/revisions").status_code in (404, 405)
                assert len(seen) == 8
        finally:
            proxy.shutdown()
            upstream.shutdown()


def test_dev_server_logs_requests_with_duration_and_strips_query_secrets(tmp_path):
    import logging

    log_path = tmp_path / "genesis_dev_server.log"
    assert dev_server.logger.name == "jiuwenswarm.genesis_auth.dev_server"
    configured = dev_server._configure_dev_server_logging(log_path)
    assert configured == log_path
    root_pkg_logger = logging.getLogger("jiuwenswarm")
    try:
        with dev_server._DevThreadingHTTPServer(("127.0.0.1", 0), dev_server._GenesisAuthDevHandler) as srv:
            thread = Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                with httpx.Client(base_url=f"http://127.0.0.1:{srv.server_port}", trust_env=False) as client:
                    resp = client.get("/api/genesis/unknown?code=top_secret_code&token=top_secret_tok")
                    assert resp.status_code == 404
            finally:
                srv.shutdown()
                thread.join(timeout=5)
        for handler in list(root_pkg_logger.handlers):
            if getattr(handler, "_genesis_dev_file_handler", False):
                handler.flush()
        content = log_path.read_text(encoding="utf-8")
        assert "[genesis_auth.dev] GET /api/genesis/unknown status=404 ms=" in content
        assert "top_secret_code" not in content
        assert "top_secret_tok" not in content
    finally:
        for handler in list(root_pkg_logger.handlers):
            if getattr(handler, "_genesis_dev_file_handler", False):
                root_pkg_logger.removeHandler(handler)
                handler.close()
