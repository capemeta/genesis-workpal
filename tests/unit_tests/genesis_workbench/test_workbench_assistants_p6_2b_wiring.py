"""P6.2b Runtime Wiring, Binding v2 Isolation, Empty-Set Hardening, and FastAPI Extension Routes Tests.

Covers:
- P6-09 (T20): Binding v2 persistence & 409 conflict on official/shared/personal switch,
  empty allowed_skills=[] / allowed_mcps=[] preservation (never coerced to None),
  and WorkbenchExecution.create_session + match_context binding identity isolation.
- P6-10: Historical sessions retain original binding_identity with read_only_history=True
  and v1 backward compatibility.
- Real WorkbenchExecutionSnapshotProvider against persisted history_store + RunStateStore,
  including tombstone owner preservation (410 for owner, 403 for cross-owner, no traversal).
- FastAPI runtime_bridge /extensions/* endpoints end-to-end.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.assistants.extension_runtime import (
    ExtensionRuntimeService,
)
from jiuwenswarm.genesis_workbench.assistants.runtime_snapshot_adapter import (
    WorkbenchExecutionSnapshotProvider,
    apply_resolved_assistant_constraints,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.history_store import (
    delete_session,
    ensure_session_binding,
    get_session_detail,
    list_app_sessions,
    save_session_snapshot,
)
from jiuwenswarm.genesis_workbench.runtime_bridge import register_workbench_http_routes
from jiuwenswarm.genesis_workbench.runtime_execution import WorkbenchExecution


def _make_agent() -> WorkbenchAgentOption:
    return WorkbenchAgentOption(
        agent_id="agent-alpha",
        name="Alpha Agent",
        kind="expert",
        description="Test agent",
        source="user",
        skills=["skill-a", "skill-b"],
        mcps=["mcp-1", "mcp-2"],
        tool_allowlist=["browser_read", "browser_write"],
        knowledge_bases=["kb-1", "kb-2"],
        dynamic_app_skills=True,
    )


def _create_verified_persisted_run(
    base_dir: Path,
    *,
    owner: str = "alice",
    wb_session_id: str = "wbs-real-001",
    run_id: str = "run-real-001",
    verification: str = "verified",
    status: str = "completed",
    binding_source: str = "personal",
    binding_id: str = "bind-personal-001",
) -> Path:
    session_dir = base_dir / wb_session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    ensure_session_binding(
        session_dir,
        app_id="app-oa",
        owner_key=owner,
        runtime_binding={
            "context_tab_id": "tab-oa-1",
            "agent_id": "agent-alpha",
            "mode": "read_only",
            "policy_digest": "p" * 64,
            "app_instance_id": "oa-prod-01",
            "environment": "prod",
            "scene_key": "approval-list",
            "binding_source": binding_source,
            "binding_id": binding_id,
            "assistant_ref": {
                "kind": "personal",
                "package_key": "oa-helper",
                "revision_no": 2,
                "content_digest": "a" * 64,
            },
        },
    )
    run_store = RunStateStore(session_dir / "runtime_runs")
    run_store.save_state(
        run_id,
        {
            "run_id": run_id,
            "task_id": "task-oa-stats",
            "status": status,
            "state_version": 3,
            "scope_summary": "本月 OA 审批已核验汇总",
            "verification": verification,
            "quality": {
                "verification": verification,
                "distinct_keys": 42,
            },
            "summary_dimensions": [
                {
                    "name": "审批状态",
                    "buckets": [
                        {"label": "已通过", "count": 30},
                        {"label": "待复核", "count": 12},
                    ],
                },
            ],
        },
    )
    return session_dir


# ---------------------------------------------------------------------------
# P6-09 (T20): Empty capability set hardening & Binding v2 isolation
# ---------------------------------------------------------------------------


def test_apply_resolved_assistant_constraints_preserves_explicit_empty_sets() -> None:
    agent = _make_agent()
    constrained = apply_resolved_assistant_constraints(
        agent,
        allowed_skills=[],
        allowed_mcps=[],
        allowed_tools=[],
        allowed_knowledge_bases=[],
    )
    assert constrained.skills == []
    assert constrained.mcps == []
    assert constrained.tool_allowlist == []
    assert constrained.knowledge_bases == []
    assert constrained.dynamic_app_skills is False
    # Original agent dataclass remains untouched
    assert agent.skills == ["skill-a", "skill-b"]
    assert agent.dynamic_app_skills is True


def test_apply_resolved_assistant_constraints_intersects_allowed_subsets() -> None:
    agent = _make_agent()
    constrained = apply_resolved_assistant_constraints(
        agent,
        allowed_skills=["skill-b", "skill-nonexistent"],
        allowed_mcps=["mcp-1"],
        allowed_tools=["browser_read"],
        allowed_knowledge_bases=["kb-2"],
    )
    assert constrained.skills == ["skill-b"]
    assert constrained.mcps == ["mcp-1"]
    assert constrained.tool_allowlist == ["browser_read"]
    assert constrained.knowledge_bases == ["kb-2"]
    assert constrained.dynamic_app_skills is False


def test_binding_v2_rejects_switching_binding_source_or_id_with_409(tmp_path: Path) -> None:
    session_dir = tmp_path / "wbs-switch-01"
    session_dir.mkdir(parents=True, exist_ok=True)
    ensure_session_binding(
        session_dir,
        app_id="app-oa",
        owner_key="alice",
        runtime_binding={
            "context_tab_id": "tab-oa-1",
            "agent_id": "agent-alpha",
            "mode": "read_only",
            "policy_digest": "p" * 64,
            "app_instance_id": "oa-prod-01",
            "scene_key": "approval-list",
            "binding_source": "official",
            "binding_id": "official:oa:v1",
        },
    )

    # Switching official -> personal on the SAME session must fail with 409
    with pytest.raises(WorkbenchError) as exc_info:
        ensure_session_binding(
            session_dir,
            app_id="app-oa",
            owner_key="alice",
            runtime_binding={
                "context_tab_id": "tab-oa-1",
                "agent_id": "agent-alpha",
                "mode": "read_only",
                "policy_digest": "p" * 64,
                "app_instance_id": "oa-prod-01",
                "scene_key": "approval-list",
                "binding_source": "personal",
                "binding_id": "personal:oa:v2",
            },
        )
    assert exc_info.value.status == 409
    assert exc_info.value.code == "WORKBENCH_SESSION_TARGET_CHANGED"

    # Omitting v2 binding fields on a v2 session must also fail with 409 (no silent downgrade)
    with pytest.raises(WorkbenchError) as exc_omit:
        ensure_session_binding(
            session_dir,
            app_id="app-oa",
            owner_key="alice",
            runtime_binding={
                "context_tab_id": "tab-oa-1",
                "agent_id": "agent-alpha",
                "mode": "read_only",
                "policy_digest": "p" * 64,
            },
        )
    assert exc_omit.value.status == 409
    assert exc_omit.value.code == "WORKBENCH_SESSION_TARGET_CHANGED"

    # Switching scene_key on the SAME session must also fail with 409
    with pytest.raises(WorkbenchError) as exc_scene:
        ensure_session_binding(
            session_dir,
            app_id="app-oa",
            owner_key="alice",
            runtime_binding={
                "context_tab_id": "tab-oa-1",
                "agent_id": "agent-alpha",
                "mode": "read_only",
                "policy_digest": "p" * 64,
                "app_instance_id": "oa-prod-01",
                "scene_key": "expense-list",
                "binding_source": "official",
                "binding_id": "official:oa:v1",
            },
        )
    assert exc_scene.value.status == 409


def test_runtime_execution_create_and_match_context_enforces_binding_v2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.genesis_workbench.history_store._sessions_root",
        lambda base_dir=None: (base_dir or tmp_path),
    )
    agent = _make_agent()
    rt = WorkbenchExecution(
        owner=lambda: "alice",
        agent_for=lambda _id: agent,
        origins_for=lambda _app, _ag: ["https://oa.example.com"],
        skills_dir=None,
    )

    tab_id = "tab_" + "a" * 32

    # Invalid binding_source rejected with 400
    with pytest.raises(WorkbenchError) as bad_exc:
        rt.create_session({
            "wb_session_id": "wbs_v2_bad_01",
            "request_id": "wbs_v2_bad_01",
            "app_id": "app-oa",
            "context_tab_id": tab_id,
            "agent_id": "agent-alpha",
            "mode": "read_only",
            "binding_source": "untrusted",
        })
    assert bad_exc.value.status == 400

    res = rt.create_session({
        "wb_session_id": "wbs_v2_ok_01",
        "request_id": "wbs_v2_ok_01",
        "app_id": "app-oa",
        "context_tab_id": tab_id,
        "agent_id": "agent-alpha",
        "mode": "read_only",
        "app_instance_id": "oa-prod-01",
        "environment": "prod",
        "scene_key": "approval-list",
        "binding_source": "shared",
        "binding_id": "share-001",
        "assistant_ref": {"kind": "shared", "package_key": "oa-shared", "revision_no": 1},
    })
    assert res["binding_ref"]["source"] == "shared"
    assert res["binding_ref"]["id"] == "share-001"
    assert res["binding_ref"]["app_instance_id"] == "oa-prod-01"
    assert res["binding_ref"]["scene_key"] == "approval-list"

    # Matching same context passes
    rt.match_context({
        "wb_session_id": "wbs_v2_ok_01",
        "session_instance_id": res["session_instance_id"],
        "app_id": "app-oa",
        "context_tab_id": tab_id,
        "agent_id": "agent-alpha",
        "mode": "read_only",
        "binding_source": "shared",
        "binding_id": "share-001",
        "app_instance_id": "oa-prod-01",
        "scene_key": "approval-list",
    })

    # Switching binding_source fails with 409
    with pytest.raises(WorkbenchError) as switch_exc:
        rt.match_context({
            "wb_session_id": "wbs_v2_ok_01",
            "session_instance_id": res["session_instance_id"],
            "app_id": "app-oa",
            "context_tab_id": tab_id,
            "agent_id": "agent-alpha",
            "mode": "read_only",
            "binding_source": "personal",
            "binding_id": "share-001",
        })
    assert switch_exc.value.status == 409

    # Switching binding_id fails with 409
    with pytest.raises(WorkbenchError) as id_exc:
        rt.match_context({
            "wb_session_id": "wbs_v2_ok_01",
            "session_instance_id": res["session_instance_id"],
            "app_id": "app-oa",
            "context_tab_id": tab_id,
            "agent_id": "agent-alpha",
            "mode": "read_only",
            "binding_source": "shared",
            "binding_id": "share-999",
        })
    assert id_exc.value.status == 409

    # Session without scene_key must reject incoming scene_key with 409
    res_no_scene = rt.create_session({
        "wb_session_id": "wbs_v2_noscene",
        "request_id": "wbs_v2_noscene",
        "app_id": "app-oa",
        "context_tab_id": tab_id,
        "agent_id": "agent-alpha",
        "mode": "read_only",
        "binding_source": "official",
        "binding_id": "official:oa:v1",
    })
    with pytest.raises(WorkbenchError) as inject_scene_exc:
        rt.match_context({
            "wb_session_id": "wbs_v2_noscene",
            "session_instance_id": res_no_scene["session_instance_id"],
            "app_id": "app-oa",
            "context_tab_id": tab_id,
            "agent_id": "agent-alpha",
            "mode": "read_only",
            "binding_source": "official",
            "binding_id": "official:oa:v1",
            "scene_key": "injected-scene",
        })
    assert inject_scene_exc.value.status == 409


# ---------------------------------------------------------------------------
# P6-10: Historical sessions preserve original binding_identity read-only
# ---------------------------------------------------------------------------


def test_history_sessions_expose_original_binding_identity_readonly(tmp_path: Path) -> None:
    session_dir = tmp_path / "wbs-hist-01"
    session_dir.mkdir(parents=True, exist_ok=True)
    ensure_session_binding(
        session_dir,
        app_id="app-oa",
        owner_key="alice",
        runtime_binding={
            "context_tab_id": "tab-oa-1",
            "agent_id": "agent-alpha",
            "mode": "read_only",
            "policy_digest": "p" * 64,
            "app_instance_id": "oa-prod-01",
            "environment": "prod",
            "scene_key": "approval-list",
            "binding_source": "shared",
            "binding_id": "share-abc",
            "assistant_ref": {"kind": "shared", "package_key": "oa-shared", "revision_no": 3},
        },
    )
    import json as _json
    persisted_binding = _json.loads((session_dir / "binding.json").read_text(encoding="utf-8"))
    save_session_snapshot(
        wb_session_id="wbs-hist-01",
        app_id="app-oa",
        app_name="OA 系统",
        agent_id="agent-alpha",
        agent_name="Alpha",
        messages=[
            {"id": "m1", "role": "user", "content": "汇总今日待办"},
            {"id": "m2", "role": "assistant", "content": "共 12 条待办"},
        ],
        owner_key="alice",
        base_dir=tmp_path,
        session_instance_id=persisted_binding["session_instance_id"],
    )

    sessions = list_app_sessions("app-oa", owner_key="alice", base_dir=tmp_path)
    assert len(sessions) == 1
    ident = sessions[0]["binding_identity"]
    assert ident["schema_version"] == 2
    assert ident["binding_source"] == "shared"
    assert ident["binding_id"] == "share-abc"
    assert ident["read_only_history"] is True
    assert ident["assistant_ref"]["package_key"] == "oa-shared"

    detail = get_session_detail("wbs-hist-01", owner_key="alice", base_dir=tmp_path)
    assert detail["session"]["binding_identity"]["binding_source"] == "shared"
    assert detail["session"]["binding_identity"]["read_only_history"] is True


# ---------------------------------------------------------------------------
# P6.3 + P6.2b: Real WorkbenchExecutionSnapshotProvider & Tombstone Security
# ---------------------------------------------------------------------------


def test_real_snapshot_provider_runs_formatter_and_enforces_tombstone_security(tmp_path: Path) -> None:
    _create_verified_persisted_run(tmp_path, owner="alice", wb_session_id="wbs-real-001", run_id="run-real-001")

    provider = WorkbenchExecutionSnapshotProvider(
        sessions_base_dir=tmp_path,
        workspace_root=tmp_path / "ext_ws",
    )
    service = ExtensionRuntimeService(
        workspace_root=tmp_path / "ext_ws",
        source_provider=provider,
    )

    preview = service.create_preview(
        workspace_id="ws-default",
        owner_key="alice",
        source_session_id="wbs-real-001",
        source_run_id="run-real-001",
        extension_id="fmt-summary_bullets@1",
        slot="format_summary",
        contract_id="status_counts@1",
        receiver_kind="local_formatter",
        receiver_id="summary_bullets@1",
        receiver_revision_digest="1" * 64,
        purpose="format",
        model_egress_zone="local",
    )
    assert preview["confirmation_mode"] == "inline_quick_apply"
    assert preview["projected_fields"]["total_count"] == 42

    run = service.confirm_and_run(
        workspace_id="ws-default",
        owner_key="alice",
        request_id="req-real-001",
        preview_id=preview["preview_id"],
        preview_digest=preview["preview_digest"],
        expected_source_state_version=preview["source_run_ref"]["source_state_version"],
    )
    assert run["status"] == "completed"
    assert run["result_kind"] == "deterministic_format"
    assert "42" in run["output"]["formatted_markdown"]

    # Path traversal session_id safely returns 404
    with pytest.raises(WorkbenchError) as trav_exc:
        service.create_preview(
            workspace_id="ws-default",
            owner_key="alice",
            source_session_id="../etc/passwd",
            source_run_id="run-real-001",
            extension_id="fmt-summary_bullets@1",
            slot="format_summary",
            contract_id="status_counts@1",
            receiver_kind="local_formatter",
            receiver_id="summary_bullets@1",
            receiver_revision_digest="1" * 64,
            purpose="format",
            model_egress_zone="local",
        )
    assert trav_exc.value.status == 404

    # Delete real session -> owner gets 410 SOURCE_SESSION_DELETED; other user gets 403 SOURCE_ACCESS_DENIED
    delete_session("wbs-real-001", owner_key="alice", base_dir=tmp_path)

    with pytest.raises(WorkbenchError) as del_owner_exc:
        service.create_preview(
            workspace_id="ws-default",
            owner_key="alice",
            source_session_id="wbs-real-001",
            source_run_id="run-real-001",
            extension_id="fmt-summary_bullets@1",
            slot="format_summary",
            contract_id="status_counts@1",
            receiver_kind="local_formatter",
            receiver_id="summary_bullets@1",
            receiver_revision_digest="1" * 64,
            purpose="format",
            model_egress_zone="local",
        )
    assert del_owner_exc.value.status == 410
    assert del_owner_exc.value.code == "SOURCE_SESSION_DELETED"

    with pytest.raises(WorkbenchError) as del_other_exc:
        service.create_preview(
            workspace_id="ws-default",
            owner_key="bob",
            source_session_id="wbs-real-001",
            source_run_id="run-real-001",
            extension_id="fmt-summary_bullets@1",
            slot="format_summary",
            contract_id="status_counts@1",
            receiver_kind="local_formatter",
            receiver_id="summary_bullets@1",
            receiver_revision_digest="1" * 64,
            purpose="format",
            model_egress_zone="local",
        )
    assert del_other_exc.value.status == 403
    assert del_other_exc.value.code == "SOURCE_ACCESS_DENIED"


def test_real_snapshot_provider_blocks_unverified_run(tmp_path: Path) -> None:
    _create_verified_persisted_run(
        tmp_path,
        owner="alice",
        wb_session_id="wbs-unverified-01",
        run_id="run-unverified-01",
        verification="fail",
    )
    provider = WorkbenchExecutionSnapshotProvider(
        sessions_base_dir=tmp_path,
        workspace_root=tmp_path / "ext_ws",
    )
    service = ExtensionRuntimeService(workspace_root=tmp_path / "ext_ws", source_provider=provider)
    with pytest.raises(WorkbenchError) as exc_info:
        service.create_preview(
            workspace_id="ws-default",
            owner_key="alice",
            source_session_id="wbs-unverified-01",
            source_run_id="run-unverified-01",
            extension_id="fmt-summary_bullets@1",
            slot="format_summary",
            contract_id="status_counts@1",
            receiver_kind="local_formatter",
            receiver_id="summary_bullets@1",
            receiver_revision_digest="1" * 64,
            purpose="format",
            model_egress_zone="local",
        )
    assert exc_info.value.status == 422
    assert exc_info.value.code == "SOURCE_NOT_VERIFIED"


# ---------------------------------------------------------------------------
# FastAPI runtime_bridge /extensions/* routes end-to-end
# ---------------------------------------------------------------------------


def test_runtime_bridge_fastapi_extension_routes_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_verified_persisted_run(
        tmp_path,
        owner="local",
        wb_session_id="wbs-http-001",
        run_id="run-http-001",
    )
    ext_service = ExtensionRuntimeService(
        workspace_root=tmp_path / "ext_ws",
        source_provider=WorkbenchExecutionSnapshotProvider(
            sessions_base_dir=tmp_path,
            workspace_root=tmp_path / "ext_ws",
        ),
    )
    monkeypatch.setattr(
        "jiuwenswarm.genesis_workbench.runtime_bridge.get_extension_runtime_service",
        lambda: ext_service,
    )
    monkeypatch.setattr(
        "jiuwenswarm.genesis_workbench.runtime_bridge._active_owner_key",
        lambda: "local",
    )

    app = FastAPI()
    register_workbench_http_routes(app)
    client = TestClient(app, base_url="http://127.0.0.1:19000", client=("127.0.0.1", 50000))

    headers = {
        "Origin": "http://127.0.0.1:19000",
        "Host": "127.0.0.1:19000",
    }

    r_contracts = client.get("/api/v1/genesis/workbench/extensions/contracts", headers=headers)
    assert r_contracts.status_code == 200
    assert any(c["contract_id"] == "status_counts@1" for c in r_contracts.json()["contracts"])

    r_cfg = client.get("/api/v1/genesis/workbench/extensions/delegate-config", headers=headers)
    assert r_cfg.status_code == 200
    assert r_cfg.json()["delegate_config"]["enabled"] is False

    r_preview = client.post(
        "/api/v1/genesis/workbench/extensions/preview",
        headers=headers,
        json={
            "source_session_id": "wbs-http-001",
            "source_run_id": "run-http-001",
            "extension_id": "fmt-summary_bullets@1",
            "slot": "format_summary",
            "input_contract": "status_counts@1",
            "receiver_kind": "local_formatter",
            "receiver_id": "summary_bullets@1",
            "receiver_revision_digest": "1" * 64,
            "purpose": "format",
            "model_egress_zone": "local",
        },
    )
    assert r_preview.status_code == 201
    preview = r_preview.json()["preview"]

    r_run = client.post(
        "/api/v1/genesis/workbench/extensions/runs",
        headers=headers,
        json={
            "request_id": "req-http-001",
            "preview_id": preview["preview_id"],
            "preview_digest": preview["preview_digest"],
            "expected_source_state_version": preview["source_run_ref"]["source_state_version"],
        },
    )
    assert r_run.status_code == 200
    run_id = r_run.json()["run"]["ext_run_id"]
    assert r_run.json()["run"]["status"] == "completed"

    r_get = client.get(f"/api/v1/genesis/workbench/extensions/runs/{run_id}", headers=headers)
    assert r_get.status_code == 200
    assert r_get.json()["run"]["ext_run_id"] == run_id

    r_cancel = client.post(f"/api/v1/genesis/workbench/extensions/runs/{run_id}/cancel", headers=headers)
    assert r_cancel.status_code == 200
    # Already completed -> terminal state preserved
    assert r_cancel.json()["run"]["status"] == "completed"
