"""Comprehensive P7.0-P7.3 unit & cross-repo contract tests for WorkPal App Assistants."""

from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import stat
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse
import zipfile

import httpx
import pytest

from jiuwenswarm.genesis_auth.config import ASSIST_SCOPE, DEFAULT_SCOPES, GenesisAuthConfig, has_assist_scope
from jiuwenswarm.genesis_auth.errors import GenesisAuthError
from jiuwenswarm.genesis_workbench.assistants.managed_cache import (
    ManagedDistributionStore,
    PlatformCapabilityPolicy,
)
from jiuwenswarm.genesis_workbench.assistants.package_codec import (
    ArchiveLimits,
    PackageContractError,
    build_package_zip,
    compute_bundle_sha256,
    compute_content_digest,
    export_frozen_revision_to_zip,
    inspect_package_zip,
    read_package_zip,
)
from jiuwenswarm.genesis_workbench.assistants.package_installer import (
    ManagedPackageInstaller,
    evaluate_install_report,
)
from jiuwenswarm.genesis_workbench.assistants.router import dispatch_assistant_workbench_request
from jiuwenswarm.genesis_workbench.assistants.store import AssistantWorkbenchStore
from jiuwenswarm.genesis_workbench.assistants.test_runner import run_regression_suite
from jiuwenswarm.genesis_workbench.assistants.worker_assist_client import (
    WorkerAssistApiError,
    WorkerAssistPlatformClient,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

PLATFORM_FIXTURES_DIR = (
    Path(__file__).resolve().parents[4]
    / "genesis-ai"
    / "genesis-ai-platform"
    / "contracts"
    / "workpal_assist"
    / "fixtures"
)


def _load_fixture_files(fixture_dir: Path) -> tuple[str, dict[str, bytes]]:
    files_root = fixture_dir / "files"
    files: dict[str, bytes] = {}
    for path in sorted(files_root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(files_root).as_posix()
            files[rel] = path.read_bytes()
    manifest = json.loads(files["manifest.json"].decode("utf-8"))
    return str(manifest["package_key"]), files


def _apply_mutations(files: dict[str, bytes], mutations: list[dict[str, Any]]) -> dict[str, bytes]:
    mutated = dict(files)
    for m in mutations:
        op = m["op"]
        target = m["file"]
        if op == "write_text":
            mutated[target] = str(m["text"]).encode("utf-8")
        elif op == "delete_file":
            mutated.pop(target, None)
        elif op in ("set_json", "delete_json"):
            doc = json.loads(mutated[target].decode("utf-8"))
            cursor: Any = doc
            path = m["path"]
            for seg in path[:-1]:
                cursor = cursor[seg]
            if op == "set_json":
                cursor[path[-1]] = m["value"]
            else:
                if isinstance(cursor, dict):
                    cursor.pop(path[-1], None)
                else:
                    del cursor[path[-1]]
            mutated[target] = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return mutated


def _sample_general_body(package_key: str = "team-notes-helper") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "package_key": package_key,
        "name": {"zh": "团队记事助理", "en": "Team Notes Helper"},
        "description": {"zh": "在任意页面整理和润色办理备注，不修改业务系统。"},
        "scope": "general",
        "expert": {
            "kind": "builtin",
            "expert_id": "builtin-local-general",
            "revision_digest": "a" * 64,
            "model_policy": {"max_egress_zone": "intranet"},
        },
        "capabilities": [
            {"key": "page-read", "kind": "builtin_tool", "id": "inspect_page"},
            {
                "key": "tidy-notes",
                "kind": "embedded_skill",
                "skill_id": "tidy-notes",
                "revision_digest": "b" * 64,
            },
        ],
        "tasks": [
            {
                "task_key": "polish-notes",
                "title": {"zh": "润色备注"},
                "entry": {"skill": "tidy-notes"},
                "confirm": "none",
            },
        ],
        "slots": [],
        "hosts": ["workpal_local"],
    }


class _FakeAuthService:
    """Controllable OIDC auth service stub for deterministic C1-C7 tests."""

    def __init__(
        self,
        *,
        authenticated: bool = True,
        access_token: str = "tok-initial",
        refreshed_token: str = "tok-refreshed",
        scope: str = DEFAULT_SCOPES,
        identity: tuple[str, str, str] = ("https://auth.example", "user-1", "tenant-1"),
    ) -> None:
        self.authenticated = authenticated
        self.access_token = access_token
        self.refreshed_token = refreshed_token
        self.scope = scope
        self.identity = identity
        self.refresh_calls = 0
        self.reported_issues: list[tuple[Any, str, str]] = []
        self.cleared_issues: list[tuple[Any, str | None]] = []

    def get_valid_session(self) -> Any:
        if not self.authenticated:
            raise GenesisAuthError(code="NOT_AUTHENTICATED", message="未登录", http_status=401)
        return SimpleNamespace(
            access_token=self.access_token,
            scope=self.scope,
            issuer=self.identity[0],
            subject=self.identity[1],
            tenant_id=self.identity[2],
            auth_identity=self.identity,
        )

    def refresh_session(self, **_kwargs: Any) -> Any:
        self.refresh_calls += 1
        self.access_token = self.refreshed_token
        return self.get_valid_session()

    def report_platform_auth_issue(self, *, expected_identity: Any, message: str, source: str = "default") -> None:
        self.reported_issues.append((expected_identity, message, source))

    def clear_platform_auth_issue(
        self,
        *,
        expected_identity: Any = None,
        source: str | None = None,
    ) -> None:
        self.cleared_issues.append((expected_identity, source))


def _make_mock_client(
    handler: Any,
    *,
    auth: _FakeAuthService | None = None,
    platform_base_url: str = "http://127.0.0.1:8200",
) -> WorkerAssistPlatformClient:
    transport = httpx.MockTransport(handler)

    def factory(timeout: float) -> httpx.Client:
        return httpx.Client(transport=transport, timeout=timeout)

    cfg = GenesisAuthConfig(platform_base_url=platform_base_url)
    return WorkerAssistPlatformClient(
        auth_service=auth or _FakeAuthService(),  # type: ignore[arg-type]
        config_loader=lambda: cfg,
        http_client_factory=factory,
    )


# ── P7.0 Cross-Repo Conformance & Codec Tests ────────────────────────────────


@pytest.mark.skipif(not PLATFORM_FIXTURES_DIR.is_dir(), reason="Sibling genesis-ai Platform fixtures not present")
@pytest.mark.parametrize(
    "fixture_name",
    ["valid-general", "valid-readonly-page-bound", "valid-write-flow-connector"],
)
def test_p7_00_platform_valid_fixtures_exact_digest_and_risk_match(fixture_name: str) -> None:
    fixture_dir = PLATFORM_FIXTURES_DIR / fixture_name
    expected = json.loads((fixture_dir / "expected.json").read_text(encoding="utf-8"))
    root, files = _load_fixture_files(fixture_dir)
    zip_bytes = build_package_zip(root, files)

    inspected = inspect_package_zip(
        zip_bytes,
        declared_bundle_sha256=compute_bundle_sha256(zip_bytes),
        declared_content_digest=expected["content_digest"],
    )
    assert inspected.content_digest == expected["content_digest"]
    assert inspected.manifest["package_key"] == expected["package_key"]
    assert inspected.risk.ceiling == expected["ceiling"]
    assert list(inspected.risk.egress) == expected["egress"]
    assert list(inspected.risk.needs) == expected["needs"]
    assert inspected.scan.pii_found is expected["pii_found"]


@pytest.mark.skipif(not PLATFORM_FIXTURES_DIR.is_dir(), reason="Sibling genesis-ai Platform fixtures not present")
def test_p7_00_platform_mutation_cases_full_matrix() -> None:
    cases_doc = json.loads((PLATFORM_FIXTURES_DIR / "mutation-cases.json").read_text(encoding="utf-8"))
    for case in cases_doc["cases"]:
        root, base_files = _load_fixture_files(PLATFORM_FIXTURES_DIR / case["base"])
        mutated = _apply_mutations(base_files, case["mutations"])
        zip_bytes = build_package_zip(root, mutated)
        expect = case["expect"]
        if expect["outcome"] == "accept":
            inspected = inspect_package_zip(zip_bytes)
            if "pii_found" in expect:
                assert inspected.scan.pii_found is expect["pii_found"], case["name"]
        else:
            with pytest.raises(PackageContractError) as exc_info:
                inspect_package_zip(zip_bytes)
            assert exc_info.value.code == expect["code"], (
                f"case={case['name']} expected {expect['code']} got {exc_info.value.code}: {exc_info.value.message}"
            )


@pytest.mark.skipif(not PLATFORM_FIXTURES_DIR.is_dir(), reason="Sibling genesis-ai Platform fixtures not present")
def test_p7_00_governance_reverse_test_readonly_page_bound_flags_unbound_flow_task() -> None:
    """Governance §7.1: monthly-stat declares inputs/outputs not bound in raw legacy steps.json."""
    root, files = _load_fixture_files(PLATFORM_FIXTURES_DIR / "valid-readonly-page-bound")
    inspected = inspect_package_zip(build_package_zip(root, files))
    report = evaluate_install_report(
        inspected,
        available_app_keys={"gov-affairs"},
        mapped_slots={"proof-handbook"},
        granted_org_skills={"org/gov-proof-rules"},
    )
    assert report["status"] == "installable_with_warnings"
    monthly = next(t for t in report["tasks"] if t["task_key"] == "monthly-stat")
    assert monthly["status"] == "needs_setup"
    reason_codes = {r["code"] for r in monthly["reasons"]}
    assert "TASK_PARAM_MAPPING_INCOMPLETE" in reason_codes
    assert "TASK_DELIVERY_CHECK_MISSING" in reason_codes


def test_p7_00_archive_security_defenses_zipslip_symlink_duplicates_and_limits() -> None:
    # 1. Path traversal
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("my-pkg/../escape.txt", b"boom")
    with pytest.raises(PackageContractError) as exc:
        read_package_zip(buf.getvalue())
    assert exc.value.code == "PACKAGE_INVALID"

    # 2. Symlink entry
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as zf:
        info = zipfile.ZipInfo("my-pkg/manifest.json")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, b"/etc/passwd")
    with pytest.raises(PackageContractError) as exc2:
        read_package_zip(buf2.getvalue())
    assert exc2.value.code == "PACKAGE_INVALID"

    # 3. Size limit enforcement
    small_zip = build_package_zip("my-pkg", {"manifest.json": b"{}" * 200})
    with pytest.raises(PackageContractError) as exc3:
        read_package_zip(small_zip, ArchiveLimits(total_bytes=64))
    assert exc3.value.code == "PAYLOAD_TOO_LARGE"

    # 4. Digest mismatch enforcement
    valid_files = {
        "manifest.json": json.dumps(
            {
                "package_type": "app_assistant",
                "schema_version": "1.0",
                "package_key": "mini-helper",
                "name": {"zh": "迷你助手"},
                "description": {"zh": "一个用于测试摘要校验的最小通用助手。"},
                "scope": "general",
                "targets": [],
                "expert": {"path": "expert/"},
                "capabilities": [],
                "tasks": [
                    {
                        "task_key": "ask",
                        "title": {"zh": "问答"},
                        "entry": {"prompt": "回答问题"},
                        "confirm": "none",
                    },
                ],
                "requires": {"client": {"min_version": "0.9.0"}, "capabilities": [], "hosts": ["workpal_local"]},
                "derived": {"ceiling": 0, "egress": []},
            },
            ensure_ascii=False,
        ).encode("utf-8"),
        "expert/manifest.json": json.dumps(
            {"package_type": "agent_template", "name": "mini", "skills": [], "tool_allowlist": []},
        ).encode("utf-8"),
    }
    zbytes = build_package_zip("mini-helper", valid_files)
    with pytest.raises(PackageContractError) as exc4:
        inspect_package_zip(zbytes, declared_content_digest="0" * 64)
    assert exc4.value.code == "PACKAGE_DIGEST_MISMATCH"


