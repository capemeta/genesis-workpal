# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify desktop host environment fingerprinting and stale resident worker replacement."""

from __future__ import annotations

import pytest

from jiuwenswarm.server.ipc.protocol import KIND_HELLO, PROTOCOL_VERSION
from jiuwenswarm.server.lifecycle import Readiness
from jiuwenswarm.server.supervisor import identity as sup_identity
from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor


def test_desktop_runtime_env_fingerprint_empty_without_desktop_bindings() -> None:
    assert sup_identity.desktop_runtime_env_fingerprint({}) == ""
    assert sup_identity.desktop_runtime_env_fingerprint({"PATH": "/usr/bin", "HOME": "/tmp"}) == ""


def test_desktop_runtime_env_fingerprint_tracks_host_ports_and_ignores_tokens() -> None:
    base = {
        "JIUWENSWARM_ELECTRON": "1",
        "JIUWENSWARM_ELECTRON_PID": "129588",
        "PLAYWRIGHT_MCP_TARGET_RESOLVER": "http://127.0.0.1:62780",
        "PLAYWRIGHT_MCP_CDP_ENDPOINT": "http://127.0.0.1:62781",
        "GENESIS_ENV_CONFIG_PATH": "C:/app/genesis-env.json",
    }
    fp1 = sup_identity.desktop_runtime_env_fingerprint(base)
    assert len(fp1) == 64

    # Secret token changes do not alter the host fingerprint
    with_token = {**base, "PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN": "secret-a"}
    assert sup_identity.desktop_runtime_env_fingerprint(with_token) == fp1

    # Resolver port change (new Electron instance) produces a distinct fingerprint
    new_port = {**base, "PLAYWRIGHT_MCP_TARGET_RESOLVER": "http://127.0.0.1:59606"}
    assert sup_identity.desktop_runtime_env_fingerprint(new_port) != fp1

    # Electron host PID change produces a distinct fingerprint
    new_pid = {**base, "JIUWENSWARM_ELECTRON_PID": "4080"}
    assert sup_identity.desktop_runtime_env_fingerprint(new_pid) != fp1

    # genesis-env config path change produces a distinct fingerprint
    new_env = {**base, "GENESIS_ENV_CONFIG_PATH": "C:/other/genesis-env.json"}
    assert sup_identity.desktop_runtime_env_fingerprint(new_env) != fp1


@pytest.mark.asyncio
async def test_supervisor_retires_reattached_worker_on_desktop_env_mismatch(monkeypatch, tmp_path) -> None:
    """When a new Electron host starts with a different resolver/PID, retire any surviving old Worker."""
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("JIUWENSWARM_ELECTRON_PID", "4080")
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://127.0.0.1:59606")
    monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", "http://127.0.0.1:60720")

    expected_code_id = "a" * 64
    expected_desktop_fp = sup_identity.desktop_runtime_env_fingerprint()
    stale_desktop_fp = sup_identity.desktop_runtime_env_fingerprint({
        "JIUWENSWARM_ELECTRON": "1",
        "JIUWENSWARM_ELECTRON_PID": "129588",
        "PLAYWRIGHT_MCP_TARGET_RESOLVER": "http://127.0.0.1:62780",
        "PLAYWRIGHT_MCP_CDP_ENDPOINT": "http://127.0.0.1:62781",
    })
    assert stale_desktop_fp != expected_desktop_fp

    class _FakeConn:
        def __init__(self, hello_payload: dict) -> None:
            self._hello = hello_payload
            self.sent: list[dict] = []
            self.closed = False

        async def recv(self) -> dict:
            return self._hello

        async def send(self, payload: dict) -> None:
            self.sent.append(payload)

        async def close(self) -> None:
            self.closed = True

    stale_hello = {
        "kind": KIND_HELLO,
        "protocol": PROTOCOL_VERSION,
        "pid": 253348,
        "instance": "old-worker",
        "stub": False,
        "generation": 1,
        "data_scope": sup_identity.data_scope(),
        "deployment_scope": sup_identity.deployment_scope(),
        "code_identity": expected_code_id,
        "desktop_env_fingerprint": stale_desktop_fp,
    }
    fresh_hello = {
        **stale_hello,
        "pid": 99999,
        "instance": "new-worker",
        "generation": 2,
        "desktop_env_fingerprint": expected_desktop_fp,
    }

    stale_conn = _FakeConn(stale_hello)
    fresh_conn = _FakeConn(fresh_hello)
    retired: list[dict] = []
    spawned: list[bool] = []
    listening_state = {"alive": True}

    async def fake_probe_identity():
        return expected_code_id, None

    async def fake_try_connect(_path, timeout=0.05):
        return stale_conn if listening_state["alive"] else None

    async def fake_retire_worker(_conn, hello, _socket_path, **_kwargs):
        retired.append(hello)
        listening_state["alive"] = False

    async def fake_connect_with_retry(_path, timeout=10.0):
        return fresh_conn

    class _FakeWorkerProcess:
        def __init__(self, *_args, **_kwargs) -> None:
            self.pid = 99999
            self.returncode = None
            self.launch = None
            self.launch_identity = expected_code_id

        async def spawn(self) -> None:
            spawned.append(True)

        async def wait(self) -> int:
            return 0

        async def stop(self, timeout=5.0) -> None:
            self.returncode = 0

    import jiuwenswarm.server.supervisor.runtime_supervisor as sup_mod

    monkeypatch.setattr("jiuwenswarm.server.supervisor.identity_probe.probe_identity", fake_probe_identity)
    monkeypatch.setattr(sup_mod, "endpoint_is_listening", lambda _p: listening_state["alive"])
    monkeypatch.setattr(sup_mod, "try_connect", fake_try_connect)
    monkeypatch.setattr("jiuwenswarm.server.supervisor.resident_lifecycle.retire_worker", fake_retire_worker)
    monkeypatch.setattr(sup_mod, "connect_with_retry", fake_connect_with_retry)
    monkeypatch.setattr(sup_mod, "WorkerProcess", _FakeWorkerProcess)
    monkeypatch.setattr(
        "jiuwenswarm.server.supervisor.resident_lifecycle.worker_process",
        lambda hello, _sock, allow_legacy=True: (object(), 1.0),
    )

    async def fake_wait_retire(_sock, deadline=0.0):
        return None

    monkeypatch.setattr(
        "jiuwenswarm.server.supervisor.resident_lifecycle.wait_for_resident_retirement",
        fake_wait_retire,
    )

    supervisor = RuntimeSupervisor(Readiness(), socket_path=str(tmp_path / "runtime.pipe"))
    hello, _proc, _created = await supervisor._connect_resident()

    assert len(retired) == 1
    assert retired[0]["pid"] == 253348
    assert stale_conn.closed is True
    assert spawned == [True]
    assert hello["pid"] == 99999
    assert hello["desktop_env_fingerprint"] == expected_desktop_fp
    assert len(fresh_conn.sent) == 1

    for task in list(supervisor._side_tasks):
        task.cancel()


