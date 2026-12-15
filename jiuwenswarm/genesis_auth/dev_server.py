"""Lightweight local HTTP server for Vite dev mode (/api/genesis/auth/*)."""

from __future__ import annotations

import argparse
import http.client
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import ParseResult, urlparse

from jiuwenswarm.genesis_auth.router import dispatch_genesis_auth_request
from jiuwenswarm.genesis_automation.router import dispatch_genesis_automation_request
from jiuwenswarm.genesis_channels.router import dispatch_genesis_channels_request
from jiuwenswarm.genesis_models.proxy_state import register_local_proxy
from jiuwenswarm.genesis_models.router import dispatch_genesis_models_request
from jiuwenswarm.genesis_office.router import dispatch_genesis_office_request
from jiuwenswarm.genesis_skills.router import dispatch_genesis_skills_request
from jiuwenswarm.genesis_workbench.router import (
    GENESIS_WORKBENCH_PREFIX,
    _is_same_origin,
    dispatch_genesis_workbench_request,
)
from jiuwenswarm.genesis_workbench.runtime_endpoint import resolve_workbench_runtime_base

logger = logging.getLogger(__name__)
_WORKBENCH_RUNTIME_PREFIX = f"{GENESIS_WORKBENCH_PREFIX}/runtime/"
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_WORKBENCH_BODY_LIMIT = 6 * 1024 * 1024


class _GenesisAuthDevHandler(BaseHTTPRequestHandler):
    """Minimal BaseHTTPRequestHandler delegating to genesis_auth.router."""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        logger.debug("[genesis_auth.dev] " + format, *args)

    def _write_json(self, status: int, payload: dict | None) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _handle(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith(_WORKBENCH_RUNTIME_PREFIX):
            self._proxy_workbench_runtime(parsed)
            return
        if dispatch_genesis_auth_request(self, parsed):
            return
        if dispatch_genesis_models_request(self, parsed):
            return
        if dispatch_genesis_skills_request(self, parsed):
            return
        if dispatch_genesis_workbench_request(self, parsed):
            return
        if dispatch_genesis_automation_request(self, parsed):
            return
        if dispatch_genesis_channels_request(self, parsed):
            return
        if dispatch_genesis_office_request(self, parsed):
            return
        self._write_json(404, {"code": "NOT_FOUND", "error": "not_found"})

    def _proxy_workbench_runtime(self, target: ParseResult) -> None:
        host = self.headers.get("Host", "")
        try:
            requested_host = urlparse(f"//{host}").hostname
        except ValueError:
            requested_host = None
        if (
            self.client_address[0] not in _LOOPBACK
            or requested_host not in _LOOPBACK
            or not _is_same_origin(self)
        ):
            self._write_json(403, {"detail": "FORBIDDEN_ORIGIN"})
            return
        if self.command != "POST":
            self._write_json(405, {"detail": "Method Not Allowed"})
            return
        endpoint = target.path[len(_WORKBENCH_RUNTIME_PREFIX):]
        if not endpoint or not all(char.isascii() and (char.isalnum() or char == "-") for char in endpoint):
            self._write_json(404, {"detail": "Not Found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._write_json(400, {"detail": "INVALID_CONTENT_LENGTH"})
            return
        if not 0 <= length <= _WORKBENCH_BODY_LIMIT:
            self._write_json(413, {"detail": "PAYLOAD_TOO_LARGE"})
            return

        base = urlparse(resolve_workbench_runtime_base())
        if base.hostname not in _LOOPBACK or not base.port:
            self._write_workbench_unavailable()
            return
        headers = {"Host": host}
        for key in ("Content-Type", "Accept", "Origin", "Cookie", "Authorization"):
            if value := self.headers.get(key):
                headers[key] = value
        connection = http.client.HTTPConnection(base.hostname, base.port, timeout=120)
        try:
            connection.request("POST", f"/api/v1/genesis/workbench/{endpoint}", self.rfile.read(length), headers)
            upstream = connection.getresponse()
        except (OSError, http.client.HTTPException):
            connection.close()
            self._write_workbench_unavailable()
            return
        try:
            self.send_response(upstream.status)
            for key in ("Content-Type", "Content-Length", "Cache-Control", "X-Accel-Buffering"):
                if value := upstream.getheader(key):
                    self.send_header(key, value)
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            while chunk := upstream.read1(16 * 1024):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (OSError, http.client.HTTPException):
            self.close_connection = True
        finally:
            connection.close()

    def _write_workbench_unavailable(self) -> None:
        self._write_json(503, {"error": {
            "code": "WORKBENCH_RUNTIME_UNAVAILABLE",
            "message": "工作台运行时未连接，请使用本地后端启动脚本启动服务。",
        }})

    def do_GET(self) -> None:  # noqa: N802
        self._handle()

    def do_POST(self) -> None:  # noqa: N802
        self._handle()

    def do_PUT(self) -> None:  # noqa: N802
        self._handle()

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle()

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle()

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle()


def main() -> None:
    parser = argparse.ArgumentParser(description="Genesis Auth local dev server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=19199)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), _GenesisAuthDevHandler)
    register_local_proxy(args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