def test_p7_00_export_roundtrip_install_collision_and_refcounted_gc(tmp_path: Path) -> None:
    store = AssistantWorkbenchStore(base_dir=tmp_path)
    owner = "owner-p7"
    created = store.create_assistant(
        owner,
        origin="mine",
        draft_body=_sample_general_body("team-notes-helper"),
        initial_freeze_note="v1",
    )
    rev = store.get_revision(owner, "team-notes-helper", 1)

    exported = export_frozen_revision_to_zip(created, rev)
    assert exported.roundtrip_verified is True
    assert exported.inspected.risk.ceiling == 0
    assert exported.inspected.risk.egress == ()

    installer = ManagedPackageInstaller(install_root=tmp_path / "pkg_store")
    installed = installer.install_zip(
        exported.zip_bytes,
        source="local_import",
        source_ref="import-1",
    )
    assert installed["status"] == "active"
    assert installed["install_report"]["status"] == "installable"

    # A DIFFERENT package_key trying to claim the same embedded skill key 'tidy-notes' MUST be blocked!
    created2 = store.create_assistant(
        owner,
        origin="mine",
        draft_body=_sample_general_body("rival-notes-helper"),
        initial_freeze_note="v1",
    )
    rev2 = store.get_revision(owner, "rival-notes-helper", 1)
    exported2 = export_frozen_revision_to_zip(created2, rev2)
    with pytest.raises(WorkbenchError) as conflict_exc:
        installer.install_zip(exported2.zip_bytes, source="local_import", source_ref="import-2")
    assert conflict_exc.value.code == "SKILL_NAME_CONFLICT"

    # GC preserves active digest, then reclaims after uninstall reference
    assert installer.gc_unreferenced() == []
    assert installer.uninstall_reference(installed["install_id"], owner_key="local") is True
    reclaimed = installer.gc_unreferenced()
    assert installed["content_digest"] in reclaimed


