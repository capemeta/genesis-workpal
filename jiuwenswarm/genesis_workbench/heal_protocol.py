"""Localized heal ticket issuance, scoped strategy binding, and save-back validation (Round 3C).

Separates server-owned candidate verification and scoped temporary heal patches from
draft revision persistence so confirming a candidate never mutates the original run's
definition digest or leaks private locator strategies to non-operator projections.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from typing import Any
import uuid

from jiuwenswarm.genesis_workbench.automation_flow import validate_strategy

DEFAULT_HEAL_TTL_SECONDS = 120


def utc_now() -> datetime:
    """Return timezone-aware current UTC datetime."""
    return datetime.now(timezone.utc)


def digest_heal_payload(value: Any) -> str:
    """Return deterministic SHA-256 hex digest for canonical JSON payloads."""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_scope_digest(scope_payload: dict[str, Any] | None, *, row_key_hash: str | None = None) -> str:
    """Compute canonical digest of the observation/execution scope without persisting raw row keys."""
    payload = scope_payload if isinstance(scope_payload, dict) else {}
    within_row = payload.get("withinRow") if isinstance(payload.get("withinRow"), dict) else None
    normalized: dict[str, Any] = {
        "row_key_hash": row_key_hash or "",
        "within_strategies": payload.get("withinStrategies") or [],
        "has_within_row": within_row is not None,
        "table_strategies": (within_row or {}).get("tableStrategies") or [],
        "row_strategies": (within_row or {}).get("rowStrategies") or [],
        "key_column_refs": (within_row or {}).get("keyColumnRefs") or [],
    }
    return digest_heal_payload(normalized)


def compute_candidate_id(
    *,
    ticket: str,
    target_ref: str,
    scope_digest: str,
    strategies: list[dict[str, Any]],
    tag: str,
    role: str,
) -> str:
    """Compute an opaque per-batch candidate_id bound to ticket, target, scope, and strategies."""
    token = digest_heal_payload({
        "ticket": ticket,
        "target_ref": target_ref,
        "scope_digest": scope_digest,
        "strategies": strategies,
        "tag": tag,
        "role": role,
    })
    return f"cand_{token[:20]}"


def sanitize_scope_for_persistence(scope_payload: dict[str, Any] | None) -> dict[str, Any]:
    """Return a JSON-safe scope payload for re-verification / re-observation."""
    if not isinstance(scope_payload, dict):
        return {}
    out: dict[str, Any] = {}
    if isinstance(scope_payload.get("withinStrategies"), list):
        out["withinStrategies"] = json.loads(json.dumps(scope_payload["withinStrategies"]))
    if isinstance(scope_payload.get("withinRow"), dict):
        out["withinRow"] = json.loads(json.dumps(scope_payload["withinRow"]))
    if isinstance(scope_payload.get("rowGuard"), dict):
        out["rowGuard"] = json.loads(json.dumps(scope_payload["rowGuard"]))
    if scope_payload.get("unboundScope"):
        out["unboundScope"] = True
    return out


def issue_active_heal(
    *,
    step_id: str,
    target_ref: str,
    target_label: str,
    target_kind: str,
    raw_candidates: list[dict[str, Any]],
    ticket: str | None,
    document_key: str | None,
    origin: str | None,
    tab_id: str,
    definition_digest: str,
    revision: int,
    scope_payload: dict[str, Any] | None,
    row_key_hash: str | None = None,
    failure_batch_id: str | None = None,
    ttl_seconds: int = DEFAULT_HEAL_TTL_SECONDS,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Build a server-owned active_heal card with explicit UTC expiry and opaque candidate_ids."""
    if not isinstance(raw_candidates, list) or not raw_candidates:
        return None
    issued_dt = now if now is not None else utc_now()
    if issued_dt.tzinfo is None:
        issued_dt = issued_dt.replace(tzinfo=timezone.utc)
    ttl = max(1, int(ttl_seconds or DEFAULT_HEAL_TTL_SECONDS))
    expires_dt = issued_dt + timedelta(seconds=ttl)
    final_ticket = (
        str(ticket).strip()
        if isinstance(ticket, str) and len(ticket.strip()) >= 6
        else f"heal_{uuid.uuid4().hex[:16]}"
    )
    batch_id = (
        str(failure_batch_id).strip()
        if isinstance(failure_batch_id, str) and len(failure_batch_id.strip()) >= 6
        else f"hbatch_{uuid.uuid4().hex[:16]}"
    )
    scope_digest = compute_scope_digest(scope_payload, row_key_hash=row_key_hash)

    normalized_candidates: list[dict[str, Any]] = []
    seen_cids: set[str] = set()
    for raw in raw_candidates[:8]:
        if not isinstance(raw, dict):
            continue
        if raw.get("usable") is False or raw.get("occluded") is True or raw.get("disabled") is True:
            continue
        strats = raw.get("strategies")
        if not isinstance(strats, list) or not strats:
            continue
        valid_strats: list[dict[str, Any]] = []
        try:
            for strat in strats[:5]:
                validate_strategy(strat)
                valid_strats.append(dict(strat))
        except Exception:
            continue
        if not valid_strats:
            continue
        tag = str(raw.get("tag") or "")[:40]
        role = str(raw.get("role") or "")[:40]
        cid = compute_candidate_id(
            ticket=final_ticket,
            target_ref=target_ref,
            scope_digest=scope_digest,
            strategies=valid_strats,
            tag=tag,
            role=role,
        )
        if cid in seen_cids:
            continue
        seen_cids.add(cid)
        masked_text = str(raw.get("maskedText") or raw.get("label") or raw.get("text") or f"候选 {len(normalized_candidates) + 1}")[:120]
        normalized_candidates.append({
            "index": len(normalized_candidates),
            "candidate_id": cid,
            "tag": tag,
            "role": role,
            "label": masked_text,
            "maskedText": masked_text,
            "stableClasses": [str(c)[:48] for c in (raw.get("stableClasses") or [])[:4] if isinstance(c, str)],
            "score": float(raw["score"]) if isinstance(raw.get("score"), (int, float)) else 0.0,
            "strategies": valid_strats,
        })

    if not normalized_candidates:
        return None

    return {
        "schema_version": 2,
        "ticket": final_ticket,
        "failure_batch_id": batch_id,
        "issued_at": issued_dt.isoformat(),
        "expires_at": expires_dt.isoformat(),
        "document_key": str(document_key) if isinstance(document_key, str) and document_key.strip() else None,
        "origin": origin,
        "tab_id": tab_id,
        "definition_digest": definition_digest,
        "revision": int(revision),
        "step_id": step_id,
        "target_ref": target_ref,
        "target_label": str(target_label or target_ref)[:120],
        "target_kind": target_kind,
        "scope_digest": scope_digest,
        "row_key_hash": row_key_hash,
        "verify_scope": sanitize_scope_for_persistence(scope_payload),
        "candidates": normalized_candidates,
    }


