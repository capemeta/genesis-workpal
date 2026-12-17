# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for offloading AgentMoss analyzer work off the Worker event loop."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

import jiuwenswarm.server.runtime.agent_adapter.interface_deep as interface_deep
from jiuwenswarm.genesis_ssas import agent_moss_offload as offload


@pytest.fixture(autouse=True)
def _reset_ssas_init_tracking():
    with interface_deep._SSAS_INIT_TASKS_LOCK:
        interface_deep._SSAS_INIT_TASKS.clear()
        interface_deep._SSAS_INIT_TASK_KEYS.clear()
        interface_deep._SSAS_CLOSE_TASKS.clear()
        interface_deep._SSAS_PENDING_INIT.clear()
    yield
    with interface_deep._SSAS_INIT_TASKS_LOCK:
        interface_deep._SSAS_INIT_TASKS.clear()
        interface_deep._SSAS_INIT_TASK_KEYS.clear()
        interface_deep._SSAS_CLOSE_TASKS.clear()
        interface_deep._SSAS_PENDING_INIT.clear()


@pytest.mark.asyncio
async def test_offload_runs_async_analyzer_in_worker_thread_and_serializes():
    main_thread = threading.get_ident()
    state = {
        "active": 0,
        "max_active": 0,
        "threads": [],
        "order": [],
    }

    class _Analyzer:
        name = "fake-analyzer"
        _lock = object()

        async def analyze(self, model_data):
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            state["threads"].append(threading.get_ident())
            state["order"].append(model_data)
            time.sleep(0.03)
            state["active"] -= 1
            return {"value": model_data, "thread": threading.get_ident()}

    original = _Analyzer()
    wrapper = offload.AgentMossAnalyzerOffload(original)
    assert wrapper.name == "fake-analyzer"
    assert wrapper._lock is original._lock

    results = await asyncio.gather(*(wrapper.analyze(i) for i in range(4)))

    assert [item["value"] for item in results] == [0, 1, 2, 3]
    assert all(item["thread"] != main_thread for item in results)
    assert all(tid != main_thread for tid in state["threads"])
    assert state["max_active"] == 1
    assert state["order"] == [0, 1, 2, 3]


@pytest.mark.asyncio
async def test_offload_runs_sync_analyzer_off_loop_and_propagates_errors():
    main_thread = threading.get_ident()

    class _SyncAnalyzer:
        label = "sync"

        def analyze(self, model_data):
            time.sleep(0.15)
            return {"value": model_data, "thread": threading.get_ident()}

    wrapper = offload.AgentMossAnalyzerOffload(_SyncAnalyzer())
    assert wrapper.label == "sync"

    ticks = 0
    stop = False

    async def _ticker():
        nonlocal ticks
        while not stop:
            ticks += 1
            await asyncio.sleep(0.01)

    ticker = asyncio.create_task(_ticker())
    try:
        result = await wrapper.analyze("payload")
    finally:
        stop = True
        await ticker

    assert result["value"] == "payload"
    assert result["thread"] != main_thread
    assert ticks >= 2

    class _BrokenAnalyzer:
        async def analyze(self, model_data):
            raise ValueError("agent_moss boom")

    broken = offload.AgentMossAnalyzerOffload(_BrokenAnalyzer())
    with pytest.raises(ValueError, match="agent_moss boom"):
        await broken.analyze({})


@pytest.mark.asyncio
async def test_offload_cancellation_does_not_overlap_worker_execution():
    started = threading.Event()
    release = threading.Event()
    events: list[str] = []
    active = 0
    max_active = 0
    guard = threading.Lock()

    class _BlockingAnalyzer:
        async def analyze(self, model_data):
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
                events.append(f"start:{model_data}")
            if model_data == "first":
                started.set()
                release.wait(timeout=5.0)
            with guard:
                events.append(f"end:{model_data}")
                active -= 1
            return model_data

    wrapper = offload.AgentMossAnalyzerOffload(_BlockingAnalyzer())
    first = asyncio.create_task(wrapper.analyze("first"))
    while not started.is_set():
        await asyncio.sleep(0.005)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    second = asyncio.create_task(wrapper.analyze("second"))
    await asyncio.sleep(0.05)
    with guard:
        snapshot = list(events)
    assert snapshot == ["start:first"]

    release.set()
    try:
        assert await asyncio.wait_for(second, timeout=5.0) == "second"
    finally:
        release.set()
    with guard:
        assert events == [
            "start:first",
            "end:first",
            "start:second",
            "end:second",
        ]
        assert max_active == 1
    assert not wrapper._in_flight