def test_p7_02_installer_strict_owner_isolation_across_accounts(tmp_path: Path) -> None:
    """Round 1 regression: switching accounts on same machine must isolate installed packages & skill checks."""
    store = AssistantWorkbenchStore(base_dir=tmp_path)
    created = store.create_assistant(
        "user-a",
        origin="mine",
        draft_body=_sample_general_body("shared-notes-helper"),
        initial_freeze_note="v1",
    )
    rev = store.get_revision("user-a", "shared-notes-helper", 1)
    exported = export_frozen_revision_to_zip(created, rev)

    installer = ManagedPackageInstaller(install_root=tmp_path / "pkg_store")
    rec_a = installer.install_zip(
        exported.zip_bytes,
        source="peer_share",
        source_ref="share-a",
        owner_key="user-a",
        remote_package_id="11111111-1111-1111-1111-111111111111",
        remote_revision_no=1,
    )
    assert len(installer.list_installed(owner_key="user-a")) == 1
    assert installer.list_installed(owner_key="user-b") == []
    # User B cannot uninstall User A's reference
    assert installer.uninstall_reference(rec_a["install_id"], owner_key="user-b") is False
    # User B installing a different package using the same skill key must NOT collide with User A
    created_b = store.create_assistant(
        "user-b",
        origin="mine",
        draft_body=_sample_general_body("user-b-notes-helper"),
        initial_freeze_note="v1",
    )
    rev_b = store.get_revision("user-b", "user-b-notes-helper", 1)
    exported_b = export_frozen_revision_to_zip(created_b, rev_b)
    rec_b = installer.install_zip(
        exported_b.zip_bytes,
        source="local_import",
        source_ref="import-b",
        owner_key="user-b",
    )
    assert rec_b["owner_key"] == "user-b"
    assert len(installer.list_installed(owner_key="user-b")) == 1