@pytest.mark.asyncio
async def test_supervisor_keeps_reattached_worker_when_desktop_env_matches(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("JIUWENSWARM_ELECTRON_PID", "4080")
    monkeypatch.setenv("PLAYWRIGHT_MCP_TARGET_RESOLVER", "http://127.0.0.1:59606")

    expected_code_id = "b" * 64
    expected_desktop_fp = sup_identity.desktop_runtime_env_fingerprint()

    class _FakeConn:
        def __init__(self, hello_payload: dict) -> None:
            self._hello = hello_payload
            self.sent: list[dict] = []

        async def recv(self) -> dict:
            return self._hello

        async def send(self, payload: dict) -> None:
            self.sent.append(payload)

        async def close(self) -> None:
            pass

    matching_hello = {
        "kind": KIND_HELLO,
        "protocol": PROTOCOL_VERSION,
        "pid": 22222,
        "instance": "same-worker",
        "stub": False,
        "generation": 1,
        "data_scope": sup_identity.data_scope(),
        "deployment_scope": sup_identity.deployment_scope(),
        "code_identity": expected_code_id,
        "desktop_env_fingerprint": expected_desktop_fp,
    }
    conn = _FakeConn(matching_hello)

    import jiuwenswarm.server.supervisor.runtime_supervisor as sup_mod

    async def fake_probe_identity():
        return expected_code_id, None

    async def fake_try_connect(_path, timeout=0.05):
        return conn

    async def fail_retire(*_args, **_kwargs):
        raise AssertionError("matching resident worker should not be retired")

    monkeypatch.setattr("jiuwenswarm.server.supervisor.identity_probe.probe_identity", fake_probe_identity)
    monkeypatch.setattr(sup_mod, "endpoint_is_listening", lambda _p: True)
    monkeypatch.setattr(sup_mod, "try_connect", fake_try_connect)
    monkeypatch.setattr("jiuwenswarm.server.supervisor.resident_lifecycle.retire_worker", fail_retire)
    monkeypatch.setattr(
        "jiuwenswarm.server.supervisor.resident_lifecycle.worker_process",
        lambda hello, _sock, allow_legacy=True: (object(), 1.0),
    )

    supervisor = RuntimeSupervisor(Readiness(), socket_path=str(tmp_path / "runtime.pipe"))
    hello, _proc, _created = await supervisor._connect_resident()

    assert hello["pid"] == 22222
    assert len(conn.sent) == 1
