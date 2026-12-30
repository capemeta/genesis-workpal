"""Lightweight local HTTP server for Vite dev mode (/api/genesis/auth/*)."""

from __future__ import annotations

import argparse
import http.client
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import ParseResult, urlparse

from jiuwenswarm.common.paths import get_logs_dir
from jiuwenswarm.common.utils import SensitiveDataFilter
from jiuwenswarm.genesis_auth.router import dispatch_genesis_auth_request
from jiuwenswarm.genesis_automation.router import dispatch_genesis_automation_request
from jiuwenswarm.genesis_channels.router import dispatch_genesis_channels_request
from jiuwenswarm.genesis_governance.routes import dispatch_genesis_governance_request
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

logger = logging.getLogger("jiuwenswarm.genesis_auth.dev_server")
_WORKBENCH_RUNTIME_PREFIX = f"{GENESIS_WORKBENCH_PREFIX}/runtime/"
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_WORKBENCH_BODY_LIMIT = 16 * 1024 * 1024
_SLOW_REQUEST_THRESHOLD_MS = 1000
_DEV_LOG_MAX_BYTES = 5 * 1024 * 1024
_DEV_LOG_BACKUP_COUNT = 3
_RUN_KEY = r"[A-Za-z0-9_-]{1,128}"
_RUNTIME_ROUTES = {
    "GET": re.compile(
        rf"task-drafts(?:/automation/(?:runs/{_RUN_KEY}(?:/(?:ledger(?:/export)?|extracted/export))?|wbd_[0-9a-f]{{64}}/(?:history|revisions/wbd_[0-9a-f]{{64}})))?|observed-recipes|run-definition|history-artifact|runs/(?:by-request/)?{_RUN_KEY}"
    ),
    "POST": re.compile(
        r"turn|sessions|approval|browser-open|cancel|prepare-report-handoff|invalidate-skills|observed-recipes"
        rf"|task-drafts(?:/(?:activation|teaching(?:/wbd_[0-9a-f]{{64}}/compile)?|automation/(?:datasets/upload|wbd_[0-9a-f]{{64}}/(?:revise|run|preflight)|runs/{_RUN_KEY}/(?:resolve-row|heal))|revisions|favorites|repair))?|runs(?:/{_RUN_KEY}/(?:resume|cancel))?"
    ),
    "DELETE": re.compile(r"observed-recipes/wbr_[0-9a-f]{16}|task-drafts/(?:teaching|automation)/wbd_[0-9a-f]{64}"),
}


class _DevThreadingHTTPServer(ThreadingHTTPServer):
    """Threading HTTP server that allows clean shutdown even with slow upstream threads."""

    daemon_threads = True
    allow_reuse_address = True


def _configure_dev_server_logging(log_path: Path | None = None) -> Path | None:
    """Configure sanitized rotating file logs for the local Vite dev bridge."""
    target = log_path if log_path is not None else (get_logs_dir() / "agent" / "genesis_dev_server.log")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        root_pkg_logger = logging.getLogger("jiuwenswarm")
        if root_pkg_logger.level == logging.NOTSET or root_pkg_logger.level > logging.INFO:
            root_pkg_logger.setLevel(logging.INFO)
        for existing in list(root_pkg_logger.handlers):
            if getattr(existing, "_genesis_dev_file_handler", False):
                root_pkg_logger.removeHandler(existing)
                existing.close()
        handler = RotatingFileHandler(
            str(target),
            maxBytes=_DEV_LOG_MAX_BYTES,
            backupCount=_DEV_LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            ),
        )
        handler.addFilter(SensitiveDataFilter())
        setattr(handler, "_genesis_dev_file_handler", True)
        root_pkg_logger.addHandler(handler)
        return target
    except Exception as exc:  # noqa: BLE001 - preserve serving on logging failure
        logger.warning("Failed to configure genesis dev server file logging: %s", exc)
        return None


