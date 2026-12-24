"""HTTP router for /api/genesis/workbench/assistants/* (P6.1 assembly + P6.2a resolution)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
from typing import Any
from urllib.parse import ParseResult, parse_qs, unquote

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_models.catalog import classify_model_egress_zone
from jiuwenswarm.genesis_workbench.agents import list_workbench_agents
from jiuwenswarm.genesis_workbench.assistants.binding_store import PersonalBindingStore
from jiuwenswarm.genesis_workbench.assistants.distribution_routes import (
    dispatch_distribution_request,
    get_platform_capability_policy,
)
from jiuwenswarm.genesis_workbench.assistants.extension_routes import dispatch_extension_request
from jiuwenswarm.genesis_workbench.assistants.extension_runtime import ExtensionRuntimeService
from jiuwenswarm.genesis_workbench.assistants.managed_cache import ManagedDistributionStore
from jiuwenswarm.genesis_workbench.assistants.package_installer import ManagedPackageInstaller
from jiuwenswarm.genesis_workbench.assistants.policy import (
    CapabilityPolicyProvider,
)
from jiuwenswarm.genesis_workbench.assistants.worker_assist_client import WorkerAssistPlatformClient
from jiuwenswarm.genesis_workbench.assistants.resolver import resolve_assistant_context
from jiuwenswarm.genesis_workbench.assistants.schema import sha256_canonical
from jiuwenswarm.genesis_workbench.assistants.store import AssistantWorkbenchStore
from jiuwenswarm.genesis_workbench.assistants.test_runner import (
    VALID_TEST_TARGETS,
    evaluate_distribution_gates,
    evaluate_receipt_freshness,
    merge_effective_test_suite,
    run_regression_suite,
)
from jiuwenswarm.genesis_workbench.assistants.vocabulary import (
    derive_risk_and_requirements,
    get_capability_index,
    map_flow_ops_to_uses,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.history_store import resolve_active_owner_key
from jiuwenswarm.genesis_workbench.platform_client import WorkbenchPlatformClient
from jiuwenswarm.genesis_workbench.store import WorkbenchStore

logger = logging.getLogger(__name__)

_DEFAULT_STORE: AssistantWorkbenchStore | None = None
_DEFAULT_BINDING_STORE: PersonalBindingStore | None = None
_SLUG_RE = re.compile(r"[^a-z0-9-]+")


def get_assistant_workbench_store() -> AssistantWorkbenchStore:
    """Return singleton AssistantWorkbenchStore backed by Platform C7 policy (with local fallback)."""
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = AssistantWorkbenchStore(policy_provider=get_platform_capability_policy())
    return _DEFAULT_STORE


def get_personal_binding_store() -> PersonalBindingStore:
    """Return singleton PersonalBindingStore."""
    global _DEFAULT_BINDING_STORE
    if _DEFAULT_BINDING_STORE is None:
        _DEFAULT_BINDING_STORE = PersonalBindingStore()
    return _DEFAULT_BINDING_STORE


def _to_kebab_key(raw: str, fallback: str = "app-default") -> str:
    cleaned = _SLUG_RE.sub("-", str(raw or "").strip().lower()).strip("-")
    if len(cleaned) < 2:
        cleaned = fallback
    return cleaned[:64].strip("-") or fallback


def _scan_frozen_flows_readonly(workspace_root: Path | None = None) -> list[dict[str, Any]]:
    """Read-only FlowCatalogView scanning frozen Definition v2 revisions without touching P5.6 code."""
    root = (workspace_root if workspace_root is not None else get_workspace_root_dir()) / "workbench_skills" / "task_drafts"
    if not root.is_dir():
        return []
    flows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    for path in sorted(root.rglob("wbd_*.json")):
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        flow_ref = raw.get("flow_ref")
        definition = raw.get("definition")
        if not isinstance(flow_ref, dict) or not isinstance(definition, dict):
            continue
        if definition.get("schema_version") != 2:
            continue
        ns = str(flow_ref.get("namespace") or "").strip()
        tid = str(flow_ref.get("task_id") or "").strip()
        rev = flow_ref.get("revision")
        digest = str(flow_ref.get("definition_digest") or "").strip()
        if not ns or not tid or not isinstance(rev, int) or len(digest) != 64:
            continue
        key = (ns, tid, rev)
        if key in seen:
            continue
        seen.add(key)
        ops = [str(step.get("op") or "") for step in definition.get("steps", []) if isinstance(step, dict)]
        uses, unknown_ops = map_flow_ops_to_uses(ops)
        summary = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
        is_page_bound = bool(definition.get("targets")) or any(
            op.startswith("browser.") for op in ops
        )
        flows.append({
            "flow_ref": {
                "namespace": ns,
                "task_id": tid,
                "revision": rev,
                "definition_digest": digest,
            },
            "name": str(summary.get("name") or tid),
            "app_ref": str(definition.get("app_ref") or ""),
            "purpose": str(definition.get("purpose") or "observed"),
            "step_count": len(ops),
            "ops": ops,
            "is_page_bound": is_page_bound,
            "uses": uses,
            "unknown_ops": unknown_ops,
        })
    return flows


def _resolve_local_flow_metadata(
    body: dict[str, Any],
    *,
    workspace_root: Path | None = None,
) -> tuple[dict[str, list[str]], set[str]]:
    """Lookup real Definition v2 step ops & page-bound markers for embedded_flow capabilities."""
    capabilities = body.get("capabilities") if isinstance(body, dict) else None
    if not isinstance(capabilities, list):
        return {}, set()
    embedded_flows = [c for c in capabilities if isinstance(c, dict) and c.get("kind") == "embedded_flow"]
    if not embedded_flows:
        return {}, set()
    catalog = _scan_frozen_flows_readonly(workspace_root=workspace_root)
    by_ref: dict[tuple[str, str, int, str], dict[str, Any]] = {}
    for item in catalog:
        ref = item["flow_ref"]
        by_ref[(ref["namespace"], ref["task_id"], int(ref["revision"]), ref["definition_digest"])] = item
    flow_ops_by_key: dict[str, list[str]] = {}
    page_bound_keys: set[str] = set()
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
        matched = by_ref.get(lookup)
        if matched is not None:
            flow_ops_by_key[str(cap["key"])] = list(matched.get("ops") or [])
            if matched.get("is_page_bound"):
                page_bound_keys.add(str(cap["key"]))
    return flow_ops_by_key, page_bound_keys


def build_parts_catalog(
    wb_store: WorkbenchStore,
    wb_platform: WorkbenchPlatformClient,
    *,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Assemble lightweight parts catalog (apps/scenes, experts, tools, skills, frozen flows)."""
    vocab = get_capability_index()
    org_result = wb_platform.get_org_apps(force_refresh=False)
    personal_apps = [app.to_dict() for app in wb_store.list_personal_apps()]

    apps: list[dict[str, Any]] = []
    for raw in list(org_result.get("apps") or []) + personal_apps:
        source = str(raw.get("source") or "personal")
        app_id = str(raw.get("app_id") or "")
        app_instance_id = str(raw.get("app_instance_id") or (f"local:{app_id}" if source == "personal" else app_id))
        app_key = str(raw.get("app_key") or _to_kebab_key(app_id, fallback="workbench-app"))
        raw_scenes = raw.get("scenes") if isinstance(raw.get("scenes"), list) and raw.get("scenes") else [
            {"scene_key": "default-page", "name": "默认页面", "url_patterns": [str(raw.get("url") or "*")]},
        ]
        apps.append({
            "app_id": app_id,
            "app_instance_id": app_instance_id,
            "app_key": app_key,
            "name": str(raw.get("name") or app_id),
            "url": str(raw.get("url") or ""),
            "source": source,
            "app_origin": "local_own" if source == "personal" else "enterprise",
            "scenes": raw_scenes,
        })

    experts: list[dict[str, Any]] = []
    skills_seen: set[str] = set()
    skills: list[dict[str, Any]] = []
    for opt in list_workbench_agents():
        if not opt.enabled:
            continue
        # Zero-trust default: only enterprise-managed org experts are known intranet;
        # local/custom experts without verified model metadata report "unknown" rather than guessing.
        model_zone = classify_model_egress_zone({"source": "genesis-platform"} if opt.source == "org" else None)
        rev_digest = sha256_canonical({
            "agent_id": opt.agent_id,
            "kind": opt.kind,
            "skills": opt.skills,
            "tool_allowlist": opt.tool_allowlist,
            "prompt": opt.system_prompt,
        })
        exp_kind = "builtin" if opt.kind == "default" else ("org_expert" if opt.source == "org" else "local_expert")
        experts.append({
            "expert_id": opt.agent_id,
            "kind": exp_kind,
            "name": opt.name,
            "description": opt.description,
            "revision_digest": rev_digest,
            "default_egress_zone": model_zone,
            "skills": list(opt.skills),
        })
        for slug in opt.skills:
            if slug and slug not in skills_seen:
                skills_seen.add(slug)
                skills.append({
                    "skill_id": slug,
                    "name": slug,
                    "source": opt.source,
                    "revision_digest": sha256_canonical({"skill_id": slug, "source": opt.source}),
                })

    builtin_tools: list[dict[str, Any]] = []
    for tool_id, cap_id in sorted(vocab.builtin_to_id.items()):
        entry = vocab.by_id[cap_id]
        builtin_tools.append({
            "id": tool_id,
            "capability_id": cap_id,
            "ceiling": int(entry.get("ceiling", 0)),
            "egress": bool(entry.get("egress", False)),
            "description": str(entry.get("description") or ""),
        })

    return {
        "vocab_version": vocab.vocab_version,
        "apps": apps,
        "experts": experts,
        "builtin_tools": builtin_tools,
        "skills": skills,
        "flows": _scan_frozen_flows_readonly(workspace_root=workspace_root),
    }