def test_p7_03_share_preflight_blocks_pii_and_nonzero_ceiling_locally(tmp_path: Path) -> None:
    """Round 1 regression: POST /distribution/shares blocks PII/non-readonly before hitting Platform."""
    now = datetime.now(timezone.utc)
    remote_calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        remote_calls.append(f"{req.method} {req.url.path}")
        if req.url.path.endswith("/me/capabilities"):
            return httpx.Response(
                200,
                json={
                    "schema_version": "1.0",
                    "issued_at": now.isoformat(),
                    "expires_at": (now + timedelta(hours=12)).isoformat(),
                    "capabilities": {
                        "personal": {"allowed": True, "reason_code": None},
                        "local_app": {"allowed": True, "reason_code": None},
                        "flow": {"allowed": True, "reason_code": None},
                        "share": {"allowed": True, "reason_code": None},
                        "submit_review": {"allowed": True, "reason_code": None},
                        "enterprise_dev": {"allowed": False, "reason_code": "PERMISSION_DENIED"},
                    },
                    "limits": {
                        "share_max_term_days": 30,
                        "share_max_recipients": 10,
                        "package_max_bytes": 10 * 1024 * 1024,
                        "storage_bytes_per_user": 100 * 1024 * 1024,
                        "storage_used_bytes": 0,
                        "local_app_host_allowlist": [],
                        "local_app_host_denylist": [],
                        "allow_personal_models": True,
                    },
                },
            )
        raise AssertionError(f"Should not hit Platform /shares on local preflight block: {req.url.path}")

    client = _make_mock_client(handler)
    policy_provider = PlatformCapabilityPolicy(client=client, cache_root=tmp_path / "c7")
    a_store = AssistantWorkbenchStore(base_dir=tmp_path, policy_provider=policy_provider)
    installer = ManagedPackageInstaller(install_root=tmp_path / "inst")
    dist_store = ManagedDistributionStore(client=client, installer=installer, workspace_root=tmp_path)

    pkg_pii = "55555555-5555-5555-5555-555555555555"
    dist_store.record_synced_revision(
        owner_key="owner-sec",
        package_key="pii-pkg",
        local_revision_no=1,
        remote_summary={
            "package_id": pkg_pii,
            "revision_no": 1,
            "bundle_sha256": "a" * 64,
            "content_digest": "b" * 64,
            "size_bytes": 100,
            "ceiling": 0,
            "egress": [],
            "requires": [],
            "scan_status": "warnings",
        },
    )

    with pytest.raises(WorkbenchError) as exc:
        dispatch_assistant_workbench_request(
            method="POST",
            subpath="/assistants/distribution/shares",
            parsed=urlparse("http://127.0.0.1/api/genesis/workbench/assistants/distribution/shares"),
            read_json_body=lambda: {
                "package_id": pkg_pii,
                "revision_no": 1,
                "recipient_user_ids": ["66666666-6666-6666-6666-666666666666"],
            },
            write_json=lambda _s, _p: None,
            wb_store=SimpleNamespace(),  # type: ignore[arg-type]
            wb_platform=SimpleNamespace(),  # type: ignore[arg-type]
            assistant_store=a_store,
            owner_key_override="owner-sec",
            worker_assist_client_override=client,
            package_installer_override=installer,
            distribution_store_override=dist_store,
        )
    assert exc.value.code == "SHARE_PII_FOUND"
    assert not any("/shares" in c for c in remote_calls)


def test_p7_00_export_blocks_local_own_app_and_unsynced_v2_vocab(tmp_path: Path) -> None:
    store = AssistantWorkbenchStore(base_dir=tmp_path)
    owner = "owner-local"
    body = _sample_general_body("own-app-assistant")
    body["scope"] = "page_bound"
    body["targets"] = [{"app_key": "my-crm", "scene_keys": ["list"]}]
    created = store.create_assistant(
        owner,
        origin="mine",
        draft_body=body,
        local_target_bindings=[
            {"app_key": "my-crm", "app_instance_id": "local:crm-1", "app_origin": "local_own"},
        ],
        initial_freeze_note="v1",
    )
    rev = store.get_revision(owner, "own-app-assistant", 1)
    with pytest.raises(PackageContractError) as exc:
        export_frozen_revision_to_zip(created, rev)
    assert exc.value.code == "PACKAGE_EXPORT_BLOCKED"


# ── P7.1 - P7.3 Auth Scope, Client, C7 Cache, C4 Chunked Verify & HTTP ───────


def test_p7_01_oidc_default_scopes_and_missing_scope_detection() -> None:
    assert ASSIST_SCOPE == "platform.assist.use"
    assert has_assist_scope(DEFAULT_SCOPES) is True
    assert has_assist_scope("openid profile") is False

    no_scope_auth = _FakeAuthService(scope="openid profile platform.models.invoke")
    client = _make_mock_client(lambda req: httpx.Response(200, json={}), auth=no_scope_auth)
    readiness = client.get_auth_readiness()
    assert readiness["authenticated"] is True
    assert readiness["has_assist_scope"] is False
    assert readiness["reason_code"] == "ASSIST_SCOPE_MISSING"

    with pytest.raises(WorkerAssistApiError) as exc:
        client.get_capabilities()
    assert exc.value.code == "ASSIST_SCOPE_MISSING"
    assert exc.value.status == 403


