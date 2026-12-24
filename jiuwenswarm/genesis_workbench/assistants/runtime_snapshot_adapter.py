"""P6.2b runtime bridge adapters: strict allowed_set filtering & real SourceRunSnapshot provider.

Keeps P6.2b runtime wiring modular and isolated from monolithic runtime_bridge.py:
- ``apply_resolved_assistant_constraints`` guarantees explicit empty skill/MCP/tool sets stay
  empty (``[]``) and are NEVER coerced to ``None`` (unrestricted global discovery).
- ``WorkbenchExecutionSnapshotProvider`` bridges P6.3 ``ExtensionRuntimeService`` directly to
  persisted Workbench runtime runs (with tombstone deletion detection and fallback to the
  explicit file-backed snapshot registry).
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from typing import Any

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.agents import WorkbenchAgentOption
from jiuwenswarm.genesis_workbench.assistants.extension_runtime import (
    ExtensionPolicySwitches,
    FileBackedSourceRunRegistry,
    SourceRunSnapshot,
)
from jiuwenswarm.genesis_workbench.assistants.projection_contracts import (
    STATUS_COUNTS_CONTRACT_ID,
    VERIFIED_SUMMARY_TABLE_CONTRACT_ID,
)
from jiuwenswarm.genesis_workbench.assistants.schema import sha256_canonical
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.history_store import _read_binding, _sessions_root


def apply_resolved_assistant_constraints(
    agent: WorkbenchAgentOption,
    *,
    allowed_skills: list[str] | None = None,
    allowed_mcps: list[str] | None = None,
    allowed_tools: list[str] | None = None,
    allowed_knowledge_bases: list[str] | None = None,
) -> WorkbenchAgentOption:
    """Narrow a WorkbenchAgentOption strictly to resolved allowed capabilities (P6-09 / T20).

    Critical security invariant: an explicit empty collection ``[]`` means ZERO capabilities
    permitted — it is NEVER converted into ``None`` (unrestricted).
    """
    next_skills = list(agent.skills or [])
    if allowed_skills is not None:
        allowed_skill_set = {str(s).strip() for s in allowed_skills if str(s).strip()}
        next_skills = [s for s in next_skills if s in allowed_skill_set]

    next_mcps = list(agent.mcps or [])
    if allowed_mcps is not None:
        allowed_mcp_set = {str(m).strip() for m in allowed_mcps if str(m).strip()}
        next_mcps = [m for m in next_mcps if m in allowed_mcp_set]

    next_tools = list(agent.tool_allowlist or [])
    if allowed_tools is not None:
        allowed_tool_set = {str(t).strip() for t in allowed_tools if str(t).strip()}
        next_tools = [t for t in next_tools if t in allowed_tool_set]

    next_kbs = list(agent.knowledge_bases or [])
    if allowed_knowledge_bases is not None:
        allowed_kb_set = {str(k).strip() for k in allowed_knowledge_bases if str(k).strip()}
        next_kbs = [k for k in next_kbs if k in allowed_kb_set]

    return replace(
        agent,
        skills=next_skills,
        mcps=next_mcps,
        tool_allowlist=next_tools,
        knowledge_bases=next_kbs,
        dynamic_app_skills=False if allowed_skills is not None else agent.dynamic_app_skills,
    )


def _synthesize_projections_from_run_record(run_record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build whitelisted aggregate projection sources from a verified RunStateStore record."""
    projections: dict[str, dict[str, Any]] = {}
    quality = run_record.get("quality") if isinstance(run_record.get("quality"), dict) else {}
    scope = str(
        run_record.get("scope_summary")
        or quality.get("scope_summary")
        or f"任务 {run_record.get('task_id') or run_record.get('run_id') or 'run'} 已核验范围"
    ).strip()

    explicit_projections = run_record.get("projection_sources")
    if isinstance(explicit_projections, dict):
        for cid in (STATUS_COUNTS_CONTRACT_ID, VERIFIED_SUMMARY_TABLE_CONTRACT_ID):
            if isinstance(explicit_projections.get(cid), dict):
                projections[cid] = explicit_projections[cid]

    if STATUS_COUNTS_CONTRACT_ID not in projections:
        raw_total = quality.get("distinct_keys")
        if raw_total is None:
            raw_total = quality.get("captured_rows")
        if raw_total is None:
            raw_total = quality.get("reported_total")
        if raw_total is None:
            raw_total = run_record.get("observed_rows")
        if isinstance(raw_total, int) and not isinstance(raw_total, bool) and raw_total >= 0:
            dims = run_record.get("summary_dimensions")
            projections[STATUS_COUNTS_CONTRACT_ID] = {
                "scope_summary": scope,
                "total_count": raw_total,
                "metric_unit": str(run_record.get("metric_unit") or "条"),
                "dimensions": dims if isinstance(dims, list) else [],
            }

    if VERIFIED_SUMMARY_TABLE_CONTRACT_ID not in projections:
        table = run_record.get("summary_table")
        if isinstance(table, dict) and isinstance(table.get("columns"), list) and isinstance(table.get("rows"), list):
            checks = run_record.get("checks_summary") if isinstance(run_record.get("checks_summary"), dict) else {}
            projections[VERIFIED_SUMMARY_TABLE_CONTRACT_ID] = {
                "title": str(table.get("title") or scope[:80]),
                "columns": table["columns"],
                "rows": table["rows"],
                "scope_summary": scope,
                "checks_summary": {
                    "passed": int(checks.get("passed", 1)),
                    "total": int(checks.get("total", 1)),
                    "summary": str(checks.get("summary") or "主运行核验通过"),
                },
            }

    return projections