def build_assistant_detail_payload(
    store: AssistantWorkbenchStore,
    owner_key: str,
    package_key: str,
    *,
    test_target: str = "local_fixture",
    target_env_digest: str | None = None,
) -> dict[str, Any]:
    """Build complete UI detail payload including derived risk, tests, freshness, and gates."""
    if test_target not in VALID_TEST_TARGETS:
        raise WorkbenchError(400, "INVALID_TEST_TARGET", f"不支持的测试目标：{test_target}")
    policy = store.policy_provider.get_effective_policy(owner_key)
    record = store.get_workspace_record(owner_key, package_key)
    revisions = store.list_revisions(owner_key, package_key)
    latest_rev = revisions[0] if revisions else None
    draft_derived = derive_risk_and_requirements(
        record["draft_body"],
        index=store.vocab_index,
        verify_declared_uses=False,
    )
    active_body = latest_rev["body"] if latest_rev is not None else record["draft_body"]
    active_derived = latest_rev["derived"] if latest_rev is not None else draft_derived

    stored_suite = store.get_test_suite(owner_key, package_key)
    effective_suite = merge_effective_test_suite(active_body, active_derived, stored_suite)
    suite_digest = sha256_canonical(effective_suite)
    env_digest = target_env_digest or sha256_canonical({"target": test_target, "scope": active_body.get("scope")})

    receipts = store.list_receipts(owner_key, package_key)
    matching_receipt = next(
        (
            r
            for r in receipts
            if latest_rev is not None
            and r.get("test_target") == test_target
            and r.get("target_env_digest") == env_digest
        ),
        None,
    )
    freshness = (
        evaluate_receipt_freshness(
            latest_rev,
            matching_receipt,
            current_suite_digest=suite_digest,
            test_target=test_target,
            target_env_digest=env_digest,
        )
        if latest_rev is not None
        else {"status": "none", "valid": False, "inherited_from_rename": False, "reason_key": "no_frozen_revision"}
    )
    portability = store.check_portability(
        owner_key,
        package_key,
        revision_no=latest_rev["revision_no"] if latest_rev is not None else None,
    )
    gates = evaluate_distribution_gates(
        record,
        latest_rev,
        freshness,
        policy,
        portability=portability,
    )
    return {
        "workspace": record,
        "draft_derived": draft_derived,
        "has_unfrozen_changes": (
            latest_rev is None
            or sha256_canonical(record["draft_body"]) != sha256_canonical(latest_rev["body"])
        ),
        "revisions": revisions,
        "effective_test_suite": effective_suite,
        "receipts": receipts[:20],
        "test_freshness": freshness,
        "portability": portability,
        "gates": gates,
        "policy": policy.to_dict(),
    }


