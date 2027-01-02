"""Select delivery evidence without changing the original turn or rewriting dependency edges."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
import json

from .collection_state import CollectionState, dependency_order
from .datasets import is_clean_observed_aggregation, is_clean_observed_sql_query
from .verification import TurnEvidence


@dataclass(frozen=True)
class DeliverySelection:
    """A missing goal blocks completion, but its replacement may still be calculated."""

    sources: dict
    results: dict
    stale: frozenset[str] = frozenset()
    missing: bool = False
    joint_sql: frozenset[str] | None = None

    @property
    def incomplete(self) -> bool:
        return self.missing or self.joint_sql is not None and not self.joint_sql

    def includes_joint_query(self, ids: list[str]) -> bool:
        return self.joint_sql is None or bool(ids) and self.joint_sql.issuperset(ids)

    def accepts(self, ids: list[str]) -> bool:
        return all(isinstance(key, str) and (key in self.sources or key in self.results) for key in ids)

    def for_verification(self, evidence: TurnEvidence) -> TurnEvidence:
        """Only the verifier's private scratch space may be mutated after the turn is sealed."""
        return replace(
            evidence, sources=dict(self.sources), results=dict(self.results), checked_datasets={},
            field_labels={} if self.stale else evidence.field_labels,
        )


def _definition(meta: dict, parents: list[str], nodes: dict, roles: dict[str, int]) -> str | None:
    """Normalize only proven input roles. Values and display names cannot establish equivalence."""
    proof = meta.get("derivation")
    if not isinstance(proof, dict) or proof.get("status") not in ("verified", "unverified"):
        return None
    digests = [nodes[key].get("records_sha256") for key in parents]
    definition = proof.get("definition")
    if (not isinstance(definition, dict) or not definition or not all(digests)
            or proof.get("input_digests") != digests or not meta.get("records_sha256")):
        return None
    if meta["source_kind"] == "sql_query":
        tables = definition.get("tables")
        if (not isinstance(tables, dict) or not isinstance(definition.get("sql"), str)
                or not definition["sql"].strip() or not all(isinstance(key, str) for key in tables.values())
                or list(dict.fromkeys(tables.values())) != parents):
            return None
        definition = {**definition, "tables": {alias: roles[key] for alias, key in tables.items()}}
    return json.dumps([
        proof.get("version"), definition, proof.get("grain"), proof.get("input_unit"), proof.get("measure_unit"),
        meta.get("join_fields"), meta.get("cardinality"),
    ], sort_keys=True, allow_nan=False, separators=(",", ":"))


def _recovered(
    evidence: TurnEvidence,
    state: CollectionState,
    order: list[str],
    terminal: set[str],
    calculated: set[str],
    issues: dict[str, str],
) -> DeliverySelection | None:
    nodes = evidence.sources | evidence.results
    replacements = {task.predecessor: task.successor for task in state.order if task.successor}
    stale = set(state.excluded)
    roles: dict[str, int] = {}
    # Only the substituted branch may match a new ID. Shared, unaffected inputs keep their identity.
    changed = set(replacements) | set(replacements.values())
    signatures: dict[tuple, int] = {}
    positions: dict[str, int] = {}
    for i, task in enumerate(evidence.planned_inputs):
        for key in [task.successor] if task.successor else task.ids:
            if key in positions:
                return None
            positions[key] = 1 << i
    coverage: dict[str, int] = {}
    joint: set[str] = set()
    for key in order:
        meta = nodes[key]
        parents = meta.get("input_dataset_ids") or []
        mask = positions.get(key, 0)
        for parent in parents:
            mask |= coverage[parent]
            if parent in stale:
                stale.add(key)
            if parent in changed:
                changed.add(key)
        coverage[key] = mask
        kind = meta["source_kind"]
        if key in evidence.sources:
            if kind in ("sql_query", "aggregation", "reconciliation"):
                return None
            # A combined table is never an interchangeable replacement for a raw capture.
            token = ("source", replacements.get(key, key))
        else:
            if kind not in ("sql_query", "aggregation", "reconciliation"):
                return None
            definition = _definition(meta, parents, nodes, roles)
            if definition is None:
                return None
            token = (kind, tuple(roles[p] for p in parents), definition) if key in changed else ("fixed", key)
            if kind == "sql_query" and key not in stale and mask == (1 << len(evidence.planned_inputs)) - 1:
                joint.add(key)
            elif key not in stale and any(p in joint for p in parents):
                joint.add(key)
        roles[key] = signatures.setdefault(token, len(signatures))

    sources = {k: v for k, v in evidence.sources.items() if k not in stale}
    results = {k: v for k, v in evidence.results.items() if k not in stale}
    targets = (terminal | issues.keys()) & stale
    required = Counter(roles[key] for key in targets if key in roles)
    matched = Counter()
    for key in calculated.intersection(results):
        if roles[key] not in required:
            continue
        meta = results[key]
        if (meta["derivation"]["status"] == "verified"
                or not evidence.contract and (
                    is_clean_observed_aggregation(meta, sources, results)
                    or is_clean_observed_sql_query(meta, sources, results)
                )):
            matched[roles[key]] += 1
    missing = (sum(required.values()) != len(targets)
               or any(count != 1 or matched[token] != 1 for token, count in required.items())
               or any(code != "CALCULATION_UNVERIFIED" or key not in evidence.results
                      for key, code in issues.items()))
    intent = evidence.intent
    need_joint = intent and intent.route == "multi_source" and not intent.fill_target
    if need_joint and not evidence.covers_tabs(intent.tab_plans):
        return None
    return DeliverySelection(sources, results, frozenset(stale), missing, frozenset(joint) if need_joint else None)


def select_delivery(
    evidence: TurnEvidence,
    state: CollectionState,
    terminal: set[str],
    calculated: set[str],
    issues: dict[str, str],
    *,
    allow_recompute: bool,
) -> DeliverySelection | None:
    """Check the full graph before excluding any branch, including already published dependencies."""
    if state.blocked:
        return None
    if evidence.intent and evidence.intent.route == "multi_source" and evidence.planned_inputs and not (
        evidence.covers_tabs(evidence.intent.tab_plans)
    ):
        return None
    order = dependency_order(evidence.sources, evidence.results)
    if order is None:
        return None
    view = DeliverySelection(evidence.sources, evidence.results)
    if state.excluded:
        try:
            view = _recovered(evidence, state, order, terminal, calculated, issues)
        except (TypeError, ValueError, RecursionError):
            return None
        if view is None or not allow_recompute and (view.stale - state.excluded):
            return None
    required = evidence.charts | evidence.embedded | evidence.reconciled_sources.keys()
    for ids in evidence.outputs.values():
        required.update(ids)
    for task in state.order:
        required.update([task.successor] if task.successor else task.ids)
    outputs: dict[str, set[str]] = {}
    embedded = set()
    references = set()
    for item in evidence.deliveries:
        ids = item["dataset_ids"]
        if item["ref"] in references or not set(item["embedded"]).issubset(ids):
            return None
        references.add(item["ref"])
        outputs.setdefault(item["format"], set()).update(ids)
        embedded.update(item["embedded"])
        if view.stale and not view.includes_joint_query(ids):
            return None
    if evidence.deliveries and (outputs != evidence.outputs or embedded != evidence.embedded):
        return None
    if view.joint_sql is not None and not evidence.charts.issubset(view.joint_sql):
        return None
    return view if view.accepts(list(required)) else None