def is_heal_expired(active_heal: dict[str, Any], *, now: datetime | None = None) -> tuple[bool, str]:
    """Check strict timezone-aware UTC expiry; missing or malformed expires_at fails closed."""
    expires_raw = active_heal.get("expires_at")
    if not isinstance(expires_raw, str) or not expires_raw.strip():
        return True, "missing_expires_at"
    try:
        exp_dt = datetime.fromisoformat(expires_raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return True, "invalid_expires_at"
    if exp_dt.tzinfo is None:
        return True, "naive_expires_at"
    current = now if now is not None else utc_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if current >= exp_dt:
        return True, "expired"
    return False, "valid"


def build_healed_target_entry(
    *,
    strategies: list[dict[str, Any]],
    step_id: str,
    definition_digest: str,
    revision: int,
    scope_digest: str,
    row_key_hash: str | None = None,
) -> dict[str, Any]:
    """Build a scope-bound temporary heal record that cannot leak across steps, rows, or revisions."""
    return {
        "schema_version": 2,
        "strategies": json.loads(json.dumps(strategies)),
        "step_id": step_id,
        "definition_digest": definition_digest,
        "revision": int(revision),
        "scope_digest": scope_digest,
        "row_key_hash": row_key_hash,
    }


def resolve_scoped_healed_strategies(
    healed_targets: dict[str, Any],
    target_ref: str,
    *,
    step_id: str | None,
    definition_digest: str,
    revision: int,
    scope_digest: str | None = None,
    row_key_hash: str | None = None,
) -> list[dict[str, Any]] | None:
    """Resolve temporary strategies ONLY when step, definition, revision, and row/scope match."""
    entry = healed_targets.get(target_ref)
    if not isinstance(entry, dict):
        # Legacy unscoped list cannot prove scope/step/row safety -> refuse automatic spread (G2-09).
        return None
    strats = entry.get("strategies")
    if not isinstance(strats, list) or not strats:
        return None
    if entry.get("definition_digest") and entry.get("definition_digest") != definition_digest:
        return None
    if entry.get("revision") is not None and int(entry["revision"]) != int(revision):
        return None
    if step_id and entry.get("step_id") and entry.get("step_id") != step_id:
        return None
    if entry.get("row_key_hash") is not None and entry.get("row_key_hash") != row_key_hash:
        return None
    if scope_digest and entry.get("scope_digest") and entry.get("scope_digest") != scope_digest:
        return None
    return list(strats)


def sanitize_active_heal_for_operator(
    active_heal: Any,
    *,
    now: datetime | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Return (sanitized_card, is_expired) stripping private strategies and raw row keys (G2-26)."""
    if not isinstance(active_heal, dict) or not active_heal:
        return None, False
    expired, _ = is_heal_expired(active_heal, now=now)
    if expired:
        return None, True
    raw_candidates = active_heal.get("candidates")
    safe_candidates: list[dict[str, Any]] = []
    if isinstance(raw_candidates, list):
        for idx, cand in enumerate(raw_candidates[:8]):
            if not isinstance(cand, dict):
                continue
            label = str(cand.get("maskedText") or cand.get("label") or cand.get("text") or f"候选 {idx + 1}")[:120]
            safe_candidates.append({
                "index": idx,
                **({"candidate_id": str(cand["candidate_id"])} if cand.get("candidate_id") else {}),
                "label": label,
                "maskedText": label,
                "role": str(cand.get("role") or "")[:40],
                "tag": str(cand.get("tag") or "")[:40],
                "stableClasses": [str(c)[:48] for c in (cand.get("stableClasses") or [])[:4] if isinstance(c, str)],
                **({"score": cand["score"]} if isinstance(cand.get("score"), (int, float)) else {}),
            })
    card = {
        **({"ticket": str(active_heal["ticket"])} if active_heal.get("ticket") else {}),
        **({"failure_batch_id": str(active_heal["failure_batch_id"])} if active_heal.get("failure_batch_id") else {}),
        **({"step_id": str(active_heal["step_id"])} if active_heal.get("step_id") else {}),
        "target_ref": str(active_heal.get("target_ref") or ""),
        "target_label": str(active_heal.get("target_label") or ""),
        **({"expires_at": str(active_heal["expires_at"])} if active_heal.get("expires_at") else {}),
        "candidates": safe_candidates,
    }
    return card, False


def _count_target_references(steps: list[dict[str, Any]], target_ref: str) -> int:
    count = 0
    for step in steps:
        if not isinstance(step, dict):
            continue
        for key in ("target_ref", "table_ref", "row_ref"):
            if step.get(key) == target_ref:
                count += 1
        pagination = step.get("pagination")
        if isinstance(pagination, dict) and pagination.get("next_ref") == target_ref:
            count += 1
        for f_spec in step.get("fields") or []:
            if isinstance(f_spec, dict) and f_spec.get("target_ref") == target_ref:
                count += 1
        for branch_key in ("body", "then", "else"):
            sub = step.get(branch_key)
            if isinstance(sub, list):
                count += _count_target_references(sub, target_ref)
    return count


def is_target_saveable_as_draft(
    document: dict[str, Any],
    *,
    target_ref: str,
    strategies: list[dict[str, Any]],
) -> tuple[bool, str]:
    """Verify §5.5 rule: only single-referenced, parameterizable targets can auto-save via update_target."""
    body = (document.get("revision") or {}).get("definition") or {}
    catalog = document.get("catalog") or {}
    targets = catalog.get("targets") or {}
    if target_ref not in targets:
        return False, "TARGET_NOT_FOUND"
    steps = body.get("steps") or []
    ref_count = _count_target_references(steps, target_ref)
    if ref_count != 1:
        return False, "TARGET_MULTI_REFERENCED"
    if not isinstance(strategies, list) or not strategies:
        return False, "STRATEGIES_EMPTY"
    for strat in strategies:
        try:
            validate_strategy(strat)
        except Exception:
            return False, "STRATEGY_INVALID"
    return True, "ok"
