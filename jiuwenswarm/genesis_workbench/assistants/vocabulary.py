"""Single capability vocabulary, zero-trust risk derivation, and portability preflight."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re
from typing import Any

from jiuwenswarm.genesis_workbench.assistants.schema import (
    VOCABULARY_FILE,
    load_json_resource,
    sha256_canonical,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._-]{20,}", re.IGNORECASE)),
    ("api_secret_key", re.compile(r"\b(?:sk|pk)_(?:live|test)_[A-Za-z0-9]{16,}\b|\bsk-[A-Za-z0-9]{20,}\b")),
    ("windows_abs_path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\(?:Users|Windows|Program Files|Work)\\[^\s\"']+")),
    ("posix_home_path", re.compile(r"(?<![A-Za-z0-9])/(?:Users|home)/[A-Za-z0-9._-]+/[^\s\"']+")),
)


@dataclass(frozen=True)
class CapabilityIndex:
    """Indexed lookup tables compiled from capability-vocabulary.json."""

    vocab_version: str
    vocab_digest: str
    unknown_ceiling: int
    unknown_egress: str
    by_id: dict[str, dict[str, Any]]
    builtin_to_id: dict[str, str]
    flow_v2_to_id: dict[str, str]
    legacy_flow_to_id: dict[str, str]
    model_zones: dict[str, dict[str, Any]]


@lru_cache(maxsize=2)
def get_capability_index() -> CapabilityIndex:
    """Build and cache the default WorkPal capability vocabulary index."""
    return build_capability_index(load_json_resource(VOCABULARY_FILE))


def build_capability_index(vocab: dict[str, Any]) -> CapabilityIndex:
    """Compile a capability vocabulary dict into lookup indexes."""
    by_id: dict[str, dict[str, Any]] = {}
    builtin_to_id: dict[str, str] = {}
    flow_v2_to_id: dict[str, str] = {}
    legacy_flow_to_id: dict[str, str] = {}
    for entry in vocab.get("capabilities", []):
        cid = str(entry["id"])
        by_id[cid] = entry
        maps = entry.get("maps") or {}
        for tool in maps.get("builtin_tools", []):
            builtin_to_id[str(tool)] = cid
        for op in maps.get("flow_ops_v2", []):
            flow_v2_to_id[str(op)] = cid
        for op in maps.get("legacy_flow_ops", []):
            legacy_flow_to_id[str(op)] = cid
    return CapabilityIndex(
        vocab_version=str(vocab.get("vocab_version") or "1.0"),
        vocab_digest=sha256_canonical(vocab),
        unknown_ceiling=int(vocab.get("unknown_ceiling", 2)),
        unknown_egress=str(vocab.get("unknown_egress") or "unknown_destination"),
        by_id=by_id,
        builtin_to_id=builtin_to_id,
        flow_v2_to_id=flow_v2_to_id,
        legacy_flow_to_id=legacy_flow_to_id,
        model_zones=dict(vocab.get("model_egress_zones") or {}),
    )


def map_flow_ops_to_uses(
    ops: list[str],
    *,
    index: CapabilityIndex | None = None,
) -> tuple[list[str], list[str]]:
    """Map Definition v2 step ops into sorted unique capability IDs plus any unknown ops."""
    idx = index if index is not None else get_capability_index()
    mapped: set[str] = set()
    unknown: list[str] = []
    for op in ops:
        cap_id = idx.flow_v2_to_id.get(op) or idx.legacy_flow_to_id.get(op)
        if cap_id:
            mapped.add(cap_id)
        else:
            unknown.append(op)
    return sorted(mapped), sorted(set(unknown))


def derive_risk_and_requirements(
    body: dict[str, Any],
    *,
    flow_ops_by_key: dict[str, list[str]] | None = None,
    resolved_model_zone: str | None = None,
    index: CapabilityIndex | None = None,
    verify_declared_uses: bool = True,
) -> dict[str, Any]:
    """Deterministically derive ceiling, egress, model_zone, and host capability requirements.

    Client-supplied declarations are never trusted; unknown tools, ops, or model zones
    conservatively escalate to unknown_ceiling and unknown_destination.
    """
    idx = index if index is not None else get_capability_index()
    ceiling = 0
    egress: set[str] = set()
    needs: set[str] = set()

    # 1. Model egress zone: explicit resolved runtime zone takes precedence; fallback to body policy.
    declared_zone = str(((body.get("expert") or {}).get("model_policy") or {}).get("max_egress_zone") or "unknown").lower()
    effective_zone = (resolved_model_zone or declared_zone).strip().lower()
    if effective_zone not in idx.model_zones:
        effective_zone = "unknown"
    zone_rule = idx.model_zones.get(effective_zone)
    if zone_rule is None:
        ceiling = max(ceiling, idx.unknown_ceiling)
        egress.add(f"model:{idx.unknown_egress}")
    else:
        ceiling = max(ceiling, int(zone_rule.get("ceiling", 0)))
        for tag in zone_rule.get("egress_tags", []):
            egress.add(str(tag))

    def apply_cap_id(cap_id: str) -> None:
        nonlocal ceiling
        entry = idx.by_id.get(cap_id)
        if entry is None:
            ceiling = max(ceiling, idx.unknown_ceiling)
            egress.add(idx.unknown_egress)
            return
        ceiling = max(ceiling, int(entry.get("ceiling", idx.unknown_ceiling)))
        if entry.get("egress"):
            egress.add(cap_id)
        for need in entry.get("needs", []):
            needs.add(str(need))

    # 2. Traverse all declared capabilities in the assembly body.
    for cap in body.get("capabilities", []):
        kind = cap.get("kind")
        if kind == "builtin_tool":
            tool_id = str(cap.get("id") or "")
            cap_id = idx.builtin_to_id.get(tool_id)
            if cap_id is None:
                ceiling = max(ceiling, idx.unknown_ceiling)
                egress.add(idx.unknown_egress)
            else:
                apply_cap_id(cap_id)
        elif kind == "mcp_tool":
            apply_cap_id("connector.call")
        elif kind == "embedded_flow":
            declared_uses = sorted(set(str(u) for u in cap.get("uses", [])))
            if flow_ops_by_key is not None and cap["key"] in flow_ops_by_key:
                actual_uses, unknown_ops = map_flow_ops_to_uses(flow_ops_by_key[cap["key"]], index=idx)
                if unknown_ops:
                    ceiling = max(ceiling, idx.unknown_ceiling)
                    egress.add(idx.unknown_egress)
                elif verify_declared_uses and actual_uses != declared_uses:
                    raise WorkbenchError(
                        422,
                        "ASSISTANT_CAPABILITY_MISMATCH",
                        f"流程能力「{cap['key']}」声明的 uses 与实际步骤推导不一致",
                        detail={
                            "detail_key": "workbenchAssistants.errors.capabilityUsesMismatch",
                            "key": cap["key"],
                            "declared": declared_uses,
                            "derived": actual_uses,
                        },
                    )
                for cap_id in actual_uses:
                    apply_cap_id(cap_id)
            else:
                for cap_id in declared_uses:
                    apply_cap_id(cap_id)
        elif kind in {"embedded_skill", "org_skill"}:
            # Pure instructional skills do not directly elevate ceiling;
            # any executable tools or flows they reference are declared explicitly.
            continue
        else:
            ceiling = max(ceiling, idx.unknown_ceiling)
            egress.add(idx.unknown_egress)

    return {
        "ceiling": ceiling,
        "egress": sorted(egress),
        "model_zone": effective_zone,
        "requires_capabilities": sorted(needs),
        "vocab_version": idx.vocab_version,
    }


def scan_sensitive_content(payload: Any, *, prefix: str = "$") -> list[dict[str, str]]:
    """Scan nested JSON structures for leaked credentials or local absolute file paths."""
    findings: list[dict[str, str]] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, str):
            for kind, pattern in _SENSITIVE_PATTERNS:
                if pattern.search(node):
                    findings.append({"kind": kind, "path": path})
        elif isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                walk(item, f"{path}[{idx}]")

    walk(payload, prefix)
    return findings


def check_export_portability(
    body: dict[str, Any],
    derived: dict[str, Any],
    *,
    local_target_bindings: list[dict[str, Any]] | None = None,
    index: CapabilityIndex | None = None,
) -> dict[str, Any]:
    """Evaluate whether an assistant body can be losslessly exported to Platform manifest v1.0."""
    idx = index if index is not None else get_capability_index()
    issues: list[dict[str, Any]] = []

    # 1. Self-added local applications cannot be shared or submitted to Platform.
    for binding in local_target_bindings or []:
        app_origin = str(binding.get("app_origin") or "")
        instance_id = str(binding.get("app_instance_id") or "")
        if app_origin == "local_own" or instance_id.startswith("local:"):
            issues.append({
                "code": "LOCAL_APP_NOT_EXPORTABLE",
                "severity": "blocking",
                "detail_key": "workbenchAssistants.portability.localAppNotExportable",
                "app_key": binding.get("app_key"),
            })

    # 2. Check Platform manifest v1.0 input_schema scalar portability gaps.
    for task in body.get("tasks", []):
        props = (task.get("input_schema") or {}).get("properties") or {}
        for field_name, spec in props.items():
            ftype = spec.get("type")
            if ftype in {"date_range", "decimal"}:
                issues.append({
                    "code": "PORTABILITY_SCHEMA_GAP",
                    "severity": "blocking",
                    "detail_key": "workbenchAssistants.portability.inputTypeUnsupported",
                    "task_key": task["task_key"],
                    "field": field_name,
                    "field_type": ftype,
                })

    # 3. Check unsynced WorkPal vocabulary items (e.g. page.read_query, data.compute).
    for cap in body.get("capabilities", []):
        if cap.get("kind") != "embedded_flow":
            continue
        for cap_id in cap.get("uses", []):
            entry = idx.by_id.get(cap_id)
            if entry is None:
                issues.append({
                    "code": "UNKNOWN_CAPABILITY",
                    "severity": "blocking",
                    "detail_key": "workbenchAssistants.portability.unknownCapability",
                    "capability_id": cap_id,
                })
            elif not entry.get("platform_synced", False):
                issues.append({
                    "code": "VOCAB_UNSYNCED_WITH_PLATFORM",
                    "severity": "warning",
                    "detail_key": "workbenchAssistants.portability.vocabUnsynced",
                    "capability_id": cap_id,
                })

    # 4. Scan for leaked credentials or local paths.
    for finding in scan_sensitive_content(body):
        issues.append({
            "code": "SENSITIVE_CONTENT_DETECTED",
            "severity": "blocking",
            "detail_key": "workbenchAssistants.portability.sensitiveContent",
            "kind": finding["kind"],
            "path": finding["path"],
        })

    has_blocking = any(item["severity"] == "blocking" for item in issues)
    has_unsynced_vocab = any(item["code"] == "VOCAB_UNSYNCED_WITH_PLATFORM" for item in issues)
    return {
        "exportable_to_platform": not has_blocking,
        "shareable_on_platform": (
            not has_blocking
            and not has_unsynced_vocab
            and int(derived.get("ceiling", 2)) == 0
            and len(derived.get("egress") or []) == 0
        ),
        "issues": issues,
    }