class _GenesisAuthDevHandler(BaseHTTPRequestHandler):
    """Minimal BaseHTTPRequestHandler delegating to genesis_auth.router."""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # Structured per-request logs (with path-only redaction and duration) are emitted in _handle.
        return

    def send_response(self, code: int, message: str | None = None) -> None:
        self._response_status = int(code)
        super().send_response(code, message)

    def _write_json(self, status: int, payload: dict | None) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _handle(self) -> None:
        started_at = time.monotonic()
        self._response_status = None
        parsed = urlparse(self.path)
        safe_path = parsed.path or "/"
        try:
            if parsed.path.startswith(_WORKBENCH_RUNTIME_PREFIX):
                self._proxy_workbench_runtime(parsed)
                return
            if dispatch_genesis_auth_request(self, parsed):
                return
            if dispatch_genesis_governance_request(self, parsed):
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
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            logger.info("[genesis_auth.dev] client disconnected during %s %s", self.command, safe_path)
            return
        except Exception:
            logger.exception("[genesis_auth.dev] unhandled error on %s %s", self.command, safe_path)
            raise
        finally:
            elapsed_ms = int((time.monotonic() - started_at) * 1000)
            status = self._response_status if self._response_status is not None else 0
            if status >= 500 or elapsed_ms >= _SLOW_REQUEST_THRESHOLD_MS:
                logger.warning(
                    "[genesis_auth.dev] %s %s status=%d ms=%d",
                    self.command,
                    safe_path,
                    status,
                    elapsed_ms,
                )
            else:
                logger.info(
                    "[genesis_auth.dev] %s %s status=%d ms=%d",
                    self.command,
                    safe_path,
                    status,
                    elapsed_ms,
                )

    def _proxy_workbench_runtime(self, target: ParseResult) -> None:
        host = self.headers.get("Host", "")
        try:
            requested_host = urlparse(f"//{host}").hostname
        except ValueError:
            requested_host = None
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._write_json(400, {"detail": "INVALID_CONTENT_LENGTH"})
            return
        if not 0 <= length <= _WORKBENCH_BODY_LIMIT:
            self._write_json(413, {"detail": "PAYLOAD_TOO_LARGE"})
            return
        if (
            self.client_address[0] not in _LOOPBACK
            or requested_host not in _LOOPBACK
            or not _is_same_origin(self)
        ):
            # Drain small local POST bodies before closing. Windows can reset an
            # otherwise valid 403 response when the receive buffer is nonempty.
            if 0 < length <= 65536:
                self.connection.settimeout(0.5)
                try:
                    self.rfile.read(length)
                except OSError:
                    pass
            self._write_json(403, {"detail": "FORBIDDEN_ORIGIN"})
            return
        route = _RUNTIME_ROUTES.get(self.command)
        if route is None:
            self._write_json(405, {"detail": "Method Not Allowed"})
            return
        endpoint = target.path[len(_WORKBENCH_RUNTIME_PREFIX):]
        if not route.fullmatch(endpoint) or target.params:
            self._write_json(404, {"detail": "Not Found"})
            return
        if self.command in {"GET", "DELETE"} and target.query:
            endpoint += "?" + target.query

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
            body = self.rfile.read(length) if length else None
            connection.request(self.command, f"/api/v1/genesis/workbench/{endpoint}", body, headers)
            upstream = connection.getresponse()
        except (OSError, http.client.HTTPException):
            connection.close()
            self._write_workbench_unavailable()
            return
        try:
            self.send_response(upstream.status)
            for key in ("Content-Type", "Content-Length", "Content-Disposition", "Cache-Control", "X-Accel-Buffering"):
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
    _configure_dev_server_logging()
    server = _DevThreadingHTTPServer((args.host, args.port), _GenesisAuthDevHandler)
    register_local_proxy(args.host, args.port)
    logger.info("[genesis_auth.dev] listening on http://%s:%d", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
