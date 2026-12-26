"""Unit tests for whitelisted local app detection and workbench router endpoints."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

from jiuwenswarm.genesis_workbench import local_apps, router


class _FakeHandler:
    def __init__(self, method: str, path: str, *, client_host: str = "127.0.0.1", origin: str = ""):
        self.command = method
        self.path = path
        self.client_address = (client_host, 54321)
        headers = {"Host": "127.0.0.1:19000", "Content-Length": "0"}
        if origin:
            headers["Origin"] = origin
        self.headers = headers
        self.rfile = io.BytesIO(b"")
        self.wfile = io.BytesIO()
        self.status_code: int | None = None
        self.response_headers: dict[str, str] = {}

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, key: str, value: str) -> None:
        self.response_headers[key] = value

    def end_headers(self) -> None:
        return None

    def json_body(self) -> dict:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


def test_detect_local_app_rejects_unsupported_id() -> None:
    result = local_apps.detect_local_app(
        "powershell",
        platform="win32",
        env={"LOCALAPPDATA": r"C:\Users\Alice\AppData\Local"},
        is_file_fn=lambda _p: True,
    )
    assert result == {"app_id": "powershell", "installed": False, "name": ""}


def test_detect_local_app_windows_registry_and_no_path_leak() -> None:
    expected = Path(r"D:\Program Files\WPS\12.1.0.30323\office6\ksolaunch.exe")
    result = local_apps.detect_local_app(
        "wps",
        platform="win32",
        env={"LOCALAPPDATA": r"C:\Missing"},
        is_file_fn=lambda p: p == expected,
        list_dir_fn=lambda _d: [],
        query_registry_roots_fn=lambda: [r"D:\Program Files\WPS\12.1.0.30323"],
    )
    assert result == {"app_id": "wps", "installed": True, "name": "WPS Office"}


def test_open_local_app_windows_launches_detached() -> None:
    top_launcher = Path(r"C:\Users\Alice\AppData\Local\Kingsoft\WPS Office\ksolaunch.exe")
    captured: dict = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return object()

    result = local_apps.open_local_app(
        "wps",
        platform="win32",
        env={"LOCALAPPDATA": r"C:\Users\Alice\AppData\Local"},
        is_file_fn=lambda p: p == top_launcher,
        popen_fn=fake_popen,
    )
    assert result == {"ok": True}
    assert captured["cmd"] == [str(top_launcher)]
    assert captured["kwargs"]["close_fds"] is True


def test_open_local_app_returns_not_installed_and_launch_failed() -> None:
    missing = local_apps.open_local_app(
        "wps",
        platform="linux",
        is_file_fn=lambda _p: False,
        which_fn=lambda _name: None,
    )
    assert missing == {"ok": False, "error": "not_installed"}

    def failing_popen(_cmd, **_kwargs):
        raise OSError("denied")

    failed = local_apps.open_local_app(
        "wps",
        platform="darwin",
        home_dir=Path("/Users/alice"),
        is_dir_fn=lambda p: p == Path("/Applications/wpsoffice.app"),
        popen_fn=failing_popen,
    )
    assert failed == {"ok": False, "error": "launch_failed"}


def test_is_loopback_client() -> None:
    assert local_apps.is_loopback_client(SimpleNamespace(client_address=("127.0.0.1", 1234))) is True
    assert local_apps.is_loopback_client(SimpleNamespace(client_address=("::1", 1234))) is True
    assert local_apps.is_loopback_client(SimpleNamespace(client_address=("::ffff:127.0.0.1", 1234))) is True
    assert local_apps.is_loopback_client(SimpleNamespace(client_address=("10.0.0.5", 1234))) is False


def test_router_local_apps_endpoints_guard_and_dispatch(monkeypatch) -> None:
    monkeypatch.setattr(
        router,
        "detect_local_app",
        lambda app_id: {"app_id": app_id, "installed": True, "name": "WPS Office"},
    )
    monkeypatch.setattr(router, "open_local_app", lambda _app_id: {"ok": True})

    remote = _FakeHandler("GET", "/api/genesis/workbench/local-apps/wps/status", client_host="192.168.1.20")
    assert router.dispatch_genesis_workbench_request(remote, urlparse(remote.path), store=object(), platform_client=object())
    assert remote.status_code == 403

    unsupported = _FakeHandler("GET", "/api/genesis/workbench/local-apps/cmd/status")
    assert router.dispatch_genesis_workbench_request(
        unsupported, urlparse(unsupported.path), store=object(), platform_client=object()
    )
    assert unsupported.status_code == 404

    status_req = _FakeHandler("GET", "/api/genesis/workbench/local-apps/wps/status")
    assert router.dispatch_genesis_workbench_request(
        status_req, urlparse(status_req.path), store=object(), platform_client=object()
    )
    assert status_req.status_code == 200
    assert status_req.json_body() == {"app_id": "wps", "installed": True, "name": "WPS Office"}

    open_req = _FakeHandler("POST", "/api/genesis/workbench/local-apps/wps/open", origin="http://127.0.0.1:19000")
    assert router.dispatch_genesis_workbench_request(
        open_req, urlparse(open_req.path), store=object(), platform_client=object()
    )
    assert open_req.status_code == 200
    assert open_req.json_body() == {"ok": True}
