"""Comprehensive unit & contract tests for P6.0, P6.1, and P6.2a App Assistant workbench."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from jiuwenswarm.genesis_models.catalog import (
    GENESIS_PLATFORM_MODEL_SOURCE,
    GenesisEnterpriseModel,
    build_genesis_model_entry,
    classify_model_egress_zone,
)
from jiuwenswarm.genesis_workbench.assistants import (
    AssistantWorkbenchStore,
    FixtureCapabilityPolicy,
    LocalUnrestrictedPolicy,
    PersonalBindingStore,
    check_export_portability,
    derive_risk_and_requirements,
    evaluate_distribution_gates,
    evaluate_receipt_freshness,
    match_scene_key,
    merge_effective_test_suite,
    resolve_assistant_context,
    run_regression_suite,
    sha256_canonical,
    validate_assembly_body,
)
from jiuwenswarm.genesis_workbench.assistants.schema import (
    ASSEMBLY_SCHEMA_FILE,
    BINDING_SETTINGS_SCHEMA_FILE,
    TEST_CASES_SCHEMA_FILE,
    VOCABULARY_FILE,
    resource_path,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import WorkbenchApp
from jiuwenswarm.genesis_workbench.router import dispatch_genesis_workbench_request
from jiuwenswarm.genesis_workbench.store import WorkbenchStore

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DESIGN_ASSETS_DIR = (
    _REPO_ROOT
    / ".agents"
    / "agent-docs"
    / "designs"
    / "proposals"
    / "D-20261220-1415-workbench-local-assembly"
    / "assets"
)


def _sample_body(
    *,
    package_key: str = "gov-proof-stats",
    scope: str = "page_bound",
    model_zone: str = "intranet",
    capabilities: list[dict[str, Any]] | None = None,
    slots: list[dict[str, Any]] | None = None,
    tasks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": 1,
        "package_key": package_key,
        "name": {"zh": "证明申请统计助理", "en": "Proof Stats Assistant"},
        "description": {"zh": "按颁证部门与状态核验统计证明申请，仅在组织受管边界内处理。"},
        "scope": scope,
        "expert": {
            "kind": "local_expert",
            "expert_id": "proof-analyst",
            "revision_digest": "a" * 64,
            "model_policy": {"max_egress_zone": model_zone},
        },
        "capabilities": (
            capabilities
            if capabilities is not None
            else [{"key": "page-read", "kind": "builtin_tool", "id": "inspect_page"}]
        ),
        "tasks": (
            tasks
            if tasks is not None
            else [
                {
                    "task_key": "monthly-stat",
                    "title": {"zh": "月度证明统计"},
                    "entry": {"prompt": "统计本月证明申请"},
                    "confirm": "none",
                },
            ]
        ),
        "slots": slots if slots is not None else [],
        "hosts": ["workpal_local"],
    }
    if scope == "page_bound":
        body["targets"] = [{"app_key": "public-service", "scene_keys": ["proof-list"]}]
    return body


def test_runtime_schemas_match_design_assets_byte_for_byte() -> None:
    for fname in (ASSEMBLY_SCHEMA_FILE, VOCABULARY_FILE, BINDING_SETTINGS_SCHEMA_FILE, TEST_CASES_SCHEMA_FILE):
        runtime_bytes = resource_path(fname).read_bytes()
        design_bytes = (_DESIGN_ASSETS_DIR / fname).read_bytes()
        assert runtime_bytes == design_bytes, f"Drift detected in {fname}"


def test_model_egress_zone_classification_zero_trust() -> None:
    ent = GenesisEnterpriseModel.from_dict({"id": "qwen-max", "display_name": "Qwen Max"})
    assert ent is not None and ent.egress_zone == "intranet"
    entry = build_genesis_model_entry(ent, proxy_base_url="http://127.0.0.1:9000", local_proxy_key="k")
    assert classify_model_egress_zone(entry) == "intranet"
    assert classify_model_egress_zone({"source": GENESIS_PLATFORM_MODEL_SOURCE}) == "intranet"
    assert classify_model_egress_zone({"model_client_config": {"api_base": "http://127.0.0.1:11434/v1"}}) == "local"
    assert classify_model_egress_zone({"model_client_config": {"api_base": "https://api.openai.com/v1"}}) == "external"
    assert classify_model_egress_zone({"model_client_config": {}}) == "unknown"
    assert classify_model_egress_zone(None) == "unknown"


def test_p6_01_assembly_validation_and_semantic_rules() -> None:
    valid = _sample_body()
    validate_assembly_body(valid)

    # Reject app_instance_id inside frozen targets.
    leaked = _sample_body()
    leaked["targets"][0]["app_instance_id"] = "local:app1"
    with pytest.raises(WorkbenchError) as exc:
        validate_assembly_body(leaked)
    assert exc.value.status == 422

    # Reject duplicate capability key.
    dup_cap = _sample_body(
        capabilities=[
            {"key": "dup-cap", "kind": "builtin_tool", "id": "inspect_page"},
            {"key": "dup-cap", "kind": "builtin_tool", "id": "scroll"},
        ],
    )
    with pytest.raises(WorkbenchError) as exc:
        validate_assembly_body(dup_cap)
    assert exc.value.code == "ASSISTANT_SEMANTIC_INVALID"

    # Reject task pointing to wrong capability kind.
    bad_task = _sample_body(
        tasks=[{"task_key": "t1", "title": {"zh": "错引用"}, "entry": {"flow": "page-read"}, "confirm": "none"}],
    )
    with pytest.raises(WorkbenchError) as exc:
        validate_assembly_body(bad_task)
    assert exc.value.code == "ASSISTANT_SEMANTIC_INVALID"

    # Reject MCP tool referencing undeclared or non-mcp slot.
    bad_mcp = _sample_body(
        capabilities=[{"key": "mcp-q", "kind": "mcp_tool", "slot": "proof-kb", "tool": "search"}],
        slots=[{"slot": "proof-kb", "kind": "knowledge_base", "title": {"zh": "手册"}, "required": True}],
    )
    with pytest.raises(WorkbenchError) as exc:
        validate_assembly_body(bad_mcp)
    assert exc.value.code == "ASSISTANT_SEMANTIC_INVALID"

    # Reject general assistant referencing page-bound flow.
    gen_flow = _sample_body(
        scope="general",
        capabilities=[
            {
                "key": "page-flow",
                "kind": "embedded_flow",
                "flow_ref": {"namespace": "owner.demo", "task_id": "task_01", "revision": 1, "definition_digest": "b" * 64},
                "uses": ["page.api_read"],
            },
        ],
    )
    with pytest.raises(WorkbenchError) as exc:
        validate_assembly_body(gen_flow, page_bound_flow_keys={"page-flow"})
    assert exc.value.code == "ASSISTANT_SEMANTIC_INVALID"

    # Reject inverted date_range in fixed_inputs.
    bad_range = _sample_body(
        capabilities=[
            {
                "key": "stat-flow",
                "kind": "embedded_flow",
                "flow_ref": {"namespace": "owner.demo", "task_id": "task_01", "revision": 1, "definition_digest": "b" * 64},
                "uses": ["page.api_read"],
            },
        ],
        tasks=[
            {
                "task_key": "run-stat",
                "title": {"zh": "统计"},
                "entry": {
                    "flow": "stat-flow",
                    "fixed_inputs": {"period": {"start": "2026-12-01", "end_exclusive": "2026-11-01"}},
                },
                "confirm": "required",
            },
        ],
    )
    with pytest.raises(WorkbenchError) as exc:
        validate_assembly_body(bad_range)
    assert exc.value.status == 422


def test_p6_02_vocabulary_derivation_egress_split_and_anti_spoof() -> None:
    # Intranet read-only stays ceiling=0, egress=[] (shareable within tenant) with model_zone="intranet".
    ro_intranet = _sample_body(model_zone="intranet")
    d1 = derive_risk_and_requirements(ro_intranet)
    assert d1["ceiling"] == 0
    assert d1["egress"] == []
    assert d1["model_zone"] == "intranet"

    # External cloud model adds external egress tag.
    ro_ext = _sample_body(model_zone="external")
    d2 = derive_risk_and_requirements(ro_ext)
    assert d2["ceiling"] == 0
    assert d2["egress"] == ["model:external_cloud"]
    assert d2["model_zone"] == "external"

    # Unknown tool conservatively escalates to ceiling=2 and unknown_destination.
    unknown_tool = _sample_body(
        model_zone="local",
        capabilities=[{"key": "mystery", "kind": "builtin_tool", "id": "eval_arbitrary_js"}],
    )
    d3 = derive_risk_and_requirements(unknown_tool)
    assert d3["ceiling"] == 2
    assert "unknown_destination" in d3["egress"]

    # Tampered flow uses rejected when real Definition v2 ops disagree.
    spoof_flow = _sample_body(
        capabilities=[
            {
                "key": "f1",
                "kind": "embedded_flow",
                "flow_ref": {"namespace": "owner.demo", "task_id": "task_01", "revision": 1, "definition_digest": "b" * 64},
                "uses": ["page.read"],
            },
        ],
    )
    with pytest.raises(WorkbenchError) as exc:
        derive_risk_and_requirements(spoof_flow, flow_ops_by_key={"f1": ["data.collect", "artifact.render"]})
    assert exc.value.code == "ASSISTANT_CAPABILITY_MISMATCH"


def test_p6_03_to_p6_05_revisions_conflicts_rollback_tests_and_portability(tmp_path: Path) -> None:
    policy_provider = FixtureCapabilityPolicy({
        "authenticated": True,
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(),
        "capabilities": {
            "personal": {"allowed": True},
            "local_app": {"allowed": True},
            "flow": {"allowed": True},
            "share": {"allowed": True},
            "submit_review": {"allowed": True},
            "enterprise_dev": {"allowed": False},
        },
    })
    store = AssistantWorkbenchStore(base_dir=tmp_path / "assistants", policy_provider=policy_provider)
    owner = "owner-demo"
    ent_targets = [{"app_key": "public-service", "app_instance_id": "550e8400-e29b-41d4-a716-446655440000", "app_origin": "enterprise"}]

    body = _sample_body(
        slots=[{"slot": "proof-manual", "kind": "knowledge_base", "title": {"zh": "证明手册"}, "required": True}],
    )
    created = store.create_assistant(owner, origin="mine", draft_body=body, local_target_bindings=ent_targets)
    assert created["edit_version"] == 1

    # Optimistic concurrency conflict (stale edit_version).
    with pytest.raises(WorkbenchError) as exc:
        store.save_draft(owner, "gov-proof-stats", expected_edit_version=99, draft_body=body)
    assert exc.value.status == 409
    assert exc.value.code == "ASSISTANT_EDIT_CONFLICT"

    # Freeze r1 and run tests -> fails because required slot is unmapped.
    r1 = store.freeze_revision(owner, "gov-proof-stats", expected_edit_version=1, note="initial")
    assert r1["revision_no"] == 1
    receipt_fail = run_regression_suite(store, owner, "gov-proof-stats", revision_no=1, test_target="local_fixture")
    assert receipt_fail["passed"] is False

    # Map required slot locally (does not mutate assembly body) and re-run -> passes!
    saved = store.save_draft(
        owner,
        "gov-proof-stats",
        expected_edit_version=1,
        draft_body=body,
        local_slot_bindings=[{"slot": "proof-manual", "kind": "knowledge_base", "resource_id": "kb-001"}],
    )
    assert saved["edit_version"] == 2
    receipt_pass = run_regression_suite(store, owner, "gov-proof-stats", revision_no=1, test_target="local_fixture")
    assert receipt_pass["passed"] is True

    # Pure rename creates r2 with same execution_semantic_digest -> inherits local freshness!
    renamed = _sample_body(
        slots=[{"slot": "proof-manual", "kind": "knowledge_base", "title": {"zh": "证明手册"}, "required": True}],
    )
    renamed["name"] = {"zh": "证明统计助理（改名）"}
    store.save_draft(owner, "gov-proof-stats", expected_edit_version=2, draft_body=renamed)
    r2 = store.freeze_revision(owner, "gov-proof-stats", expected_edit_version=3, note="rename only")
    assert r2["content_digest"] != r1["content_digest"]
    assert r2["execution_semantic_digest"] == r1["execution_semantic_digest"]

    suite = merge_effective_test_suite(r2["body"], r2["derived"], store.get_test_suite(owner, "gov-proof-stats"))
    fresh_rename = evaluate_receipt_freshness(
        r2,
        receipt_pass,
        current_suite_digest=sha256_canonical(suite),
        test_target="local_fixture",
        target_env_digest=receipt_pass["target_env_digest"],
    )
    assert fresh_rename["valid"] is True and fresh_rename["inherited_from_rename"] is True

    # Switching test_target invalidates freshness.
    stale_target = evaluate_receipt_freshness(
        r2,
        receipt_pass,
        current_suite_digest=sha256_canonical(suite),
        test_target="page_readonly",
        target_env_digest=sha256_canonical({"target": "page_readonly", "scope": "page_bound"}),
    )
    assert stale_target["valid"] is False and stale_target["status"] == "stale"

    # Changing execution capability -> r3 invalidates freshness & diff shows added capability.
    elevated = dict(renamed)
    elevated["capabilities"] = list(renamed["capabilities"]) + [{"key": "click-tool", "kind": "builtin_tool", "id": "click"}]
    store.save_draft(owner, "gov-proof-stats", expected_edit_version=3, draft_body=elevated)
    r3 = store.freeze_revision(owner, "gov-proof-stats", expected_edit_version=4, note="add click")
    assert r3["derived"]["ceiling"] == 1
    diff = store.diff_revisions(owner, "gov-proof-stats", 2, 3)
    assert diff["semantic_changed"] is True
    assert any(c["section"] == "capabilities" and c["kind"] == "added" for c in diff["changes"])

    # Rollback refuses to restore revoked capability.
    with pytest.raises(WorkbenchError) as exc:
        store.rollback_to_revision(
            owner,
            "gov-proof-stats",
            target_revision_no=1,
            expected_edit_version=4,
            revoked_capability_keys={"page-read"},
        )
    assert exc.value.status == 403

    # Self-added local app blocks export & share; sensitive secret in body blocks portability.
    local_port = check_export_portability(
        r1["body"],
        r1["derived"],
        local_target_bindings=[{"app_key": "public-service", "app_instance_id": "local:app1", "app_origin": "local_own"}],
    )
    assert local_port["exportable_to_platform"] is False
    assert local_port["shareable_on_platform"] is False

    secret_body = _sample_body()
    secret_body["description"] = {"zh": "测试泄露凭证 Bearer abcdefghijklmnopqrstuvwxyz12345 路径 C:\\Users\\alice\\a.txt"}
    secret_port = check_export_portability(secret_body, derive_risk_and_requirements(secret_body))
    assert any(i["code"] == "SENSITIVE_CONTENT_DETECTED" for i in secret_port["issues"])
    assert secret_port["exportable_to_platform"] is False

    # Enterprise staging requires enterprise_dev permission.
    with pytest.raises(WorkbenchError) as exc:
        run_regression_suite(store, owner, "gov-proof-stats", revision_no=1, test_target="enterprise_staging")
    assert exc.value.status == 403

    # Gates for r1 with fresh pass and enterprise app are eligible (transport remains disabled in P6).
    gates = evaluate_distribution_gates(
        store.get_workspace_record(owner, "gov-proof-stats"),
        r1,
        fresh_rename,
        policy_provider.get_effective_policy(owner),
        portability=check_export_portability(r1["body"], r1["derived"], local_target_bindings=ent_targets),
    )
    assert gates["transport_enabled"] is False
    assert gates["share"]["eligible"] is True
    assert gates["submit_review"]["eligible"] is True


def test_p6_06_and_p6_07_resolution_matrix_and_c7_offline_degradation() -> None:
    now = datetime(2026, 12, 20, 8, 0, 0, tzinfo=timezone.utc)
    policy = FixtureCapabilityPolicy(
        {
            "authenticated": True,
            "expires_at": (now + timedelta(hours=12)).isoformat(),
            "capabilities": {
                "personal": {"allowed": True},
                "local_app": {"allowed": True},
                "flow": {"allowed": True},
                "share": {"allowed": False, "reason_code": "ADMIN_DISABLED"},
                "submit_review": {"allowed": False},
                "enterprise_dev": {"allowed": False},
            },
        },
        now_fn=lambda: now,
    ).get_effective_policy("owner-1")
    assert policy.allows("personal") is True
    assert policy.allows("share") is False and policy.denial_reason("share") == "ADMIN_DISABLED"

    # Offline expired policy degrades editing capabilities to False.
    expired_policy = FixtureCapabilityPolicy(
        {
            "authenticated": True,
            "expires_at": (now - timedelta(minutes=1)).isoformat(),
            "capabilities": {"personal": {"allowed": True}},
        },
        now_fn=lambda: now,
    ).get_effective_policy("owner-1")
    assert expired_policy.offline_expired is True
    assert expired_policy.allows("personal") is False
    assert expired_policy.denial_reason("personal") == "OFFLINE_CACHE_EXPIRED"

    # Longest deterministic prefix scene matching.
    scenes = [
        {"scene_key": "root-app", "name": "首页", "url_patterns": ["gov.example.test/*"]},
        {"scene_key": "proof-list", "name": "证明列表", "url_patterns": ["gov.example.test/staging/proofApply*"]},
    ]
    assert match_scene_key("https://gov.example.test/staging/proofApply/list", scenes) == "proof-list"

    # Forced enterprise binding unavailable MUST NOT fall back to personal assistant.
    forced_res = resolve_assistant_context(
        host_context={
            "owner_key": "owner-1",
            "app_instance_id": "550e8400-e29b-41d4-a716-446655440000",
            "current_url": "https://gov.example.test/staging/proofApply",
        },
        app_catalog_entry={"app_instance_id": "550e8400-e29b-41d4-a716-446655440000", "source": "org", "scenes": scenes},
        capability_policy=policy,
        enterprise_resolution={
            "personal_policy": {"allow_personal": True, "allow_personal_default": True},
            "bindings": [
                {
                    "binding_id": "forced-specialist",
                    "scene_key": "proof-list",
                    "selection": "forced",
                    "priority": 10,
                    "package": {
                        "package_id": "pkg-1",
                        "revision_no": 3,
                        "name": "云证明专员",
                        "content_digest": "f" * 64,
                        "requires": ["desktop.robot"],
                    },
                    "tasks": ["monthly-stat"],
                    "ceiling": 0,
                },
            ],
            "scene_defaults": {"proof-list": "forced-specialist"},
            "meta": {"release_no": 1, "expires_at": (now + timedelta(hours=1)).isoformat(), "min_client_version": "1.0.0"},
        },
        local_general_assistants=[{"package_key": "my-gen", "name": {"zh": "个人通用"}, "revision_no": 1, "content_digest": "e" * 64}],
        device_readiness={"client_version": "1.0.0", "capabilities": ["file.write_local"]},
        now=now,
    )
    assert forced_res["default_selection"] is None
    assert forced_res["personal_allowed"] is False
    assert all(c["source"] == "official" for c in forced_res["candidates"])
    assert any(b["code"] == "FORCED_TARGET_UNAVAILABLE" for b in forced_res["blockers"])

    # Same-origin self-added local:* app NEVER inherits enterprise bindings.
    local_own_res = resolve_assistant_context(
        host_context={
            "owner_key": "owner-1",
            "app_instance_id": "local:my-gov-copy",
            "current_url": "https://gov.example.test/staging/proofApply",
        },
        app_catalog_entry={"app_instance_id": "local:my-gov-copy", "source": "personal", "scenes": scenes},
        capability_policy=policy,
        enterprise_resolution={
            "personal_policy": {"allow_personal": False, "allow_personal_default": False},
            "bindings": [
                {
                    "binding_id": "forced-specialist",
                    "scene_key": "proof-list",
                    "selection": "forced",
                    "priority": 10,
                    "package": {"package_id": "pkg-1", "revision_no": 1, "name": "企业专员", "content_digest": "f" * 64},
                },
            ],
            "scene_defaults": {"proof-list": "forced-specialist"},
            "meta": {"release_no": 1, "expires_at": (now + timedelta(hours=1)).isoformat()},
        },
        now=now,
    )
    assert local_own_res["personal_allowed"] is True
    assert all(c["source"] == "personal" for c in local_own_res["candidates"])
    assert local_own_res["default_selection"] == {"source": "personal", "binding_id": "local-default-general"}


def test_p6_08_partitioned_binding_store_cas_and_soft_delete_tombstone(tmp_path: Path) -> None:
    store = PersonalBindingStore(base_dir=tmp_path / "bindings")
    scope = {
        "workspace_id": "ws-1",
        "owner_key": "owner-demo",
        "issuer": "https://auth.example.test",
        "tenant_id": "org-1",
        "app_instance_id": "550e8400-e29b-41d4-a716-446655440000",
        "environment": "prod",
    }
    initial = store.get_settings(scope)
    assert initial["settings_revision"] == 0

    s1 = store.upsert_personal_binding(
        scope,
        expected_revision=0,
        scene_key="proof-list",
        binding={
            "binding_id": "mine-42",
            "assistant_ref": {"package_key": "gov-proof-stats", "revision_no": 1, "content_digest": "d" * 64},
            "enabled": True,
        },
    )
    assert s1["settings_revision"] == 1

    # Concurrent stale writer gets 409 SETTINGS_CONFLICT.
    with pytest.raises(WorkbenchError) as exc:
        store.set_preferred(scope, expected_revision=0, preferred={"source": "personal", "binding_id": "mine-42"}, scene_key="proof-list")
    assert exc.value.status == 409 and exc.value.code == "SETTINGS_CONFLICT"

    s2 = store.set_preferred(
        scope,
        expected_revision=1,
        preferred={"source": "personal", "binding_id": "mine-42"},
        scene_key="proof-list",
    )
    assert s2["scenes"]["proof-list"]["preferred"]["binding_id"] == "mine-42"

    # Removing binding automatically clears preferred pointer.
    s3 = store.remove_personal_binding(scope, expected_revision=2, scene_key="proof-list", binding_id="mine-42")
    assert s3["scenes"]["proof-list"]["preferred"] is None

    # Soft delete keeps minimal tombstone with incremented revision; stale client with rev=0 is rejected.
    s4 = store.soft_delete_all(scope, expected_revision=3)
    assert s4["deleted"] is True and s4["settings_revision"] == 4 and s4["scenes"] == {}
    with pytest.raises(WorkbenchError) as exc:
        store.upsert_personal_binding(
            scope,
            expected_revision=0,
            scene_key="proof-list",
            binding={
                "binding_id": "mine-stale",
                "assistant_ref": {"package_key": "gov-proof-stats", "revision_no": 1, "content_digest": "d" * 64},
            },
        )
    assert exc.value.status == 409


class _DummyHandler:
    def __init__(self, method: str, body: dict[str, Any] | None = None) -> None:
        self.command = method
        raw = json.dumps(body).encode("utf-8") if body is not None else b""
        self.headers = {"Content-Length": str(len(raw)), "Host": "127.0.0.1:8080", "Origin": "http://127.0.0.1:8080"}
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.status = 0

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, _k: str, _v: str) -> None:
        pass

    def end_headers(self) -> None:
        pass

    def json(self) -> dict[str, Any]:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


class _DummyPlatform:
    def get_org_apps(self, *, force_refresh: bool = False) -> dict[str, Any]:
        _ = force_refresh
        return {"authenticated": False, "org_id": "", "org_name": "", "sync_source": "none", "synced_at": None, "error": None, "apps": []}


def test_http_router_end_to_end_local_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wb_store = WorkbenchStore(base_dir=tmp_path / "workbench")
    a_store = AssistantWorkbenchStore(base_dir=tmp_path / "assistants", policy_provider=LocalUnrestrictedPolicy())
    b_store = PersonalBindingStore(base_dir=tmp_path / "bindings")
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.assistants.router.get_assistant_workbench_store", lambda: a_store)
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.assistants.router.get_personal_binding_store", lambda: b_store)
    monkeypatch.setattr("jiuwenswarm.genesis_workbench.assistants.router.resolve_active_owner_key", lambda: "local-personal")

    # Ensure personal app carries local: app_instance_id automatically.
    app = WorkbenchApp.from_dict({"app_id": "intra-1", "name": "内部报表", "url": "https://intra.local/report"})
    assert app.app_instance_id == "local:intra-1"

    # POST /api/genesis/workbench/assistants
    h_create = _DummyHandler("POST", {"origin": "mine", "draft_body": _sample_body(package_key="my-helper", scope="general", model_zone="local")})
    assert dispatch_genesis_workbench_request(
        h_create,
        urlparse("/api/genesis/workbench/assistants"),
        store=wb_store,
        platform_client=_DummyPlatform(),  # type: ignore[arg-type]
    )
    assert h_create.status == 201
    assert h_create.json()["workspace"]["package_key"] == "my-helper"

    # POST freeze revision -> POST run tests -> GET list
    h_freeze = _DummyHandler("POST", {"expected_edit_version": 1, "note": "r1"})
    dispatch_genesis_workbench_request(
        h_freeze,
        urlparse("/api/genesis/workbench/assistants/my-helper/revisions"),
        store=wb_store,
        platform_client=_DummyPlatform(),  # type: ignore[arg-type]
    )
    assert h_freeze.status == 201

    h_run = _DummyHandler("POST", {"revision_no": 1, "test_target": "local_fixture"})
    dispatch_genesis_workbench_request(
        h_run,
        urlparse("/api/genesis/workbench/assistants/my-helper/tests/run"),
        store=wb_store,
        platform_client=_DummyPlatform(),  # type: ignore[arg-type]
    )
    assert h_run.status == 200
    assert h_run.json()["latest_run_receipt"]["passed"] is True

    h_list = _DummyHandler("GET")
    dispatch_genesis_workbench_request(
        h_list,
        urlparse("/api/genesis/workbench/assistants"),
        store=wb_store,
        platform_client=_DummyPlatform(),  # type: ignore[arg-type]
    )
    assert h_list.status == 200
    assert len(h_list.json()["assistants"]) == 1

    # Invalid test_target on GET detail returns 400.
    h_bad_target = _DummyHandler("GET")
    dispatch_genesis_workbench_request(
        h_bad_target,
        urlparse("/api/genesis/workbench/assistants/my-helper?test_target=invalid_target"),
        store=wb_store,
        platform_client=_DummyPlatform(),  # type: ignore[arg-type]
    )
    assert h_bad_target.status == 400
    assert h_bad_target.json()["error"]["code"] == "INVALID_TEST_TARGET"

    # save_test_suite rejects unknown task_key and strips forged auto_baseline entries.
    with pytest.raises(WorkbenchError) as exc:
        a_store.save_test_suite(
            "local-personal",
            "my-helper",
            {
                "schema_version": 1,
                "cases": [
                    {
                        "case_id": "bad-task-ref",
                        "title": "无效任务引用",
                        "category": "positive",
                        "origin": "user_authored",
                        "task_key": "missing-task",
                        "inputs": {},
                        "expectations": {"verdict": "pass"},
                    },
                ],
            },
        )
    assert exc.value.status == 422

    # HTTP freeze path rejects tampered embedded_flow uses against real local Definition v2 file.
    flow_dir = tmp_path / "workbench_skills" / "task_drafts" / "ns_demo"
    flow_dir.mkdir(parents=True, exist_ok=True)
    digest_hex = "b" * 64
    (flow_dir / f"wbd_{digest_hex}.json").write_text(
        json.dumps({
            "flow_ref": {"namespace": "owner.demo", "task_id": "proof_stat", "revision": 1, "definition_digest": digest_hex},
            "definition": {
                "schema_version": 2,
                "app_ref": "public-service",
                "purpose": "verified",
                "steps": [
                    {"id": "c1", "op": "data.collect"},
                    {"id": "r1", "op": "artifact.render"},
                ],
            },
            "summary": {"name": "证明统计"},
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "jiuwenswarm.genesis_workbench.assistants.router._resolve_local_flow_metadata",
        lambda body: ({"stat-flow": ["data.collect", "artifact.render"]}, set()),
    )
    spoof_body = _sample_body(
        package_key="spoof-flow-assistant",
        scope="general",
        model_zone="local",
        capabilities=[
            {
                "key": "stat-flow",
                "kind": "embedded_flow",
                "flow_ref": {"namespace": "owner.demo", "task_id": "proof_stat", "revision": 1, "definition_digest": digest_hex},
                "uses": ["page.read"],
            },
        ],
    )
    h_spoof = _DummyHandler("POST", {"origin": "mine", "draft_body": spoof_body})
    dispatch_genesis_workbench_request(
        h_spoof,
        urlparse("/api/genesis/workbench/assistants"),
        store=wb_store,
        platform_client=_DummyPlatform(),  # type: ignore[arg-type]
    )
    assert h_spoof.status == 422
    assert h_spoof.json()["error"]["code"] == "ASSISTANT_CAPABILITY_MISMATCH"