def test_p7_01_401_single_refresh_retry_and_issue_reporting() -> None:
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        auth_header = req.headers.get("Authorization", "")
        calls.append(auth_header)
        if auth_header == "Bearer tok-initial":
            return httpx.Response(401, json={"reason_code": "UNAUTHORIZED", "detail": "expired"})
        return httpx.Response(200, json={"data": [], "total": 0})

    auth = _FakeAuthService()
    client = _make_mock_client(handler, auth=auth)
    res = client.list_packages()
    assert res["total"] == 0
    assert auth.refresh_calls == 1
    assert calls == ["Bearer tok-initial", "Bearer tok-refreshed"]
    assert len(auth.cleared_issues) == 1

    # Persistent 401 records domain-scoped auth issue
    auth2 = _FakeAuthService()
    client2 = _make_mock_client(
        lambda _req: httpx.Response(401, json={"reason_code": "UNAUTHORIZED", "detail": "revoked"}),
        auth=auth2,
    )
    with pytest.raises(WorkerAssistApiError) as exc:
        client2.list_packages()
    assert exc.value.status == 401
    assert len(auth2.reported_issues) == 1
    assert auth2.reported_issues[0][2] == "worker_assist"


def test_p7_01_platform_capability_policy_etag_304_and_offline_expiry(tmp_path: Path) -> None:
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    clock = [now]
    server_online = [True]
    seen_etags: list[str | None] = []

    c7_payload = {
        "schema_version": "1.0",
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(hours=2)).isoformat(),
        "capabilities": {
            "personal": {"allowed": True, "reason_code": None},
            "local_app": {"allowed": True, "reason_code": None},
            "flow": {"allowed": True, "reason_code": None},
            "share": {"allowed": True, "reason_code": None},
            "submit_review": {"allowed": True, "reason_code": None},
            "enterprise_dev": {"allowed": False, "reason_code": "PERMISSION_DENIED"},
        },
        "limits": {
            "share_max_term_days": 30,
            "share_max_recipients": 10,
            "package_max_bytes": 10 * 1024 * 1024,
            "storage_bytes_per_user": 100 * 1024 * 1024,
            "storage_used_bytes": 1024,
            "local_app_host_allowlist": [],
            "local_app_host_denylist": [],
            "allow_personal_models": True,
        },
    }

    def handler(req: httpx.Request) -> httpx.Response:
        seen_etags.append(req.headers.get("If-None-Match"))
        if not server_online[0]:
            raise httpx.ConnectError("offline")
        if req.headers.get("If-None-Match") == '"etag-c7-v1"':
            return httpx.Response(304, headers={"ETag": '"etag-c7-v1"'})
        return httpx.Response(200, json=c7_payload, headers={"ETag": '"etag-c7-v1"'})

    client = _make_mock_client(handler)
    policy_provider = PlatformCapabilityPolicy(
        client=client,
        cache_root=tmp_path / "cache",
        now_fn=lambda: clock[0],
    )

    p1 = policy_provider.get_effective_policy("u1")
    assert p1.source == "platform_c7"
    assert p1.allows("share") is True
    assert p1.limits.storage_used_bytes == 1024
    assert p1.etag == '"etag-c7-v1"'

    # Force refresh sends If-None-Match and handles 304 seamlessly
    p2 = policy_provider.get_effective_policy("u1", force_refresh=True)
    assert seen_etags[-1] == '"etag-c7-v1"'
    assert p2.allows("share") is True

    # Offline after expires_at degrades cleanly to read-only (offline_expired=True)
    server_online[0] = False
    clock[0] = now + timedelta(hours=3)
    p3 = policy_provider.get_effective_policy("u1")
    assert p3.offline_expired is True
    assert p3.allows("share") is False
    assert p3.allows("personal") is False
    assert p3.denial_reason("share") == "OFFLINE_CACHE_EXPIRED"


def test_p7_02_c4_batch_verify_chunks_over_100_matches_by_id_and_disables_revoked(tmp_path: Path) -> None:
    chunk_sizes: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        items = body["items"]
        chunk_sizes.append(len(items))
        # Intentionally reverse order AND omit the last item to verify object-ID matching & missing fail-closed
        out = []
        for idx, item in enumerate(reversed(items)):
            if idx == 0 and len(items) == 5:
                continue  # omit one item in chunk 2
            out.append({
                "type": item["type"],
                "id": item["id"],
                "revision_no": item.get("revision_no"),
                "release_no": item.get("release_no"),
                "result": "revoked" if item["id"].endswith("0001") else "allowed",
                "reason_code": "SENDER_UNAVAILABLE" if item["id"].endswith("0001") else None,
            })
        return httpx.Response(200, json={"data": out})

    client = _make_mock_client(handler)
    items = [
        {"type": "package_revision", "id": f"00000000-0000-0000-0000-{i:012d}", "revision_no": 1}
        for i in range(1, 106)
    ]
    results = client.verify_batch(items)
    assert chunk_sizes == [100, 5]
    assert len(results) == 105
    assert results[("package_revision", "00000000-0000-0000-0000-000000000001", 1)]["result"] == "revoked"
    assert results[("package_revision", "00000000-0000-0000-0000-000000000002", 1)]["result"] == "allowed"
    # The omitted 105th item (first in reversed chunk 2) MUST be unavailable, never allowed!
    assert results[("package_revision", "00000000-0000-0000-0000-000000000105", 1)]["result"] == "unavailable"
    assert results[("package_revision", "00000000-0000-0000-0000-000000000105", 1)]["reason_code"] == "VERIFY_ITEM_MISSING"