@pytest.mark.asyncio
async def test_install_hook_wraps_agent_moss_after_initialize_once():
    threads: list[int] = []

    class _OriginalAnalyzer:
        async def analyze(self, model_data):
            threads.append(threading.get_ident())
            return model_data

    original = _OriginalAnalyzer()
    fake_module = SimpleNamespace(analyzer=original)

    class _Manager:
        def __init__(self):
            self.initialize_calls = 0
            self.loaded = False

        async def initialize(self):
            self.initialize_calls += 1
            await asyncio.sleep(0)
            self.loaded = True

        def get_module(self, name):
            if self.loaded and name == "agent_moss":
                return fake_module
            return None

    manager = _Manager()
    backend = SimpleNamespace(_module_manager=manager)
    offload.install_agent_moss_offload(backend)
    offload.install_agent_moss_offload(backend)
    assert not isinstance(
        fake_module.analyzer, offload.AgentMossAnalyzerOffload
    )

    await manager.initialize()
    assert manager.initialize_calls == 1
    wrapped = fake_module.analyzer
    assert isinstance(wrapped, offload.AgentMossAnalyzerOffload)
    assert wrapped._analyzer is original

    assert await wrapped.analyze("payload") == "payload"
    assert threads and threads[0] != threading.get_ident()

    offload.install_agent_moss_offload(backend)
    assert fake_module.analyzer is wrapped
    # Remote-style backends without a local module manager are ignored.
    offload.install_agent_moss_offload(SimpleNamespace())


@pytest.mark.asyncio
async def test_install_hook_wraps_already_initialized_reused_backend():
    original = SimpleNamespace(analyze=lambda data: data)
    fake_module = SimpleNamespace(analyzer=original)
    manager = SimpleNamespace(
        get_module=lambda name: fake_module if name == "agent_moss" else None
    )
    backend = SimpleNamespace(_module_manager=manager)

    offload.install_agent_moss_offload(backend)

    assert isinstance(
        fake_module.analyzer, offload.AgentMossAnalyzerOffload
    )
    assert fake_module.analyzer._analyzer is original


@pytest.mark.asyncio
async def test_build_ssas_rail_installs_agent_moss_offload(tmp_path):
    cfg = {
        "ssas": {
            "enabled": True,
            "ssas_home": str(tmp_path),
            "decision_policy": "observe_only",
        }
    }
    rail = interface_deep.JiuWenSwarmDeepAdapter._build_ssas_rail(cfg)
    assert rail is not None
    await interface_deep._await_ssas_init_tasks()
    backend = rail._backend._ssas_backend
    try:
        module = backend._module_manager.get_module("agent_moss")
        assert module is not None
        assert isinstance(
            module.analyzer, offload.AgentMossAnalyzerOffload
        )
    finally:
        key = (
            asyncio.get_running_loop(),
            interface_deep._ssas_backend_fingerprint(cfg["ssas"]),
        )
        with interface_deep._SSAS_INIT_TASKS_LOCK:
            interface_deep._SSAS_BACKEND_CACHE.pop(key, None)
        await backend.close()


@pytest.mark.asyncio
async def test_offload_uses_dedicated_single_worker_executor():
    worker_threads: list[threading.Thread] = []
    active = 0
    max_active = 0
    guard = threading.Lock()

    class _Recorder:
        async def analyze(self, model_data):
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
                worker_threads.append(threading.current_thread())
            time.sleep(0.02)
            with guard:
                active -= 1
            return model_data

    wrapper = offload.AgentMossAnalyzerOffload(_Recorder())
    assert await asyncio.gather(*(wrapper.analyze(i) for i in range(4))) == [0, 1, 2, 3]

    assert max_active == 1
    assert len({thread.ident for thread in worker_threads}) == 1
    assert worker_threads[0].name.startswith("agent-moss-analyze")
    assert wrapper.running_count == 0
    assert wrapper.pending_count == 0

    default_executor_thread: list[threading.Thread] = []
    await asyncio.to_thread(lambda: default_executor_thread.append(threading.current_thread()))
    assert not default_executor_thread[0].name.startswith("agent-moss-analyze")