def dispatch_assistant_workbench_request(
    *,
    method: str,
    subpath: str,
    parsed: ParseResult,
    read_json_body: Any,
    write_json: Any,
    wb_store: WorkbenchStore,
    wb_platform: WorkbenchPlatformClient,
    assistant_store: AssistantWorkbenchStore | None = None,
    binding_store: PersonalBindingStore | None = None,
    owner_key_override: str | None = None,
    policy_provider_override: CapabilityPolicyProvider | None = None,
    worker_assist_client_override: WorkerAssistPlatformClient | None = None,
    package_installer_override: ManagedPackageInstaller | None = None,
    distribution_store_override: ManagedDistributionStore | None = None,
    extension_service_override: ExtensionRuntimeService | None = None,
) -> bool:
    """Dispatch /api/genesis/workbench/assistants/* requests."""
    if subpath != "/assistants" and not subpath.startswith("/assistants/"):
        return False

    a_store = assistant_store if assistant_store is not None else get_assistant_workbench_store()
    if policy_provider_override is not None and assistant_store is None:
        a_store = AssistantWorkbenchStore(policy_provider=policy_provider_override)
    b_store = binding_store if binding_store is not None else get_personal_binding_store()
    owner_key = owner_key_override if owner_key_override is not None else resolve_active_owner_key()
    rest = subpath[len("/assistants"):].strip("/")

    # GET /assistants -> summaries + effective C7 policy
    if method == "GET" and not rest:
        policy = a_store.policy_provider.get_effective_policy(owner_key)
        write_json(200, {
            "assistants": a_store.list_summaries(owner_key),
            "policy": policy.to_dict(),
        })
        return True

    # POST /assistants -> create new or forked assistant
    if method == "POST" and not rest:
        body = read_json_body()
        draft_body = body.get("draft_body") if isinstance(body.get("draft_body"), dict) else {}
        flow_ops_by_key, page_bound_flow_keys = _resolve_local_flow_metadata(draft_body)
        created = a_store.create_assistant(
            owner_key,
            origin=str(body.get("origin") or "mine"),
            draft_body=draft_body,
            local_target_bindings=body.get("local_target_bindings") if isinstance(body.get("local_target_bindings"), list) else [],
            local_slot_bindings=body.get("local_slot_bindings") if isinstance(body.get("local_slot_bindings"), list) else [],
            initial_freeze_note=body.get("initial_freeze_note") if isinstance(body.get("initial_freeze_note"), str) else None,
            flow_ops_by_key=flow_ops_by_key,
            page_bound_flow_keys=page_bound_flow_keys,
        )
        detail = build_assistant_detail_payload(a_store, owner_key, created["package_key"])
        write_json(201, detail)
        return True

    # GET /assistants/parts-catalog
    if method == "GET" and rest == "parts-catalog":
        write_json(200, build_parts_catalog(wb_store, wb_platform))
        return True

    # POST /assistants/resolve (P6.2a deterministic resolution endpoint)
    if method == "POST" and rest == "resolve":
        body = read_json_body()
        policy = a_store.policy_provider.get_effective_policy(owner_key)
        host_ctx = dict(body.get("host_context") or {})
        host_ctx["owner_key"] = owner_key
        app_entry = dict(body.get("app_catalog_entry") or {})
        scope = {
            "workspace_id": str(host_ctx.get("workspace_id") or "default"),
            "owner_key": owner_key,
            "issuer": str(host_ctx.get("issuer") or "local"),
            "tenant_id": str(host_ctx.get("tenant_id") or ""),
            "app_instance_id": str(host_ctx.get("app_instance_id") or app_entry.get("app_instance_id") or ""),
            "environment": str(host_ctx.get("environment") or "local"),
        }
        p_settings = b_store.get_settings(scope) if scope["app_instance_id"] else None
        local_revs: dict[str, dict[str, Any]] = {}
        general_list: list[dict[str, Any]] = []
        for summary in a_store.list_summaries(owner_key):
            rev_no = int(summary.get("active_revision_no") or summary.get("latest_revision_no") or 0)
            if rev_no <= 0:
                continue
            rev = a_store.get_revision(owner_key, summary["package_key"], rev_no)
            local_revs[summary["package_key"]] = rev
            if rev["body"].get("scope") == "general":
                general_list.append({
                    "package_key": rev["package_key"],
                    "name": rev["body"].get("name"),
                    "revision_no": rev["revision_no"],
                    "content_digest": rev["content_digest"],
                    "ceiling": int(rev["derived"].get("ceiling", 0)),
                    "tasks": [t["task_key"] for t in rev["body"].get("tasks", [])],
                })
        resolved = resolve_assistant_context(
            host_context=host_ctx,
            app_catalog_entry=app_entry,
            capability_policy=policy,
            enterprise_resolution=body.get("enterprise_resolution"),
            shared_assistants=body.get("shared_assistants"),
            personal_settings=p_settings,
            local_personal_revisions=local_revs,
            local_general_assistants=general_list,
            device_readiness=body.get("device_readiness"),
            tab_override=body.get("tab_override"),
        )
        write_json(200, resolved)
        return True

    # GET / POST /assistants/bindings (P6.2a scoped personal binding store)
    if rest == "bindings":
        if method == "GET":
            qs = parse_qs(parsed.query)
            app_instance_id = (qs.get("app_instance_id") or [""])[0].strip()
            if not app_instance_id:
                raise WorkbenchError(400, "MISSING_APP_INSTANCE_ID", "缺少 app_instance_id 参数")
            scope = {
                "workspace_id": (qs.get("workspace_id") or ["default"])[0].strip() or "default",
                "owner_key": owner_key,
                "issuer": (qs.get("issuer") or ["local"])[0].strip() or "local",
                "tenant_id": (qs.get("tenant_id") or [""])[0].strip(),
                "app_instance_id": app_instance_id,
                "environment": (qs.get("environment") or ["local"])[0].strip() or "local",
            }
            write_json(200, b_store.get_settings(scope))
            return True
        if method == "POST":
            body = read_json_body()
            raw_scope = body.get("scope") if isinstance(body.get("scope"), dict) else {}
            app_instance_id = str(raw_scope.get("app_instance_id") or "").strip()
            if not app_instance_id:
                raise WorkbenchError(400, "MISSING_APP_INSTANCE_ID", "缺少 scope.app_instance_id")
            scope = {
                "workspace_id": str(raw_scope.get("workspace_id") or "default"),
                "owner_key": owner_key,
                "issuer": str(raw_scope.get("issuer") or "local"),
                "tenant_id": str(raw_scope.get("tenant_id") or ""),
                "app_instance_id": app_instance_id,
                "environment": str(raw_scope.get("environment") or "local"),
            }
            action = str(body.get("action") or "").strip()
            expected_rev = int(body.get("expected_settings_revision", 0))
            if action == "upsert_binding":
                res = b_store.upsert_personal_binding(
                    scope,
                    expected_revision=expected_rev,
                    scene_key=str(body.get("scene_key") or ""),
                    binding=body.get("binding") if isinstance(body.get("binding"), dict) else {},
                )
            elif action == "remove_binding":
                res = b_store.remove_personal_binding(
                    scope,
                    expected_revision=expected_rev,
                    scene_key=str(body.get("scene_key") or ""),
                    binding_id=str(body.get("binding_id") or ""),
                )
            elif action == "set_preferred":
                res = b_store.set_preferred(
                    scope,
                    expected_revision=expected_rev,
                    preferred=body.get("preferred"),
                    scene_key=body.get("scene_key"),
                )
            elif action == "upsert_extension":
                res = b_store.upsert_extension(
                    scope,
                    expected_revision=expected_rev,
                    scene_key=str(body.get("scene_key") or ""),
                    extension=body.get("extension") if isinstance(body.get("extension"), dict) else {},
                )
            elif action == "remove_extension":
                res = b_store.remove_extension(
                    scope,
                    expected_revision=expected_rev,
                    scene_key=str(body.get("scene_key") or ""),
                    extension_id=str(body.get("extension_id") or ""),
                )
            elif action == "soft_delete_all":
                res = b_store.soft_delete_all(scope, expected_revision=expected_rev)
            else:
                raise WorkbenchError(400, "INVALID_BINDING_ACTION", f"不支持的绑定操作：{action}")
            write_json(200, res)
            return True

    # P6.3/P6.4 isolated extension & read-only delegation routes (/assistants/extensions/*).
    if dispatch_extension_request(
        method=method,
        rest=rest,
        parsed=parsed,
        read_json_body=read_json_body,
        write_json=write_json,
        owner_key=owner_key,
        extension_service=extension_service_override,
    ):
        return True

    # P7.0-P7.3 package codec, staging installer, and Platform C1-C7 distribution routes.
    if dispatch_distribution_request(
        method=method,
        rest=rest,
        parsed=parsed,
        read_json_body=read_json_body,
        write_json=write_json,
        a_store=a_store,
        owner_key=owner_key,
        client=worker_assist_client_override,
        installer=package_installer_override,
        dist_store=distribution_store_override,
    ):
        return True

    # Per-assistant routes: /assistants/{package_key}[/subresource]
    parts = [unquote(seg) for seg in rest.split("/") if seg]
    if not parts or parts[0] in {"packages", "distribution", "extensions", "parts-catalog", "resolve", "bindings"}:
        return False
    package_key = parts[0]
    tail = parts[1:]

    if len(tail) == 0:
        if method == "GET":
            qs = parse_qs(parsed.query)
            target = (qs.get("test_target") or ["local_fixture"])[0].strip() or "local_fixture"
            env_digest = (qs.get("target_env_digest") or [None])[0]
            write_json(
                200,
                build_assistant_detail_payload(
                    a_store,
                    owner_key,
                    package_key,
                    test_target=target,
                    target_env_digest=env_digest,
                ),
            )
            return True
        if method == "DELETE":
            qs = parse_qs(parsed.query)
            raw_ver = (qs.get("expected_edit_version") or [""])[0]
            if not raw_ver.isdigit():
                raise WorkbenchError(400, "MISSING_EDIT_VERSION", "删除助理必须提供 expected_edit_version")
            write_json(200, a_store.delete_assistant(owner_key, package_key, expected_edit_version=int(raw_ver)))
            return True

    if tail == ["draft"] and method == "PUT":
        body = read_json_body()
        draft_body = body.get("draft_body") if isinstance(body.get("draft_body"), dict) else {}
        flow_ops_by_key, page_bound_flow_keys = _resolve_local_flow_metadata(draft_body)
        a_store.save_draft(
            owner_key,
            package_key,
            expected_edit_version=int(body.get("expected_edit_version", 0)),
            draft_body=draft_body,
            local_target_bindings=body.get("local_target_bindings"),
            local_slot_bindings=body.get("local_slot_bindings"),
            flow_ops_by_key=flow_ops_by_key,
            page_bound_flow_keys=page_bound_flow_keys,
        )
        write_json(200, build_assistant_detail_payload(a_store, owner_key, package_key))
        return True

    if tail == ["revisions"] and method == "POST":
        body = read_json_body()
        current_record = a_store.get_workspace_record(owner_key, package_key)
        flow_ops_by_key, page_bound_flow_keys = _resolve_local_flow_metadata(current_record.get("draft_body") or {})
        rev = a_store.freeze_revision(
            owner_key,
            package_key,
            expected_edit_version=int(body.get("expected_edit_version", 0)),
            note=str(body.get("note") or ""),
            flow_ops_by_key=flow_ops_by_key,
            page_bound_flow_keys=page_bound_flow_keys,
        )
        detail = build_assistant_detail_payload(a_store, owner_key, package_key)
        detail["frozen_revision"] = rev
        write_json(201, detail)
        return True

    if tail == ["diff"] and method == "GET":
        qs = parse_qs(parsed.query)
        raw_from = (qs.get("from") or [""])[0]
        raw_to = (qs.get("to") or [""])[0]
        if not raw_from.isdigit() or not raw_to.isdigit():
            raise WorkbenchError(400, "INVALID_REVISION_RANGE", "请提供有效的对比修订号 from 与 to")
        write_json(200, a_store.diff_revisions(owner_key, package_key, int(raw_from), int(raw_to)))
        return True

    if tail == ["rollback"] and method == "POST":
        body = read_json_body()
        a_store.rollback_to_revision(
            owner_key,
            package_key,
            target_revision_no=int(body.get("target_revision_no", 0)),
            expected_edit_version=int(body.get("expected_edit_version", 0)),
        )
        write_json(200, build_assistant_detail_payload(a_store, owner_key, package_key))
        return True

    if tail == ["tests"] and method == "PUT":
        body = read_json_body()
        suite = body.get("suite") if isinstance(body.get("suite"), dict) else body
        a_store.save_test_suite(owner_key, package_key, suite)
        write_json(200, build_assistant_detail_payload(a_store, owner_key, package_key))
        return True

    if tail == ["tests", "run"] and method == "POST":
        body = read_json_body()
        test_target = str(body.get("test_target") or "local_fixture")
        target_env_digest = body.get("target_env_digest")
        rev_no = int(body.get("revision_no", 0))
        if rev_no <= 0:
            rec = a_store.get_workspace_record(owner_key, package_key)
            rev_no = int(rec.get("latest_revision_no") or 0)
            if rev_no <= 0:
                raise WorkbenchError(409, "NO_FROZEN_REVISION", "请先冻结修订后再运行回归测试")
        receipt = run_regression_suite(
            a_store,
            owner_key,
            package_key,
            revision_no=rev_no,
            test_target=test_target,
            target_env_digest=target_env_digest,
        )
        detail = build_assistant_detail_payload(
            a_store,
            owner_key,
            package_key,
            test_target=test_target,
            target_env_digest=target_env_digest,
        )
        detail["latest_run_receipt"] = receipt
        write_json(200, detail)
        return True

    return False
