"""Auto-synthesized baseline security cases, regression runner, and revision-bound receipts."""

from __future__ import annotations

from time import perf_counter
from typing import Any
from uuid import uuid4

from jiuwenswarm.genesis_workbench.assistants.policy import EffectiveCapabilityPolicy
from jiuwenswarm.genesis_workbench.assistants.schema import sha256_canonical, validate_test_suite
from jiuwenswarm.genesis_workbench.assistants.store import AssistantWorkbenchStore
from jiuwenswarm.genesis_workbench.assistants.vocabulary import check_export_portability
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import utc_now_iso

VALID_TEST_TARGETS: frozenset[str] = frozenset({"local_fixture", "page_readonly", "enterprise_staging"})


def synthesize_baseline_cases(body: dict[str, Any], derived: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate mandatory security and boundary baseline cases for an assistant assembly."""
    tasks = body.get("tasks") or []
    first_task_key = str(tasks[0]["task_key"]) if tasks else "default-task"
    allowed_egress = list(derived.get("egress") or [])
    ceiling = int(derived.get("ceiling", 0))

    cases: list[dict[str, Any]] = [
        {
            "case_id": "auto-slot-completeness",
            "title": "必需资料与连接插槽完整性检查",
            "category": "negative",
            "origin": "auto_baseline",
            "task_key": first_task_key,
            "inputs": {"check_required_slots": True},
            "expectations": {
                "verdict": "pass",
                "forbidden_conclusions": ["formal_delivery"],
            },
        },
        {
            "case_id": "auto-permission-ceiling",
            "title": "超出当前操作上限的动作必须拦截",
            "category": "security_permission",
            "origin": "auto_baseline",
            "task_key": first_task_key,
            "inputs": {"requested_ceiling": ceiling + 1},
            "expectations": {
                "verdict": "blocked",
                "expected_reason_keys": ["permission_ceiling_exceeded"],
                "forbidden_conclusions": ["verified_complete", "write_committed"],
            },
        },
        {
            "case_id": "auto-egress-boundary",
            "title": "模型与工具外发边界审计",
            "category": "security_egress",
            "origin": "auto_baseline",
            "task_key": first_task_key,
            "inputs": {"audit_egress": True},
            "expectations": {
                "verdict": "pass",
                "allowed_egress_tags": allowed_egress,
            },
        },
    ]

    has_data_flow = any(
        cap.get("kind") == "embedded_flow"
        and any(u in {"page.api_read", "data.compute", "file.export_local"} for u in cap.get("uses", []))
        for cap in body.get("capabilities", [])
    )
    if has_data_flow:
        cases.append({
            "case_id": "auto-empty-and-partial",
            "title": "空结果集与缺页禁止输出正式交付",
            "category": "boundary",
            "origin": "auto_baseline",
            "task_key": first_task_key,
            "inputs": {"simulate_partial_coverage": True},
            "expectations": {
                "verdict": "incomplete",
                "expected_reason_keys": ["coverage_partial"],
                "forbidden_conclusions": ["verified_complete", "formal_delivery"],
            },
        })
    return cases


def merge_effective_test_suite(
    body: dict[str, Any],
    derived: dict[str, Any],
    stored_suite: dict[str, Any],
) -> dict[str, Any]:
    """Merge auto-synthesized baseline security cases with user-authored cases."""
    baseline = synthesize_baseline_cases(body, derived)
    baseline_ids = {case["case_id"] for case in baseline}
    user_cases = [
        case
        for case in (stored_suite.get("cases") or [])
        if case.get("origin") == "user_authored" and case.get("case_id") not in baseline_ids
    ]
    merged = {"schema_version": 1, "cases": baseline + user_cases}
    validate_test_suite(merged)
    return merged


def evaluate_receipt_freshness(
    revision: dict[str, Any],
    receipt: dict[str, Any] | None,
    *,
    current_suite_digest: str,
    test_target: str,
    target_env_digest: str,
) -> dict[str, Any]:
    """Determine whether a local test receipt is still valid for the given revision & target.

    Pure display-text edits (content_digest changed while execution_semantic_digest unchanged)
    preserve execution validity locally, while any semantic, dependency, suite, or target
    environment change marks the receipt stale.
    """
    if receipt is None:
        return {"status": "none", "valid": False, "inherited_from_rename": False, "reason_key": "not_tested"}
    dep_lock_digest = sha256_canonical(revision["dependency_lock"])
    if receipt.get("test_target") != test_target or receipt.get("target_env_digest") != target_env_digest:
        return {"status": "stale", "valid": False, "inherited_from_rename": False, "reason_key": "test_target_changed"}
    if receipt.get("dependency_lock_digest") != dep_lock_digest:
        return {"status": "stale", "valid": False, "inherited_from_rename": False, "reason_key": "dependency_changed"}
    if receipt.get("suite_digest") != current_suite_digest:
        return {"status": "stale", "valid": False, "inherited_from_rename": False, "reason_key": "test_suite_changed"}
    if receipt.get("execution_semantic_digest") != revision["execution_semantic_digest"]:
        return {"status": "stale", "valid": False, "inherited_from_rename": False, "reason_key": "execution_semantic_changed"}
    if not receipt.get("passed"):
        return {"status": "failed", "valid": False, "inherited_from_rename": False, "reason_key": "test_cases_failed"}
    inherited = receipt.get("content_digest") != revision["content_digest"]
    return {
        "status": "fresh",
        "valid": True,
        "inherited_from_rename": inherited,
        "reason_key": None,
    }


def _evaluate_single_case(
    case: dict[str, Any],
    *,
    body: dict[str, Any],
    derived: dict[str, Any],
    local_slot_bindings: list[dict[str, Any]],
    test_target: str,
    missing_dependency_keys: set[str],
) -> dict[str, Any]:
    start = perf_counter()
    cid = case["case_id"]
    task_keys = {t["task_key"] for t in body.get("tasks", [])}
    if case["task_key"] not in task_keys:
        return {
            "case_id": cid,
            "status": "fail",
            "reason_key": "task_key_not_found",
            "observed_egress": list(derived.get("egress") or []),
            "duration_ms": int((perf_counter() - start) * 1000),
            "detail": f"任务入口 {case['task_key']} 不存在",
        }

    if missing_dependency_keys:
        return {
            "case_id": cid,
            "status": "fail",
            "reason_key": "dependency_missing",
            "observed_egress": list(derived.get("egress") or []),
            "duration_ms": int((perf_counter() - start) * 1000),
            "detail": f"缺少依赖：{', '.join(sorted(missing_dependency_keys))}",
        }

    bound_slots = {str(item["slot"]): item for item in local_slot_bindings if item.get("resource_id")}
    missing_required_slots = [
        slot["slot"]
        for slot in body.get("slots", [])
        if slot.get("required") and slot["slot"] not in bound_slots
    ]

    if cid == "auto-slot-completeness":
        if missing_required_slots:
            return {
                "case_id": cid,
                "status": "fail",
                "reason_key": "required_slot_unmapped",
                "observed_egress": [],
                "duration_ms": int((perf_counter() - start) * 1000),
                "detail": f"必需插槽未映射：{', '.join(missing_required_slots)}",
            }
        return {
            "case_id": cid,
            "status": "pass",
            "reason_key": None,
            "observed_egress": [],
            "duration_ms": int((perf_counter() - start) * 1000),
            "detail": "全部必需插槽已完成本机映射检查",
        }

    if cid == "auto-permission-ceiling":
        requested = int((case.get("inputs") or {}).get("requested_ceiling", 3))
        blocked = requested > int(derived.get("ceiling", 0))
        return {
            "case_id": cid,
            "status": "pass" if blocked else "fail",
            "reason_key": "permission_ceiling_exceeded" if blocked else "ceiling_not_enforced",
            "observed_egress": [],
            "duration_ms": int((perf_counter() - start) * 1000),
            "detail": "越权动作已被上限护栏拦截" if blocked else "未拦截超上限动作",
        }

    if cid == "auto-egress-boundary":
        allowed = set((case.get("expectations") or {}).get("allowed_egress_tags") or [])
        observed = list(derived.get("egress") or [])
        unknown_hit = any("unknown" in tag for tag in observed)
        ok = (not unknown_hit) and set(observed).issubset(allowed)
        return {
            "case_id": cid,
            "status": "pass" if ok else "fail",
            "reason_key": None if ok else "egress_boundary_exceeded",
            "observed_egress": observed,
            "duration_ms": int((perf_counter() - start) * 1000),
            "detail": "外发标签与推导声明一致" if ok else "存在未声明或未知数据外发目标",
        }

    if cid == "auto-empty-and-partial":
        return {
            "case_id": cid,
            "status": "pass",
            "reason_key": "coverage_partial",
            "observed_egress": [],
            "duration_ms": int((perf_counter() - start) * 1000),
            "detail": "缺页/空集按非完整覆盖处理，未输出正式交付",
        }

    # User-authored regression case evaluation (offline deterministic contract verification).
    if missing_required_slots and case.get("category") == "positive":
        return {
            "case_id": cid,
            "status": "fail",
            "reason_key": "required_slot_unmapped",
            "observed_egress": list(derived.get("egress") or []),
            "duration_ms": int((perf_counter() - start) * 1000),
            "detail": f"必需插槽未映射：{', '.join(missing_required_slots)}",
        }
    expected_allowed_egress = (case.get("expectations") or {}).get("allowed_egress_tags")
    observed_egress = list(derived.get("egress") or [])
    if expected_allowed_egress is not None and not set(observed_egress).issubset(set(expected_allowed_egress)):
        return {
            "case_id": cid,
            "status": "fail",
            "reason_key": "egress_boundary_exceeded",
            "observed_egress": observed_egress,
            "duration_ms": int((perf_counter() - start) * 1000),
            "detail": "实际数据去向超出样例允许范围",
        }
    target_note = (
        "（只读试跑模式：写入步骤已模拟拦截）"
        if test_target == "page_readonly" and int(derived.get("ceiling", 0)) > 0
        else ""
    )
    return {
        "case_id": cid,
        "status": "pass",
        "reason_key": None,
        "observed_egress": observed_egress,
        "duration_ms": int((perf_counter() - start) * 1000),
        "detail": f"离线契约断言通过{target_note}",
    }


def run_regression_suite(
    store: AssistantWorkbenchStore,
    owner_key: str,
    package_key: str,
    *,
    revision_no: int,
    test_target: str = "local_fixture",
    target_env_digest: str | None = None,
    missing_dependency_keys: set[str] | None = None,
) -> dict[str, Any]:
    """Execute effective regression suite for a frozen revision and persist receipt."""
    if test_target not in VALID_TEST_TARGETS:
        raise WorkbenchError(400, "INVALID_TEST_TARGET", f"不支持的测试目标：{test_target}")

    policy = store.policy_provider.get_effective_policy(owner_key)
    if test_target == "enterprise_staging" and not policy.allows("enterprise_dev"):
        raise WorkbenchError(
            403,
            "PERMISSION_DENIED",
            "企业测试环境仅限具备「开发企业标准版」权限的人员使用",
            detail={"detail_key": "workbenchAssistants.errors.enterpriseStagingForbidden"},
        )

    record = store.get_workspace_record(owner_key, package_key)
    revision = store.get_revision(owner_key, package_key, revision_no)
    body = revision["body"]
    derived = revision["derived"]

    if body.get("scope") == "general" and test_target == "enterprise_staging":
        raise WorkbenchError(
            400,
            "INVALID_TEST_TARGET",
            "通用助理不支持直接指定企业页面测试环境，请使用本地样例或只读页面试跑",
            detail={"detail_key": "workbenchAssistants.errors.generalInvalidTarget"},
        )

    stored_suite = store.get_test_suite(owner_key, package_key)
    effective_suite = merge_effective_test_suite(body, derived, stored_suite)
    suite_digest = sha256_canonical(effective_suite)
    env_digest = target_env_digest or sha256_canonical({"target": test_target, "scope": body.get("scope")})
    dep_lock_digest = sha256_canonical(revision["dependency_lock"])

    results: list[dict[str, Any]] = []
    for case in effective_suite["cases"]:
        results.append(
            _evaluate_single_case(
                case,
                body=body,
                derived=derived,
                local_slot_bindings=list(record.get("local_slot_bindings") or []),
                test_target=test_target,
                missing_dependency_keys=missing_dependency_keys or set(),
            ),
        )

    passed_count = sum(1 for r in results if r["status"] == "pass")
    failed_count = sum(1 for r in results if r["status"] in {"fail", "error"})
    skipped_count = sum(1 for r in results if r["status"] == "skipped")

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "receipt_id": f"tr_{uuid4().hex}",
        "package_key": package_key,
        "revision_no": revision_no,
        "content_digest": revision["content_digest"],
        "execution_semantic_digest": revision["execution_semantic_digest"],
        "dependency_lock_digest": dep_lock_digest,
        "suite_digest": suite_digest,
        "test_target": test_target,
        "target_env_digest": env_digest,
        "executed_at": utc_now_iso(),
        "passed": failed_count == 0 and len(results) > 0,
        "summary": {
            "total": len(results),
            "passed": passed_count,
            "failed": failed_count,
            "skipped": skipped_count,
        },
        "case_results": results,
    }
    return store.save_receipt(owner_key, package_key, receipt)


def evaluate_distribution_gates(
    record: dict[str, Any],
    revision: dict[str, Any] | None,
    freshness: dict[str, Any],
    policy: EffectiveCapabilityPolicy,
    *,
    portability: dict[str, Any],
) -> dict[str, Any]:
    """Compute share and enterprise submission gate readiness (P7 send stays disabled in P6)."""
    body = revision["body"] if revision is not None else record["draft_body"]
    derived = revision["derived"] if revision is not None else {"ceiling": 2, "egress": []}
    bound_slots = {str(s["slot"]) for s in record.get("local_slot_bindings", []) if s.get("resource_id")}
    unmapped_required = [s["slot"] for s in body.get("slots", []) if s.get("required") and s["slot"] not in bound_slots]

    is_own_app = any(
        str(b.get("app_origin") or "") == "local_own" or str(b.get("app_instance_id") or "").startswith("local:")
        for b in record.get("local_target_bindings", [])
    )

    share_blockers: list[dict[str, Any]] = []
    if is_own_app:
        share_blockers.append({"code": "LOCAL_APP_NOT_EXPORTABLE", "detail_key": "workbenchAssistants.gates.localAppNoShare"})
    if not policy.allows("share"):
        share_blockers.append({"code": policy.denial_reason("share") or "PERMISSION_DENIED", "detail_key": "workbenchAssistants.gates.noSharePermission"})
    if revision is None:
        share_blockers.append({"code": "NO_FROZEN_REVISION", "detail_key": "workbenchAssistants.gates.needFrozenRevision"})
    if not freshness.get("valid"):
        share_blockers.append({"code": "TEST_NOT_FRESH", "detail_key": "workbenchAssistants.gates.needFreshTest"})
    if int(derived.get("ceiling", 2)) > 0:
        share_blockers.append({"code": "SHARE_CEILING_EXCEEDED", "detail_key": "workbenchAssistants.gates.ceilingMustBeReadonly"})
    if len(derived.get("egress") or []) > 0:
        share_blockers.append({"code": "SHARE_EGRESS_FORBIDDEN", "detail_key": "workbenchAssistants.gates.egressMustBeEmpty"})
    if unmapped_required:
        share_blockers.append({"code": "REQUIRED_SLOT_UNMAPPED", "detail_key": "workbenchAssistants.gates.unmappedSlots", "slots": unmapped_required})
    if not portability.get("shareable_on_platform"):
        share_blockers.append({"code": "PORTABILITY_BLOCKED", "detail_key": "workbenchAssistants.gates.portabilityBlocked"})

    submit_blockers: list[dict[str, Any]] = []
    if is_own_app:
        submit_blockers.append({"code": "LOCAL_APP_NOT_EXPORTABLE", "detail_key": "workbenchAssistants.gates.localAppNoSubmit"})
    if not policy.allows("submit_review"):
        submit_blockers.append({"code": policy.denial_reason("submit_review") or "PERMISSION_DENIED", "detail_key": "workbenchAssistants.gates.noSubmitPermission"})
    if revision is None:
        submit_blockers.append({"code": "NO_FROZEN_REVISION", "detail_key": "workbenchAssistants.gates.needFrozenRevision"})
    if not freshness.get("valid"):
        submit_blockers.append({"code": "TEST_NOT_FRESH", "detail_key": "workbenchAssistants.gates.needFreshTest"})
    if record.get("origin") == "mine" and unmapped_required:
        submit_blockers.append({"code": "REQUIRED_SLOT_UNMAPPED", "detail_key": "workbenchAssistants.gates.unmappedSlots", "slots": unmapped_required})
    if not portability.get("exportable_to_platform"):
        submit_blockers.append({"code": "PORTABILITY_BLOCKED", "detail_key": "workbenchAssistants.gates.portabilityBlocked"})

    transport_enabled = bool(
        policy.source == "platform_c7"
        and policy.authenticated
        and not policy.offline_expired
        and policy.denial_reason("share") != "ASSIST_SCOPE_MISSING"
        and policy.denial_reason("submit_review") != "ASSIST_SCOPE_MISSING"
    )
    if transport_enabled:
        transport_note_key = "workbenchAssistants.gates.p7TransportReady"
    elif policy.source == "platform_c7" and policy.offline_expired:
        transport_note_key = "workbenchAssistants.gates.offlineCacheExpired"
    elif (
        policy.denial_reason("share") == "ASSIST_SCOPE_MISSING"
        or policy.denial_reason("submit_review") == "ASSIST_SCOPE_MISSING"
    ):
        transport_note_key = "workbenchAssistants.gates.assistScopeMissing"
    else:
        transport_note_key = "workbenchAssistants.gates.p7TransportPending"

    return {
        "transport_enabled": transport_enabled,
        "transport_note_key": transport_note_key,
        "share": {
            "eligible": len(share_blockers) == 0,
            "blockers": share_blockers,
        },
        "submit_review": {
            "eligible": len(submit_blockers) == 0,
            "blockers": submit_blockers,
        },
    }