def test_p7_03_end_to_end_http_export_sync_share_accept_install_submit_and_revoke(tmp_path: Path) -> None:
    """Full WorkPal HTTP router round-trip covering P7.0 + C5 + C6 + C4 with mock Platform."""
    now = datetime.now(timezone.utc)
    remote_pkg_id = "11111111-1111-1111-1111-111111111111"
    share_id = "22222222-2222-2222-2222-222222222222"
    submission_id = "33333333-3333-3333-3333-333333333333"
    colleague_id = "44444444-4444-4444-4444-444444444444"

    state: dict[str, Any] = {
        "uploaded_zip": b"",
        "bundle_sha256": "",
        "content_digest": "",
        "share_accepted": False,
        "share_revoked": False,
        "submission_status": "pending_review",
    }

    def platform_handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/me/capabilities"):
            return httpx.Response(
                200,
                headers={"ETag": '"c7-1"'},
                json={
                    "schema_version": "1.0",
                    "issued_at": now.isoformat(),
                    "expires_at": (now + timedelta(hours=24)).isoformat(),
                    "capabilities": {
                        "personal": {"allowed": True, "reason_code": None},
                        "local_app": {"allowed": True, "reason_code": None},
                        "flow": {"allowed": True, "reason_code": None},
                        "share": {"allowed": True, "reason_code": None},
                        "submit_review": {"allowed": True, "reason_code": None},
                        "enterprise_dev": {"allowed": False, "reason_code": "PERMISSION_DENIED"},
                    },
                    "limits": {
                        "share_max_term_days": 90,
                        "share_max_recipients": 20,
                        "package_max_bytes": 20 * 1024 * 1024,
                        "storage_bytes_per_user": 200 * 1024 * 1024,
                        "storage_used_bytes": 0,
                        "local_app_host_allowlist": [],
                        "local_app_host_denylist": [],
                        "allow_personal_models": True,
                    },
                },
            )
        if req.method == "POST" and "/packages/" in path and path.endswith("/revisions"):
            state["uploaded_zip"] = req.content
            state["bundle_sha256"] = req.headers["X-Content-SHA256"]
            state["content_digest"] = req.headers["X-Genesis-Content-Digest"]
            return httpx.Response(
                201,
                json={
                    "package_id": remote_pkg_id,
                    "package_key": "team-notes-helper",
                    "revision_no": 1,
                    "scope": "general",
                    "name": "团队记事助理",
                    "bundle_sha256": state["bundle_sha256"],
                    "content_digest": state["content_digest"],
                    "size_bytes": len(req.content),
                    "ceiling": 0,
                    "egress": [],
                    "requires": [],
                    "scan_status": "passed",
                    "created_at": now.isoformat(),
                },
            )
        if req.method == "GET" and path.endswith("/packages"):
            return httpx.Response(200, json={"data": [], "total": 0})
        if req.method == "GET" and path.endswith("/shares/recipient-candidates"):
            return httpx.Response(
                200,
                json={"data": [{"user_id": colleague_id, "display_name": "张三", "username": "zhangsan"}]},
            )
        if req.method == "POST" and path.endswith("/shares"):
            return httpx.Response(
                201,
                json={
                    "share_id": share_id,
                    "package_id": remote_pkg_id,
                    "package_key": "team-notes-helper",
                    "name": "团队记事助理",
                    "scope": "general",
                    "revision_no": 1,
                    "ceiling": 0,
                    "note": "试用",
                    "state": "active",
                    "starts_at": now.isoformat(),
                    "expires_at": (now + timedelta(days=30)).isoformat(),
                    "created_at": now.isoformat(),
                    "revoked_at": None,
                    "recipients": [
                        {"user_id": colleague_id, "display_name": "张三", "status": "pending", "decided_at": None},
                    ],
                },
            )
        if req.method == "GET" and path.endswith("/shares/sent"):
            return httpx.Response(200, json={"data": [], "total": 0})
        if req.method == "GET" and path.endswith("/shares/received"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "share_id": share_id,
                            "sender_id": colleague_id,
                            "sender_name": "张三",
                            "package_id": remote_pkg_id,
                            "package_key": "team-notes-helper",
                            "name": "团队记事助理",
                            "scope": "general",
                            "revision_no": 1,
                            "content_digest": state["content_digest"],
                            "bundle_sha256": state["bundle_sha256"],
                            "size_bytes": len(state["uploaded_zip"]),
                            "ceiling": 0,
                            "egress": [],
                            "requires": [],
                            "note": "试用",
                            "state": "revoked" if state["share_revoked"] else "active",
                            "my_status": "accepted" if state["share_accepted"] else "pending",
                            "downloadable": bool(state["share_accepted"] and not state["share_revoked"]),
                            "shared_at": now.isoformat(),
                            "expires_at": (now + timedelta(days=30)).isoformat(),
                            "decided_at": now.isoformat() if state["share_accepted"] else None,
                        },
                    ],
                    "total": 1,
                },
            )
        if req.method == "POST" and path.endswith(f"/shares/{share_id}/accept"):
            state["share_accepted"] = True
            return httpx.Response(200, json={"share_id": share_id, "my_status": "accepted", "downloadable": True})
        if req.method == "GET" and path.endswith(f"/packages/{remote_pkg_id}/revisions/1/bundle"):
            return httpx.Response(
                200,
                content=state["uploaded_zip"],
                headers={
                    "Content-Type": "application/zip",
                    "X-Content-SHA256": state["bundle_sha256"],
                    "X-Genesis-Content-Digest": state["content_digest"],
                },
            )
        if req.method == "POST" and path.endswith("/submissions"):
            payload = json.loads(req.content.decode("utf-8"))
            assert payload["test_evidence"]["total"] >= 1
            return httpx.Response(
                201,
                json={
                    "submission_id": submission_id,
                    "package_id": remote_pkg_id,
                    "package_key": "team-notes-helper",
                    "title": "团队记事助理",
                    "summary": payload["summary"],
                    "scope": "general",
                    "revision_no": 1,
                    "content_digest": state["content_digest"],
                    "risk_tier": "A",
                    "ceiling": 0,
                    "egress": [],
                    "requires": [],
                    "scan_status": "passed",
                    "status": "pending_review",
                    "submit_reason": payload.get("submit_reason", ""),
                    "suggested_audience_note": payload.get("suggested_audience_note", ""),
                    "evidence": {**payload["test_evidence"], "revision_no": 1, "self_reported": True},
                    "previous_submission_id": None,
                    "version": 1,
                    "created_at": now.isoformat(),
                    "closed_at": None,
                    "decision": None,
                },
            )
        if req.method == "GET" and path.endswith("/submissions"):
            return httpx.Response(200, json={"data": [], "total": 0})
        if req.method == "DELETE" and path.endswith(f"/submissions/{submission_id}"):
            state["submission_status"] = "withdrawn"
            return httpx.Response(200, json={"submission_id": submission_id, "status": "withdrawn"})
        if req.method == "POST" and path.endswith("/verify"):
            body = json.loads(req.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "type": item["type"],
                            "id": item["id"],
                            "revision_no": item.get("revision_no"),
                            "release_no": item.get("release_no"),
                            "result": "revoked" if state["share_revoked"] else "allowed",
                            "reason_code": "SHARE_REVOKED" if state["share_revoked"] else None,
                        }
                        for item in body["items"]
                    ],
                },
            )
        raise AssertionError(f"Unexpected request: {req.method} {path}")

    wa_client = _make_mock_client(platform_handler)
    policy_provider = PlatformCapabilityPolicy(client=wa_client, cache_root=tmp_path / "c7_cache")
    a_store = AssistantWorkbenchStore(base_dir=tmp_path, policy_provider=policy_provider)
    installer = ManagedPackageInstaller(install_root=tmp_path / "pkg_install")
    dist_store = ManagedDistributionStore(
        client=wa_client,
        installer=installer,
        workspace_root=tmp_path,
        cache_root=tmp_path / "c7_cache",
    )

    def call_http(method: str, subpath: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        captured: list[tuple[int, dict[str, Any]]] = []
        handled = dispatch_assistant_workbench_request(
            method=method,
            subpath=subpath.split("?")[0],
            parsed=urlparse(f"http://127.0.0.1/api/genesis/workbench{subpath}"),
            read_json_body=lambda: body or {},
            write_json=lambda status, payload: captured.append((status, payload)),
            wb_store=SimpleNamespace(),  # type: ignore[arg-type]
            wb_platform=SimpleNamespace(),  # type: ignore[arg-type]
            assistant_store=a_store,
            owner_key_override="owner-e2e",
            worker_assist_client_override=wa_client,
            package_installer_override=installer,
            distribution_store_override=dist_store,
        )
        assert handled is True
        return captured[0]

    # 1. Create frozen assistant + run fresh passing tests
    a_store.create_assistant(
        "owner-e2e",
        origin="mine",
        draft_body=_sample_general_body("team-notes-helper"),
        initial_freeze_note="v1",
    )
    run_regression_suite(a_store, "owner-e2e", "team-notes-helper", revision_no=1, test_target="local_fixture")

    # 2. Export preview + bundle download
    st_prev, prev = call_http("POST", "/assistants/team-notes-helper/export-preview", {"revision_no": 1})
    assert st_prev == 200
    assert prev["roundtrip_verified"] is True

    st_dl, dl = call_http("GET", "/assistants/team-notes-helper/export-bundle?revision_no=1")
    assert st_dl == 200
    assert compute_bundle_sha256(base64.b64decode(dl["zip_base64"])) == dl["bundle_sha256"]

    # 3. Sync to Platform C5
    st_sync, sync_res = call_http("POST", "/assistants/team-notes-helper/sync", {"revision_no": 1})
    assert st_sync == 201
    assert sync_res["synced_revision"]["remote_package_id"] == remote_pkg_id

    # 4. Create peer share (C6)
    st_share, share_res = call_http(
        "POST",
        "/assistants/distribution/shares",
        {
            "package_id": remote_pkg_id,
            "revision_no": 1,
            "recipient_user_ids": [colleague_id],
            "term_days": 30,
            "note": "试用",
            "idempotency_key": "share-idem-1",
        },
    )
    assert st_share == 201
    assert share_res["share"]["share_id"] == share_id

    # 5. Installing share BEFORE accepting MUST fail with 403 SHARE_NOT_DOWNLOADABLE
    with pytest.raises(WorkbenchError) as pre_accept_exc:
        call_http("POST", f"/assistants/distribution/shares/{share_id}/install", {})
    assert pre_accept_exc.value.code == "SHARE_NOT_DOWNLOADABLE"

    # 6. Accept share, then download-verify-install succeeds
    st_acc, _ = call_http("POST", f"/assistants/distribution/shares/{share_id}/accept", {})
    assert st_acc == 200
    st_inst, inst_res = call_http("POST", f"/assistants/distribution/shares/{share_id}/install", {})
    assert st_inst == 201
    assert inst_res["install_report"]["status"] == "installable"

    # 7. Submit for review (auto-attaches fresh self-reported test evidence) and withdraw
    st_sub, sub_res = call_http(
        "POST",
        "/assistants/distribution/submissions",
        {
            "package_id": remote_pkg_id,
            "revision_no": 1,
            "package_key": "team-notes-helper",
            "local_revision_no": 1,
            "summary": "用于团队统一整理页面备注",
            "idempotency_key": "sub-idem-1",
        },
    )
    assert st_sub == 201
    assert sub_res["submission"]["evidence"]["self_reported"] is True

    st_wd, wd_res = call_http("DELETE", f"/assistants/distribution/submissions/{submission_id}")
    assert st_wd == 200
    assert wd_res["submission"]["status"] == "withdrawn"

    # 8. Revoke share on Platform -> C4 batch verify immediately disables installed share, local draft untouched!
    state["share_revoked"] = True
    st_ver, ver_res = call_http("POST", "/assistants/distribution/verify", {})
    assert st_ver == 200
    assert ver_res["disabled_count"] == 1
    installed_list = installer.list_installed()
    assert installed_list[0]["status"] == "disabled_revoked"
    # Local author workspace remains intact
    assert a_store.get_workspace_record("owner-e2e", "team-notes-helper")["package_key"] == "team-notes-helper"


def test_p7_04_managed_cache_releases_file_locks_during_platform_network_io(tmp_path: Path) -> None:
    import threading
    import portalocker
    from jiuwenswarm.genesis_workbench.assistants.managed_cache import _owner_hash

    owner = "owner-lock-check"
    owner_dir = tmp_path / "c7_cache" / _owner_hash(owner)
    locks_dir = owner_dir / ".locks"

    in_network = threading.Event()
    release_network = threading.Event()

    def slow_platform_handler(req: httpx.Request) -> httpx.Response:
        in_network.set()
        assert release_network.wait(timeout=5.0), "Test did not release slow platform call"
        if req.url.path.endswith("/me/capabilities"):
            return httpx.Response(
                200,
                headers={"ETag": '"c7-v1"'},
                json={
                    "schema_version": "1.0",
                    "issued_at": "2026-12-23T00:00:00Z",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "capabilities": {
                        "personal": {"allowed": True},
                        "local_app": {"allowed": True},
                        "flow": {"allowed": True},
                        "share": {"allowed": True},
                        "submit_review": {"allowed": True},
                        "enterprise_dev": {"allowed": False},
                    },
                },
            )
        if req.url.path.endswith("/catalog"):
            return httpx.Response(200, headers={"ETag": '"cat-v1"'}, json={"data": []})
        if "/resolution" in req.url.path:
            return httpx.Response(
                200,
                headers={"ETag": '"res-v1"'},
                json={"meta": {"release_no": 1}},
            )
        raise AssertionError(f"Unexpected path {req.url.path}")

    wa_client = _make_mock_client(slow_platform_handler)
    policy_provider = PlatformCapabilityPolicy(client=wa_client, cache_root=tmp_path / "c7_cache")
    installer = ManagedPackageInstaller(install_root=tmp_path / "pkg_install")
    dist_store = ManagedDistributionStore(
        client=wa_client,
        installer=installer,
        workspace_root=tmp_path,
        cache_root=tmp_path / "c7_cache",
    )

    cases = [
        ("c7", lambda: policy_provider.get_effective_policy(owner)),
        ("catalog", lambda: dist_store.refresh_catalog(owner)),
        ("resolution", lambda: dist_store.refresh_app_resolution(owner, "app-inst-1")),
    ]
    for lock_name, action in cases:
        in_network.clear()
        release_network.clear()
        errors: list[BaseException] = []

        def _worker(fn=action) -> None:
            try:
                fn()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        assert in_network.wait(timeout=3.0), f"{lock_name} did not reach network call"
        try:
            # Must acquire lock immediately without blocking while network I/O is in flight.
            lock_file = locks_dir / f"{lock_name}.lock"
            assert lock_file.exists()
            with portalocker.Lock(str(lock_file), mode="a+", timeout=0, fail_when_locked=True):
                pass
        finally:
            release_network.set()
            t.join(timeout=5.0)
        assert not errors, f"Worker failed for {lock_name}: {errors}"


def test_p7_04_platform_clients_use_bounded_connect_timeout() -> None:
    from jiuwenswarm.genesis_workbench import platform_client
    from jiuwenswarm.genesis_workbench.assistants import worker_assist_client

    with worker_assist_client._default_http_client(worker_assist_client.DEFAULT_ASSIST_TIMEOUT_SECONDS) as wa_http:
        assert wa_http.timeout.connect == 3.0
        assert wa_http.timeout.read == worker_assist_client.DEFAULT_ASSIST_TIMEOUT_SECONDS
    with platform_client._default_http_client(platform_client._REQUEST_TIMEOUT_SECONDS) as wb_http:
        assert wb_http.timeout.connect == 3.0
        assert wb_http.timeout.read == platform_client._REQUEST_TIMEOUT_SECONDS
