"""Regression tests for Workbench org-catalog resilience, singleflight coalescing,
bounded fresh-cache fallback, zero redundant mid-turn force refreshes, and strict
fail-closed security boundaries (revocation, 401, expired cache, and write batches).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from jiuwenswarm.genesis_workbench import platform_client, runtime_bridge
from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.multi_source import authorize_open_tabs


APP_ID = "cloudcertify"
ORIGIN = "https://cloudcertify.example.test:8443"
TAB_A = "tab_0123456789abcdef0123456789abcdef"


def _agent() -> WorkbenchAgentOption:
    return WorkbenchAgentOption(agent_id="default-general", name="通用 AI 助手", kind="default")


def test_platform_client_singleflight_coalesces_concurrent_force_refreshes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_client, "get_genesis_auth_dir", lambda: tmp_path)
    platform_client.clear_workbench_org_cache()
    monkeypatch.setattr(
        platform_client,
        "load_genesis_auth_config",
        lambda: SimpleNamespace(platform_base_url="http://127.0.0.1:9999", assistant_web_url="", studio_web_url=""),
    )

    entered = threading.Event()
    release = threading.Event()
    calls = {"n": 0}

    class _SlowAuth:
        def get_status(self):
            return {"authenticated": True, "session": {"org_id": "org-sf", "org_name": "单飞组织", "sub": "u-sf"}}

        def request_with_auth_retry(self, *args, **kwargs):
            calls["n"] += 1
            entered.set()
            release.wait(timeout=5.0)
            req = httpx.Request("GET", "http://127.0.0.1:9999/api/v1/workbench/apps?surface=workpal")
            resp = httpx.Response(
                200,
                json={"org_name": "单飞组织", "apps": [{"app_id": APP_ID, "name": "云证明", "url": ORIGIN + "/index"}]},
                request=req,
            )
            return resp, None

    client = platform_client.WorkbenchPlatformClient(auth_service=_SlowAuth())

    with ThreadPoolExecutor(max_workers=4) as pool:
        f1 = pool.submit(client.get_org_apps, force_refresh=True)
        assert entered.wait(timeout=2.0)
        f2 = pool.submit(client.get_org_apps, force_refresh=True)
        f3 = pool.submit(client.get_org_apps, force_refresh=True)
        f4 = pool.submit(client.get_org_apps, force_refresh=False)
        time.sleep(0.05)
        release.set()
        results = [f.result(timeout=5.0) for f in (f1, f2, f3, f4)]

    assert calls["n"] == 1
    for res in results:
        assert res["sync_source"] == "platform"
        assert res["cached_sync_source"] == "platform"
        assert res["cache_age_s"] == 0.0
        assert res["error"] is None
        assert res["apps"][0]["app_id"] == APP_ID
    platform_client.clear_workbench_org_cache()


def test_fresh_platform_cache_recovers_from_transient_timeout_and_enforces_strict_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_client, "get_genesis_auth_dir", lambda: tmp_path)
    platform_client.clear_workbench_org_cache()
    monkeypatch.setattr(
        platform_client,
        "load_genesis_auth_config",
        lambda: SimpleNamespace(platform_base_url="http://127.0.0.1:9999", assistant_web_url="", studio_web_url=""),
    )
    monkeypatch.setattr(runtime_bridge, "get_workbench_store", lambda: SimpleNamespace(list_personal_apps=lambda: []))

    fake_now = {"t": 1_700_000_000.0}
    monkeypatch.setattr(platform_client.time, "time", lambda: fake_now["t"])

    scenario = {"mode": "ok", "http_calls": 0}

    class _ControllableAuth:
        def get_status(self):
            return {"authenticated": True, "session": {"org_id": "org-res", "org_name": "韧性组织", "sub": "u-res"}}

        def request_with_auth_retry(self, *args, **kwargs):
            scenario["http_calls"] += 1
            req = httpx.Request("GET", "http://127.0.0.1:9999/api/v1/workbench/apps?surface=workpal")
            if scenario["mode"] == "ok":
                return httpx.Response(
                    200,
                    json={"org_name": "韧性组织", "apps": [{"app_id": APP_ID, "name": "云证明", "url": ORIGIN + "/index"}]},
                    request=req,
                ), None
            if scenario["mode"] == "timeout":
                raise TimeoutError("timed out")
            if scenario["mode"] == "revoked":
                return httpx.Response(200, json={"org_name": "韧性组织", "apps": []}, request=req), None
            if scenario["mode"] == "http_401":
                return httpx.Response(401, json={"detail": "unauthorized"}, request=req), None
            raise AssertionError(f"Unknown mode: {scenario['mode']}")

    client = platform_client.WorkbenchPlatformClient(auth_service=_ControllableAuth())
    monkeypatch.setattr(runtime_bridge, "get_workbench_platform_client", lambda: client)

    # 1. Initial healthy fetch populates verified platform cache.
    targets = runtime_bridge._resolve_read_targets(APP_ID, [], _agent(), require_current_catalog=True)
    assert targets == {APP_ID: [ORIGIN]}
    assert scenario["http_calls"] == 1

    # 2. 30s later: platform times out transiently -> normal read/session path gracefully uses fresh platform cache!
    fake_now["t"] += 30.0
    scenario["mode"] = "timeout"
    targets_fallback = runtime_bridge._resolve_read_targets(APP_ID, [], _agent(), require_current_catalog=True)
    assert targets_fallback == {APP_ID: [ORIGIN]}
    assert scenario["http_calls"] == 2

    # 3. 5s later (during 20s backoff): immediate retry ("点击继续") succeeds in 0ms without hitting network!
    fake_now["t"] += 5.0
    targets_backoff = runtime_bridge._resolve_read_targets(APP_ID, [], _agent(), require_current_catalog=True)
    assert targets_backoff == {APP_ID: [ORIGIN]}
    assert scenario["http_calls"] == 2  # served from backoff + fresh verified cache

    # 4. High-risk write path (allow_fresh_cache_on_transient_error=False) MUST still fail closed with 503!
    with pytest.raises(WorkbenchError) as strict_exc:
        runtime_bridge._resolve_read_targets(
            APP_ID, [], _agent(), require_current_catalog=True, allow_fresh_cache_on_transient_error=False,
        )
    assert strict_exc.value.status == 503
    assert strict_exc.value.code == "WORKBENCH_CATALOG_UNAVAILABLE"

    # 5. Once cache exceeds grace TTL (> 180s): even normal path MUST fail closed with 503!
    fake_now["t"] += 160.0  # total age = 195s > 180s
    with pytest.raises(WorkbenchError) as expired_exc:
        runtime_bridge._resolve_read_targets(APP_ID, [], _agent(), require_current_catalog=True)
    assert expired_exc.value.status == 503
    assert expired_exc.value.code == "WORKBENCH_CATALOG_UNAVAILABLE"

    # 6. Authoritative HTTP 200 removal (admin revoked app) immediately revokes access!
    fake_now["t"] += 25.0  # past backoff
    scenario["mode"] = "revoked"
    assert runtime_bridge._resolve_read_targets(APP_ID, [], _agent(), require_current_catalog=True) == {}

    # 7. HTTP 401 never falls back to stale cache!
    fake_now["t"] += 1.0
    scenario["mode"] = "ok"
    assert runtime_bridge._resolve_read_targets(APP_ID, [], _agent(), require_current_catalog=True) == {APP_ID: [ORIGIN]}
    fake_now["t"] += 5.0
    scenario["mode"] = "http_401"
    assert runtime_bridge._resolve_read_targets(APP_ID, [], _agent(), require_current_catalog=True) == {}

    platform_client.clear_workbench_org_cache()


def test_authorize_open_tabs_reuses_known_primary_app_origins_without_redundant_catalog_call() -> None:
    calls = {"n": 0}

    def fake_resolve(app_id, refs, agent, req_cur):
        calls["n"] += 1
        return {app_id: [ORIGIN]}

    tabs = [{"tab_id": TAB_A, "app_id": APP_ID, "title": "云证明", "url": ORIGIN + "/staging/proofApply"}]
    authorized, origins = authorize_open_tabs(
        APP_ID,
        tabs,
        _agent(),
        resolve_read_targets=fake_resolve,
        web_origin=runtime_bridge._web_origin,
        context_tab_id=TAB_A,
        require_current_catalog=True,
        known_app_origins={APP_ID: [ORIGIN]},
    )
    assert calls["n"] == 0
    assert len(authorized) == 1
    assert origins == {APP_ID: [ORIGIN]}


async def test_single_app_artifact_export_does_not_force_refresh_catalog_and_maps_catalog_detail_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import FastAPI
    from jiuwenswarm.genesis_workbench import history_store
    from jiuwenswarm.genesis_workbench.datasets import save_dataset

    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "owner-art")
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "owner-art")
    monkeypatch.setattr(runtime_bridge, "get_workbench_store", lambda: SimpleNamespace(list_personal_apps=lambda: []))
    monkeypatch.setattr(runtime_bridge, "is_enterprise", lambda: False)
    monkeypatch.setattr(runtime_bridge, "_list_app_skills_catalog", lambda *_: [])
    monkeypatch.setattr(runtime_bridge, "resolve_workbench_agent", lambda _: _agent())

    state = {"mode": "ok", "force_calls": 0}

    class _FakePlatform:
        def get_org_apps(self, *, force_refresh: bool = False):
            if force_refresh:
                state["force_calls"] += 1
            if state["mode"] == "ok":
                return {
                    "authenticated": True,
                    "sync_source": "platform",
                    "cached_sync_source": "platform",
                    "cache_age_s": 0.0,
                    "apps": [{"app_id": APP_ID, "name": "云证明", "url": ORIGIN + "/index"}],
                    "error": None,
                }
            # Cold outage with NO fresh platform cache provenance -> must raise 503 if ever called!
            return {
                "authenticated": True,
                "sync_source": "configured_ecosystem",
                "apps": [],
                "error": {"code": "PLATFORM_UNREACHABLE", "message": "timeout"},
            }

    monkeypatch.setattr(runtime_bridge, "get_workbench_platform_client", lambda: _FakePlatform())
    monkeypatch.setattr(runtime_bridge, "is_org_catalog_in_backoff", lambda: False)

    bridge = runtime_bridge.WorkbenchRuntimeBridge(skills_dir=tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "_BRIDGE_SINGLETON", bridge)
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)

    # Create session while platform is healthy.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
        created = await http.post(
            "/api/v1/genesis/workbench/sessions",
            json={
                "wb_session_id": "wb_art_no_refresh",
                "request_id": "wb_art_no_refresh",
                "app_id": APP_ID,
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
            },
        )
        assert created.status_code == 200
        inst_id = created.json()["session_instance_id"]

    # Simulate _authorize_dataset_sources with known_app_origins when platform is DOWN mid-turn.
    session_dir = tmp_path / "workbench_sessions" / "wb_art_no_refresh"
    ds_meta, _, _ = save_dataset(
        session_dir,
        json.dumps([{"id": 1, "status": "已颁证"}], ensure_ascii=False),
        name="证明申请",
        source_url=ORIGIN + "/prod-api/cert/proofApply/list",
        source_app_id=APP_ID,
        source_tab_id=TAB_A,
        pages_fetched=1,
        source_kind="api_capture",
    )
    state["mode"] = "timeout"
    state["force_calls"] = 0
    origins_map = runtime_bridge._authorize_dataset_sources(
        session_dir,
        APP_ID,
        _agent(),
        [ds_meta["dataset_id"]],
        known_app_origins=[ORIGIN],
    )
    assert origins_map == {APP_ID: [ORIGIN]}
    assert state["force_calls"] == 0

    # Also verify _RUNTIME_DETAIL_KEYS maps WORKBENCH_CATALOG_UNAVAILABLE -> catalogUnavailable (never bindingUnavailable).
    assert runtime_bridge._RUNTIME_DETAIL_KEYS["WORKBENCH_CATALOG_UNAVAILABLE"] == "workbenchRuntime.catalogUnavailable"

    # End-to-end: if execute stage raises WORKBENCH_CATALOG_UNAVAILABLE, SSE turn.error carries catalogUnavailable.
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    async def fake_build(*, entry, agent, allowed_origins, collector):
        entry.planner_model = SimpleNamespace(invoke=None)
        collector.browser_snapshot_available = True
        return SimpleNamespace()

    async def fake_interpret(model, prompt, context, **kwargs):
        return TaskIntent.parse(
            prompt,
            {
                "route": "data",
                "full_scope": True,
                "sources": [{"kind": "api", "tab_id": TAB_A, "req_id": "req_1", "all_pages": True}],
                "goals": [{"quote": prompt, "kind": "metric", "metric": {"metric": "count"}}],
            },
        )

    async def boom_execute_data(*args, **kwargs):
        raise WorkbenchError(503, "WORKBENCH_CATALOG_UNAVAILABLE", "目录暂不可用")

    state["mode"] = "ok"
    monkeypatch.setattr(bridge, "_build_deep_agent", fake_build)
    monkeypatch.setattr(runtime_bridge, "interpret", fake_interpret)
    monkeypatch.setattr(runtime_bridge, "execute_data", boom_execute_data)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
        resp = await http.post(
            "/api/v1/genesis/workbench/turn",
            json={
                "wb_session_id": "wb_art_no_refresh",
                "session_instance_id": inst_id,
                "app_id": APP_ID,
                "context_tab_id": TAB_A,
                "agent_id": "default-general",
                "mode": "guided_auto",
                "turn_request_id": "req_err_detail_1",
                "user_prompt": "统计记录数",
                "page_snapshot": {"url": ORIGIN + "/index", "title": "首页"},
                "captured_apis": [{
                    "reqId": "req_1",
                    "method": "GET",
                    "urlPath": "/prod-api/cert/proofApply/list",
                    "itemsPath": "rows",
                    "itemCount": 1,
                    "sampleKeys": ["id"],
                }],
                "open_tabs": [{"tab_id": TAB_A, "app_id": APP_ID, "title": "云证明", "url": ORIGIN + "/index"}],
            },
        )
        assert resp.status_code == 200
        err_events = []
        for chunk in resp.text.split("\n\n"):
            ev, data = "", ""
            for line in chunk.splitlines():
                if line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:"):
                    data = line[5:].strip()
            if ev == "turn.error" and data:
                err_events.append(json.loads(data))
        assert len(err_events) == 1
        assert err_events[0]["code"] == "WORKBENCH_CATALOG_UNAVAILABLE"
        assert err_events[0]["detail_key"] == "workbenchRuntime.catalogUnavailable"
