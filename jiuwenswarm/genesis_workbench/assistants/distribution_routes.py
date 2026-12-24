"""P7 HTTP sub-router for /api/genesis/workbench/assistants/* distribution, package codec, and C1-C7 flows."""

from __future__ import annotations

import base64
import binascii
import json
from pathlib import Path
from typing import Any
from urllib.parse import ParseResult, parse_qs, unquote

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_workbench.assistants.managed_cache import (
    ManagedDistributionStore,
    PlatformCapabilityPolicy,
)
from jiuwenswarm.genesis_workbench.assistants.package_codec import (
    ExportedPackage,
    PackageContractError,
    export_frozen_revision_to_zip,
)
from jiuwenswarm.genesis_workbench.assistants.package_installer import (
    ManagedPackageInstaller,
    evaluate_install_report,
)
from jiuwenswarm.genesis_workbench.assistants.schema import sha256_canonical
from jiuwenswarm.genesis_workbench.assistants.store import AssistantWorkbenchStore
from jiuwenswarm.genesis_workbench.assistants.test_runner import (
    evaluate_receipt_freshness,
    merge_effective_test_suite,
)
from jiuwenswarm.genesis_workbench.assistants.worker_assist_client import (
    WorkerAssistApiError,
    WorkerAssistPlatformClient,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_DEFAULT_CLIENT: WorkerAssistPlatformClient | None = None
_DEFAULT_INSTALLER: ManagedPackageInstaller | None = None
_DEFAULT_DIST_STORE: ManagedDistributionStore | None = None
_DEFAULT_POLICY_PROVIDER: PlatformCapabilityPolicy | None = None


def get_worker_assist_client() -> WorkerAssistPlatformClient:
    """Return singleton Platform Worker Assist client (C1-C7)."""
    global _DEFAULT_CLIENT
    if _DEFAULT_CLIENT is None:
        _DEFAULT_CLIENT = WorkerAssistPlatformClient()
    return _DEFAULT_CLIENT


def get_package_installer() -> ManagedPackageInstaller:
    """Return singleton machine-scoped ManagedPackageInstaller."""
    global _DEFAULT_INSTALLER
    if _DEFAULT_INSTALLER is None:
        _DEFAULT_INSTALLER = ManagedPackageInstaller()
    return _DEFAULT_INSTALLER


def get_managed_distribution_store() -> ManagedDistributionStore:
    """Return singleton ManagedDistributionStore."""
    global _DEFAULT_DIST_STORE
    if _DEFAULT_DIST_STORE is None:
        _DEFAULT_DIST_STORE = ManagedDistributionStore(
            client=get_worker_assist_client(),
            installer=get_package_installer(),
        )
    return _DEFAULT_DIST_STORE


def get_platform_capability_policy() -> PlatformCapabilityPolicy:
    """Return singleton C7 PlatformCapabilityPolicy (auto-falls back to local when signed out)."""
    global _DEFAULT_POLICY_PROVIDER
    if _DEFAULT_POLICY_PROVIDER is None:
        _DEFAULT_POLICY_PROVIDER = PlatformCapabilityPolicy(client=get_worker_assist_client())
    return _DEFAULT_POLICY_PROVIDER


def _decode_zip_base64(raw_b64: Any) -> bytes:
    if not isinstance(raw_b64, str) or not raw_b64.strip():
        raise WorkbenchError(400, "MISSING_ZIP_PAYLOAD", "请提供有效的 Base64 编码 ZIP 数据")
    try:
        return base64.b64decode(raw_b64.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise WorkbenchError(400, "INVALID_ZIP_BASE64", "ZIP Base64 数据格式无效") from exc


def _load_local_flow_steps(
    body: dict[str, Any],
    *,
    workspace_root: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Resolve local frozen Definition v2 steps documents for embedded_flow capabilities on export."""
    capabilities = body.get("capabilities") if isinstance(body, dict) else None
    if not isinstance(capabilities, list):
        return {}
    embedded_flows = [c for c in capabilities if isinstance(c, dict) and c.get("kind") == "embedded_flow"]
    if not embedded_flows:
        return {}
    root = (workspace_root if workspace_root is not None else get_workspace_root_dir()) / "workbench_skills" / "task_drafts"
    if not root.is_dir():
        return {}
    by_ref: dict[tuple[str, str, int, str], dict[str, Any]] = {}
    for path in sorted(root.rglob("wbd_*.json")):
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        ref = raw.get("flow_ref")
        defn = raw.get("definition")
        if not isinstance(ref, dict) or not isinstance(defn, dict):
            continue
        key = (
            str(ref.get("namespace") or ""),
            str(ref.get("task_id") or ""),
            int(ref.get("revision") or 0),
            str(ref.get("definition_digest") or ""),
        )
        steps = defn.get("steps")
        if isinstance(steps, list) and steps:
            by_ref[key] = {"schema_version": int(defn.get("schema_version") or 1), "steps": steps}

    out: dict[str, dict[str, Any]] = {}
    for cap in embedded_flows:
        ref = cap.get("flow_ref")
        if not isinstance(ref, dict):
            continue
        lookup = (
            str(ref.get("namespace") or ""),
            str(ref.get("task_id") or ""),
            int(ref.get("revision") or 0),
            str(ref.get("definition_digest") or ""),
        )
        if lookup in by_ref:
            out[str(cap["key"])] = by_ref[lookup]
    return out


def _export_revision_helper(
    a_store: AssistantWorkbenchStore,
    owner_key: str,
    package_key: str,
    *,
    revision_no: int | None = None,
    max_bytes: int | None = None,
    workspace_root: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any], ExportedPackage]:
    record = a_store.get_workspace_record(owner_key, package_key)
    target_rev_no = revision_no if revision_no is not None and revision_no > 0 else int(record.get("latest_revision_no") or 0)
    if target_rev_no <= 0:
        raise WorkbenchError(
            409,
            "NO_FROZEN_REVISION",
            "请先冻结修订后再导出或同步候选包",
            detail={"detail_key": "workbenchAssistants.gates.needFrozenRevision"},
        )
    revision = a_store.get_revision(owner_key, package_key, target_rev_no)
    suite = a_store.get_test_suite(owner_key, package_key)
    user_cases = list(suite.get("cases") or []) if isinstance(suite, dict) else []
    policy = a_store.policy_provider.get_effective_policy(owner_key)
    byte_limit = max_bytes if max_bytes is not None else int(policy.limits.package_max_bytes)
    flow_steps = _load_local_flow_steps(revision["body"], workspace_root=workspace_root)
    exported = export_frozen_revision_to_zip(
        record,
        revision,
        test_cases=user_cases if user_cases else None,
        flow_steps_by_key=flow_steps,
        max_bytes=byte_limit,
    )
    return record, revision, exported


def _build_export_preview_payload(
    a_store: AssistantWorkbenchStore,
    owner_key: str,
    package_key: str,
    *,
    revision_no: int | None = None,
    dist_store: ManagedDistributionStore | None = None,
    installer: ManagedPackageInstaller | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    record, revision, exported = _export_revision_helper(
        a_store,
        owner_key,
        package_key,
        revision_no=revision_no,
        workspace_root=workspace_root,
    )
    policy = a_store.policy_provider.get_effective_policy(owner_key)
    inspected = exported.inspected
    install_report = evaluate_install_report(inspected)
    storage_cap = policy.limits.storage_bytes_per_user
    storage_used = policy.limits.storage_used_bytes
    exceeds_quota = storage_cap is not None and (storage_used + inspected.size_bytes) > storage_cap
    synced = None
    if dist_store is not None:
        for item in dist_store.list_synced_revisions(owner_key, package_key=package_key):
            if (
                int(item.get("local_revision_no") or 0) == int(revision["revision_no"])
                and str(item.get("content_digest") or "").lower() == inspected.content_digest.lower()
            ):
                synced = item
                break
    return {
        "package_key": package_key,
        "local_revision_no": revision["revision_no"],
        "bundle_sha256": inspected.bundle_sha256,
        "content_digest": inspected.content_digest,
        "size_bytes": inspected.size_bytes,
        "max_bytes": policy.limits.package_max_bytes,
        "exceeds_quota": exceeds_quota,
        "roundtrip_verified": exported.roundtrip_verified,
        "canonical_definition_digest": exported.canonical_definition_digest,
        "derived": {
            "ceiling": inspected.risk.ceiling,
            "egress": list(inspected.risk.egress),
            "requires": list(inspected.risk.needs),
        },
        "scan": inspected.scan.to_dict(),
        "share_blocked_by_pii": inspected.scan.pii_found,
        "file_paths": sorted(inspected.files),
        "manifest": inspected.manifest,
        "install_report": install_report,
        "synced_revision": synced,
        "outbound_scope_note": "仅包含清单、专家子包、内嵌技能/流程与样例集；不包含对话历史、凭据、本机路径或个人绑定。",
    }


def _collect_distribution_overview(
    *,
    a_store: AssistantWorkbenchStore,
    owner_key: str,
    client: WorkerAssistPlatformClient,
    installer: ManagedPackageInstaller,
    dist_store: ManagedDistributionStore,
    package_key: str | None = None,
) -> dict[str, Any]:
    auth_readiness = client.get_auth_readiness()
    policy = a_store.policy_provider.get_effective_policy(owner_key)
    synced_revisions = dist_store.list_synced_revisions(owner_key, package_key=package_key)
    installed_packages = installer.list_installed(owner_key=owner_key)

    sent_shares: list[dict[str, Any]] = []
    received_shares: list[dict[str, Any]] = []
    submissions: list[dict[str, Any]] = []
    remote_packages: list[dict[str, Any]] = []
    remote_errors: list[dict[str, Any]] = []

    if auth_readiness["authenticated"] and auth_readiness["has_assist_scope"] and not policy.offline_expired:
        for label, fetcher in (
            ("packages", lambda: (client.list_packages(limit=50, offset=0).get("data") or [])),
            ("sent_shares", lambda: (client.list_sent_shares(limit=50, offset=0).get("data") or [])),
            (
                "received_shares",
                lambda: (client.list_received_shares(status="open", include_inactive=True, limit=50, offset=0).get("data") or []),
            ),
            ("submissions", lambda: (client.list_submissions(limit=50, offset=0).get("data") or [])),
        ):
            try:
                rows = fetcher()
                if label == "packages":
                    remote_packages = rows
                elif label == "sent_shares":
                    sent_shares = rows
                elif label == "received_shares":
                    received_shares = rows
                elif label == "submissions":
                    submissions = rows
            except WorkerAssistApiError as exc:
                remote_errors.append({
                    "section": label,
                    "code": exc.code,
                    "message": exc.message,
                    "detail_key": (exc.detail or {}).get("detail_key"),
                    "retryable": exc.retryable,
                })

    if package_key:
        sent_shares = [s for s in sent_shares if s.get("package_key") == package_key]
        submissions = [s for s in submissions if s.get("package_key") == package_key]

    cached_catalog = dist_store.get_cached_catalog(owner_key)
    return {
        "auth": auth_readiness,
        "policy": policy.to_dict(),
        "synced_revisions": synced_revisions,
        "remote_packages": remote_packages,
        "sent_shares": sent_shares,
        "received_shares": received_shares,
        "submissions": submissions,
        "installed_packages": installed_packages,
        "enterprise_catalog_cached": cached_catalog is not None,
        "enterprise_catalog_count": len(((cached_catalog or {}).get("payload") or {}).get("data") or []),
        "remote_errors": remote_errors,
    }


def dispatch_distribution_request(
    *,
    method: str,
    rest: str,
    parsed: ParseResult,
    read_json_body: Any,
    write_json: Any,
    a_store: AssistantWorkbenchStore,
    owner_key: str,
    client: WorkerAssistPlatformClient | None = None,
    installer: ManagedPackageInstaller | None = None,
    dist_store: ManagedDistributionStore | None = None,
    workspace_root: Path | None = None,
) -> bool:
    """Handle P7.0-P7.3 sub-routes under /api/genesis/workbench/assistants/*."""
    wa_client = client if client is not None else get_worker_assist_client()
    pkg_installer = installer if installer is not None else get_package_installer()
    d_store = dist_store if dist_store is not None else (
        ManagedDistributionStore(client=wa_client, installer=pkg_installer, workspace_root=workspace_root)
        if client is not None or installer is not None or workspace_root is not None
        else get_managed_distribution_store()
    )

    parts = [unquote(seg) for seg in rest.split("/") if seg]
    if not parts:
        return False

    # ── Local Package Inspection & Staging (/assistants/packages/*) ──────────
    if parts[0] == "packages":
        if parts == ["packages", "installed"] and method == "GET":
            write_json(200, {"installed": pkg_installer.list_installed(owner_key=owner_key)})
            return True

        if parts == ["packages", "inspect-local"] and method == "POST":
            body = read_json_body()
            zip_bytes = _decode_zip_base64(body.get("zip_base64"))
            available_apps = set(body.get("available_app_keys")) if isinstance(body.get("available_app_keys"), list) else None
            mapped_slots = set(body.get("mapped_slots")) if isinstance(body.get("mapped_slots"), list) else None
            granted_skills = set(body.get("granted_org_skills")) if isinstance(body.get("granted_org_skills"), list) else None
            inspected, report = pkg_installer.inspect_zip(
                zip_bytes,
                owner_key=owner_key,
                available_app_keys=available_apps,
                mapped_slots=mapped_slots,
                granted_org_skills=granted_skills,
            )
            write_json(200, {"package": inspected.to_summary_dict(), "install_report": report})
            return True

        if parts == ["packages", "install-local"] and method == "POST":
            body = read_json_body()
            zip_bytes = _decode_zip_base64(body.get("zip_base64"))
            source_ref = str(body.get("source_ref") or f"local-{len(zip_bytes)}").strip()
            available_apps = set(body.get("available_app_keys")) if isinstance(body.get("available_app_keys"), list) else None
            mapped_slots = set(body.get("mapped_slots")) if isinstance(body.get("mapped_slots"), list) else None
            granted_skills = set(body.get("granted_org_skills")) if isinstance(body.get("granted_org_skills"), list) else None
            record = pkg_installer.install_zip(
                zip_bytes,
                source="local_import",
                source_ref=source_ref,
                owner_key=owner_key,
                available_app_keys=available_apps,
                mapped_slots=mapped_slots,
                granted_org_skills=granted_skills,
            )
            write_json(201, {"installed": record, "install_report": record["install_report"]})
            return True

        if len(parts) == 3 and parts[1] == "installed" and method == "DELETE":
            install_id = parts[2]
            removed = pkg_installer.uninstall_reference(install_id, owner_key=owner_key)
            gc_removed = pkg_installer.gc_unreferenced() if removed else []
            write_json(200, {"removed": removed, "install_id": install_id, "gc_removed_digests": gc_removed})
            return True

        return False

    # ── Platform Distribution Hub (/assistants/distribution/*) ───────────────
    if parts[0] == "distribution":
        if parts == ["distribution", "overview"] and method == "GET":
            qs = parse_qs(parsed.query)
            pkg_key = (qs.get("package_key") or [""])[0].strip() or None
            write_json(
                200,
                _collect_distribution_overview(
                    a_store=a_store,
                    owner_key=owner_key,
                    client=wa_client,
                    installer=pkg_installer,
                    dist_store=d_store,
                    package_key=pkg_key,
                ),
            )
            return True

        if parts == ["distribution", "refresh-policy"] and method == "POST":
            provider = a_store.policy_provider
            if isinstance(provider, PlatformCapabilityPolicy):
                policy = provider.get_effective_policy(owner_key, force_refresh=True)
            else:
                policy = provider.get_effective_policy(owner_key)
            write_json(200, {"policy": policy.to_dict(), "auth": wa_client.get_auth_readiness()})
            return True

        if parts == ["distribution", "recipient-candidates"] and method == "GET":
            qs = parse_qs(parsed.query)
            query = (qs.get("q") or [""])[0].strip()
            write_json(200, wa_client.search_recipient_candidates(query))
            return True

        if parts == ["distribution", "shares"] and method == "POST":
            body = read_json_body()
            policy = a_store.policy_provider.get_effective_policy(owner_key)
            if not policy.allows("share"):
                raise WorkbenchError(
                    403,
                    policy.denial_reason("share") or "PERMISSION_DENIED",
                    "当前没有分享给同事的权限",
                    detail={"detail_key": "workbenchAssistants.gates.noSharePermission"},
                )
            pkg_id = str(body.get("package_id") or "").strip()
            rev_no = int(body.get("revision_no") or 0)
            if not pkg_id or rev_no < 1:
                raise WorkbenchError(400, "INVALID_REQUEST", "请提供有效的 package_id 与 revision_no")
            recipients = body.get("recipient_user_ids")
            if not isinstance(recipients, list) or not recipients:
                raise WorkbenchError(400, "INVALID_REQUEST", "请至少选择一名接收同事")
            if len(recipients) > policy.limits.share_max_recipients:
                raise WorkbenchError(
                    422,
                    "SHARE_RECIPIENTS_EXCEEDED",
                    f"单次分享人数超出策略上限（最多 {policy.limits.share_max_recipients} 人）",
                    detail={"detail_key": "workbenchAssistants.errors.shareRecipientsExceeded"},
                )
            term_days = body.get("term_days")
            if term_days is not None:
                parsed_term = int(term_days)
                if parsed_term < 1:
                    raise WorkbenchError(400, "INVALID_REQUEST", "分享有效天数必须大于等于 1")
                if policy.limits.share_max_term_days is not None and parsed_term > int(policy.limits.share_max_term_days):
                    raise WorkbenchError(
                        422,
                        "SHARE_TERM_EXCEEDED",
                        f"分享有效期超出策略上限（最多 {policy.limits.share_max_term_days} 天）",
                        detail={"detail_key": "workbenchAssistants.errors.shareTermExceeded"},
                    )
            # Local preflight against known synced revision metadata: enforce readonly, zero-egress, zero-PII.
            matched_sync = next(
                (
                    s
                    for s in d_store.list_synced_revisions(owner_key)
                    if str(s.get("remote_package_id")) == pkg_id and int(s.get("remote_revision_no") or 0) == rev_no
                ),
                None,
            )
            if matched_sync is not None:
                if int(matched_sync.get("ceiling") or 0) > 0:
                    raise WorkbenchError(
                        422,
                        "SHARE_CEILING_EXCEEDED",
                        "仅允许分享只读（上限 0）助理，请走企业评审",
                        detail={"detail_key": "workbenchAssistants.errors.shareCeilingExceeded"},
                    )
                if matched_sync.get("egress"):
                    raise WorkbenchError(
                        422,
                        "SHARE_EGRESS_FORBIDDEN",
                        "含外发能力的助理禁止同事分享，请走企业评审",
                        detail={"detail_key": "workbenchAssistants.errors.shareEgressForbidden"},
                    )
                if str(matched_sync.get("scan_status") or "passed") != "passed":
                    raise WorkbenchError(
                        422,
                        "SHARE_PII_FOUND",
                        "检测到个人信息告警，禁止同事分享",
                        detail={"detail_key": "workbenchAssistants.errors.sharePiiFound"},
                    )
            result = wa_client.create_share(
                package_id=pkg_id,
                revision_no=rev_no,
                recipient_user_ids=[str(uid) for uid in recipients],
                term_days=int(term_days) if term_days is not None else None,
                note=str(body.get("note") or ""),
                idempotency_key=body.get("idempotency_key"),
            )
            write_json(201 if result.get("created") else 200, {"share": result})
            return True

        if len(parts) == 3 and parts[1] == "shares" and method == "DELETE":
            qs = parse_qs(parsed.query)
            reason = (qs.get("reason") or [None])[0]
            result = wa_client.revoke_share(parts[2], reason=reason)
            write_json(200, {"share": result})
            return True

        if len(parts) == 4 and parts[1] == "shares" and parts[3] == "accept" and method == "POST":
            result = wa_client.accept_share(parts[2])
            write_json(200, {"share": result})
            return True

        if len(parts) == 4 and parts[1] == "shares" and parts[3] == "decline" and method == "POST":
            result = wa_client.decline_share(parts[2])
            write_json(200, {"share": result})
            return True

        if len(parts) == 4 and parts[1] == "shares" and parts[3] == "install" and method == "POST":
            share_id = parts[2]
            body = read_json_body()
            # Security invariant: verify share is accepted & downloadable before downloading bundle.
            received = wa_client.list_received_shares(status="accepted", include_inactive=False, limit=100, offset=0)
            matched = next(
                (item for item in (received.get("data") or []) if str(item.get("share_id")) == share_id),
                None,
            )
            if matched is None or not matched.get("downloadable"):
                raise WorkbenchError(
                    403,
                    "SHARE_NOT_DOWNLOADABLE",
                    "请先接受有效分享后再下载与安装",
                    detail={"detail_key": "workbenchAssistants.errors.shareNotDownloadable"},
                )
            downloaded = wa_client.download_revision_bundle(
                str(matched["package_id"]),
                int(matched["revision_no"]),
                expected_bundle_sha256=str(matched.get("bundle_sha256") or "") or None,
                expected_content_digest=str(matched.get("content_digest") or "") or None,
            )
            available_apps = set(body.get("available_app_keys")) if isinstance(body.get("available_app_keys"), list) else None
            mapped_slots = set(body.get("mapped_slots")) if isinstance(body.get("mapped_slots"), list) else None
            granted_skills = set(body.get("granted_org_skills")) if isinstance(body.get("granted_org_skills"), list) else None
            installed = pkg_installer.install_zip(
                downloaded.zip_bytes,
                source="peer_share",
                source_ref=share_id,
                owner_key=owner_key,
                remote_package_id=str(matched["package_id"]),
                remote_revision_no=int(matched["revision_no"]),
                declared_bundle_sha256=downloaded.bundle_sha256,
                declared_content_digest=downloaded.content_digest,
                available_app_keys=available_apps,
                mapped_slots=mapped_slots,
                granted_org_skills=granted_skills,
            )
            write_json(201, {"installed": installed, "install_report": installed["install_report"]})
            return True

        if parts == ["distribution", "submissions"] and method == "POST":
            body = read_json_body()
            policy = a_store.policy_provider.get_effective_policy(owner_key)
            if not policy.allows("submit_review"):
                raise WorkbenchError(
                    403,
                    policy.denial_reason("submit_review") or "PERMISSION_DENIED",
                    "当前没有提交企业评审的权限",
                    detail={"detail_key": "workbenchAssistants.gates.noSubmitPermission"},
                )
            sub_pkg_id = str(body.get("package_id") or "").strip()
            sub_rev_no = int(body.get("revision_no") or 0)
            if not sub_pkg_id or sub_rev_no < 1:
                raise WorkbenchError(400, "INVALID_REQUEST", "请提供有效的 package_id 与 revision_no")
            summary_text = str(body.get("summary") or "").strip()
            if not summary_text:
                raise WorkbenchError(400, "INVALID_REQUEST", "用途说明不能为空")
            test_evidence = body.get("test_evidence")
            pkg_key = str(body.get("package_key") or "").strip()
            local_rev_no = body.get("local_revision_no")
            if test_evidence is None and pkg_key and isinstance(local_rev_no, int) and local_rev_no > 0:
                # Auto-populate self-reported evidence from fresh local test receipt if available.
                try:
                    rev = a_store.get_revision(owner_key, pkg_key, local_rev_no)
                    receipts = a_store.list_receipts(owner_key, pkg_key)
                    stored_suite = a_store.get_test_suite(owner_key, pkg_key)
                    effective_suite = merge_effective_test_suite(
                        rev["body"],
                        rev["derived"],
                        stored_suite,
                    )
                    target = str(body.get("test_target") or "local_fixture")
                    env_digest = str(body.get("target_env_digest") or "") or sha256_canonical(
                        {"target": target, "scope": rev["body"].get("scope")},
                    )
                    latest_receipt = next(
                        (r for r in receipts if r.get("test_target") == target),
                        receipts[0] if receipts else None,
                    )
                    freshness = evaluate_receipt_freshness(
                        rev,
                        latest_receipt,
                        current_suite_digest=sha256_canonical(effective_suite),
                        test_target=target,
                        target_env_digest=env_digest,
                    )
                    if freshness.get("valid") and isinstance(latest_receipt, dict):
                        rec_sum = latest_receipt.get("summary") or {}
                        total = int(rec_sum.get("total") or 0)
                        passed = int(rec_sum.get("passed") or 0)
                        if total >= 1:
                            test_evidence = {
                                "passed": min(passed, total),
                                "total": total,
                                "target": str(latest_receipt.get("test_target") or target),
                            }
                except WorkbenchError:
                    pass
            result = wa_client.create_submission(
                package_id=str(body.get("package_id") or "").strip(),
                revision_no=int(body.get("revision_no") or 0),
                summary=summary_text,
                title=body.get("title"),
                submit_reason=str(body.get("submit_reason") or ""),
                suggested_audience_note=str(body.get("suggested_audience_note") or ""),
                test_evidence=test_evidence,
                previous_submission_id=body.get("previous_submission_id"),
                idempotency_key=body.get("idempotency_key"),
            )
            write_json(201 if result.get("created") else 200, {"submission": result})
            return True

        if len(parts) == 3 and parts[1] == "submissions" and method == "DELETE":
            result = wa_client.withdraw_submission(parts[2])
            write_json(200, {"submission": result})
            return True

        if parts == ["distribution", "verify"] and method == "POST":
            summary = d_store.verify_all_managed(owner_key)
            write_json(200, summary)
            return True

        if parts == ["distribution", "catalog"] and method == "GET":
            qs = parse_qs(parsed.query)
            force = (qs.get("refresh") or ["true"])[0].lower() != "false"
            if force:
                record = d_store.refresh_catalog(owner_key)
            else:
                record = d_store.get_cached_catalog(owner_key) or d_store.refresh_catalog(owner_key)
            write_json(200, record)
            return True

        if len(parts) == 4 and parts[1] == "apps" and parts[3] == "resolution" and method == "GET":
            record = d_store.refresh_app_resolution(owner_key, parts[2])
            write_json(200, record)
            return True

        return False

    # ── Per-Assistant P7 Sub-Routes (/assistants/{package_key}/...) ──────────
    package_key = parts[0]
    tail = parts[1:]

    if tail == ["export-preview"] and method == "POST":
        body = read_json_body()
        rev_no = int(body.get("revision_no") or 0) or None
        preview = _build_export_preview_payload(
            a_store,
            owner_key,
            package_key,
            revision_no=rev_no,
            dist_store=d_store,
            installer=pkg_installer,
            workspace_root=workspace_root,
        )
        write_json(200, preview)
        return True

    if tail == ["export-bundle"] and method == "GET":
        qs = parse_qs(parsed.query)
        raw_rev = (qs.get("revision_no") or [""])[0]
        rev_no = int(raw_rev) if raw_rev.isdigit() else None
        _record, revision, exported = _export_revision_helper(
            a_store,
            owner_key,
            package_key,
            revision_no=rev_no,
            workspace_root=workspace_root,
        )
        write_json(
            200,
            {
                "filename": f"{package_key}-r{revision['revision_no']}.zip",
                "package_key": package_key,
                "local_revision_no": revision["revision_no"],
                "bundle_sha256": exported.inspected.bundle_sha256,
                "content_digest": exported.inspected.content_digest,
                "size_bytes": exported.inspected.size_bytes,
                "roundtrip_verified": exported.roundtrip_verified,
                "zip_base64": base64.b64encode(exported.zip_bytes).decode("ascii"),
            },
        )
        return True

    if tail == ["sync"] and method == "POST":
        body = read_json_body()
        rev_no = int(body.get("revision_no") or 0) or None
        policy = a_store.policy_provider.get_effective_policy(owner_key)
        if not policy.authenticated:
            raise WorkbenchError(
                401,
                "UNAUTHORIZED",
                "请先登录企业账号后再同步助理包到平台",
                detail={"detail_key": "workbenchAssistants.errors.unauthorized"},
            )
        if not (policy.allows("personal") or policy.allows("enterprise_dev")):
            raise WorkbenchError(
                403,
                policy.denial_reason("personal") or "PERMISSION_DENIED",
                "当前没有同步助理包的创作权限",
                detail={"detail_key": "workbenchAssistants.errors.permissionDenied"},
            )
        _record, revision, exported = _export_revision_helper(
            a_store,
            owner_key,
            package_key,
            revision_no=rev_no,
            max_bytes=policy.limits.package_max_bytes,
            workspace_root=workspace_root,
        )
        storage_cap = policy.limits.storage_bytes_per_user
        if storage_cap is not None and (policy.limits.storage_used_bytes + exported.inspected.size_bytes) > storage_cap:
            raise WorkbenchError(
                409,
                "QUOTA_EXCEEDED",
                "个人存储配额不足，请清理旧修订后再同步",
                detail={"detail_key": "workbenchAssistants.errors.quotaExceeded"},
            )
        remote_summary = wa_client.upload_package_revision(
            package_key=package_key,
            zip_bytes=exported.zip_bytes,
            declared_bundle_sha256=exported.inspected.bundle_sha256,
            declared_content_digest=exported.inspected.content_digest,
        )
        sync_entry = d_store.record_synced_revision(
            owner_key=owner_key,
            package_key=package_key,
            local_revision_no=int(revision["revision_no"]),
            remote_summary=remote_summary,
        )
        write_json(
            201 if remote_summary.get("created") else 200,
            {
                "synced_revision": sync_entry,
                "remote_summary": remote_summary,
                "scan": exported.inspected.scan.to_dict(),
                "roundtrip_verified": exported.roundtrip_verified,
            },
        )
        return True

    return False