class WorkbenchExecutionSnapshotProvider:
    """Bridges P6.3 ExtensionRuntimeService to real persisted Workbench sessions & RunStateStore.

    Lookup order:
    1. Real persisted session under ``history_store._sessions_root(sessions_base_dir)``;
    2. Fallback to ``FileBackedSourceRunRegistry`` for explicit snapshots or synthetic tests.
    """

    def __init__(
        self,
        *,
        sessions_base_dir: Path | None = None,
        workspace_root: Path | None = None,
        fallback_registry: FileBackedSourceRunRegistry | None = None,
        policy_switches_resolver: Any = None,
    ) -> None:
        self._sessions_base_dir = sessions_base_dir
        self._fallback = (
            fallback_registry
            if fallback_registry is not None
            else FileBackedSourceRunRegistry(workspace_root=workspace_root)
        )
        self._policy_switches_resolver = policy_switches_resolver

    def get_snapshot(
        self,
        *,
        workspace_id: str,
        owner_key: str,
        source_session_id: str,
        source_run_id: str,
    ) -> SourceRunSnapshot | None:
        # 1. Inspect real persisted Workbench session directory & tombstone first.
        safe_session = (
            bool(source_session_id)
            and "/" not in source_session_id
            and "\\" not in source_session_id
            and ".." not in source_session_id
        )
        sessions_root = _sessions_root(self._sessions_base_dir)
        session_dir = (sessions_root / source_session_id) if safe_session else None
        if session_dir is not None and session_dir.parent != sessions_root:
            safe_session = False
            session_dir = None

        tombstone = (
            sessions_root / ".leases" / f"{source_session_id}.binding.deleted"
            if safe_session
            else None
        )

        if tombstone is not None and tombstone.exists():
            # Session was deleted -> preserve original owner from tombstone to avoid cross-user oracle.
            tombstone_owner: str | None = None
            try:
                raw_tombstone = json.loads(tombstone.read_text(encoding="utf-8"))
                if isinstance(raw_tombstone, dict) and isinstance(raw_tombstone.get("owner"), str):
                    candidate = raw_tombstone["owner"].strip()
                    if candidate:
                        tombstone_owner = candidate
            except (OSError, ValueError, TypeError):
                tombstone_owner = None
            fallback_snap = self._fallback.get_snapshot(
                workspace_id=workspace_id,
                owner_key=owner_key,
                source_session_id=source_session_id,
                source_run_id=source_run_id,
            )
            effective_owner = (
                tombstone_owner
                or (fallback_snap.owner_key if fallback_snap is not None else owner_key)
            )
            return SourceRunSnapshot(
                workspace_id=workspace_id,
                owner_key=effective_owner,
                source_session_id=source_session_id,
                source_run_id=source_run_id,
                source_state_version=(fallback_snap.source_state_version + 1) if fallback_snap is not None else 1,
                source_run_digest=fallback_snap.source_run_digest if fallback_snap is not None else "",
                status="completed",
                verification="pass",
                deleted=True,
            )

        if session_dir is not None and session_dir.is_dir():
            binding = _read_binding(session_dir)
            if binding is not None:
                run_store = RunStateStore(session_dir / "runtime_runs")
                raw_run: dict[str, Any] | None = None
                try:
                    raw_run = run_store.get_state(source_run_id)
                except WorkbenchError as exc:
                    if exc.code == "RUN_NOT_FOUND":
                        raw_run = None
                    elif exc.code == "WORKBENCH_EVIDENCE_CHANGED":
                        # Tampered workflow checkpoint must never project as verified.
                        return SourceRunSnapshot(
                            workspace_id=workspace_id,
                            owner_key=str(binding["owner"]),
                            source_session_id=source_session_id,
                            source_run_id=source_run_id,
                            source_state_version=1,
                            source_run_digest="",
                            status="failed",
                            verification="fail",
                            deleted=False,
                        )
                    else:
                        raw_run = None
                if isinstance(raw_run, dict):
                    quality = raw_run.get("quality") if isinstance(raw_run.get("quality"), dict) else {}
                    raw_verification = str(
                        quality.get("verification")
                        or raw_run.get("verification")
                        or "unknown"
                    ).strip().lower()
                    verification = "pass" if raw_verification in {"pass", "verified"} else raw_verification
                    status = str(raw_run.get("status") or "unknown").strip().lower()
                    state_version = int(raw_run.get("state_version") or 1)
                    projections = _synthesize_projections_from_run_record(raw_run)
                    switches = (
                        self._policy_switches_resolver(binding)
                        if callable(self._policy_switches_resolver)
                        else ExtensionPolicySwitches()
                    )
                    return SourceRunSnapshot(
                        workspace_id=workspace_id,
                        owner_key=str(binding["owner"]),
                        source_session_id=source_session_id,
                        source_run_id=source_run_id,
                        source_state_version=state_version,
                        source_run_digest=sha256_canonical({
                            "run_id": source_run_id,
                            "state_version": state_version,
                            "status": status,
                            "verification": verification,
                            "projections": projections,
                        }),
                        status=status,
                        verification=verification,
                        deleted=False,
                        policy_switches=switches,
                        projection_sources=projections,
                    )

        # 2. Fallback to explicit FileBackedSourceRunRegistry.
        return self._fallback.get_snapshot(
            workspace_id=workspace_id,
            owner_key=owner_key,
            source_session_id=source_session_id,
            source_run_id=source_run_id,
        )
