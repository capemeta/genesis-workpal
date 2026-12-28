# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Cross-system data egress intersection and active-model compliance gate (Phase 3).

Design invariants (D-20261226-0605):
- Monotonic tightening: adding participating apps or specialists can only tighten
  ``effective_allow_external`` / ``effective_max_egress_zone`` (never relax mid-turn).
- Fail-closed for enterprise apps: missing or expired C2 ``enterprise_resolution``
  defaults to ``allow_external_transfer = False``.
- Q-01 (No silent model auto-switching): always validate the user's active/default
  model against the envelope. If non-compliant, fail closed immediately with an
  actionable error (optionally listing compliant model names as hints for manual
  switching) — never silently switch to another model behind the user's back.
- Vision egress gate: if the active vision model exceeds ``effective_max_egress_zone``,
  S4 page screenshots are automatically disabled for the turn.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Literal

from jiuwenswarm.common.config import get_available_models, get_config
from jiuwenswarm.genesis_models.catalog import classify_model_egress_zone
from jiuwenswarm.genesis_workbench.assistants.delegate_sandbox import (
    validate_delegate_model_egress,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

EgressZone = Literal["local", "intranet", "external"]
EGRESS_ZONE_ORDER: dict[str, int] = {"local": 0, "intranet": 1, "external": 2}
_VALID_STRICT_ZONES: frozenset[str] = frozenset(EGRESS_ZONE_ORDER.keys())


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _is_resolution_expired(resolution: dict[str, Any] | None, *, now: datetime | None = None) -> bool:
    if not isinstance(resolution, dict):
        return False
    meta = resolution.get("meta") if isinstance(resolution.get("meta"), dict) else {}
    exp_raw = meta.get("expires_at") or resolution.get("expires_at")
    if not exp_raw:
        return False
    exp_dt = _parse_iso_utc(exp_raw)
    if exp_dt is None:
        return True
    ref_now = now if now is not None else datetime.now(timezone.utc)
    return ref_now >= exp_dt


def _extract_model_name(entry: dict[str, Any] | None) -> str:
    if not isinstance(entry, dict):
        return ""
    mcc = entry.get("model_client_config")
    if isinstance(mcc, dict):
        name = str(mcc.get("model_name") or "").strip()
        if name:
            return name
    return str(entry.get("display_name") or entry.get("alias") or entry.get("model_name") or "").strip()


def _strictest_zone(a: EgressZone, b: EgressZone) -> EgressZone:
    return a if EGRESS_ZONE_ORDER[a] <= EGRESS_ZONE_ORDER[b] else b


@dataclass(frozen=True)
class AppEgressParticipant:
    """Resolved egress policy posture for one participating app (and optional bound specialist)."""

    app_id: str
    app_name: str
    is_local_app: bool
    allow_external_transfer: bool
    max_egress_zone: EgressZone
    allow_org_to_local_write: bool
    policy_source: Literal[
        "local_default",
        "enterprise_resolution",
        "enterprise_fail_closed",
        "assistant_policy",
    ]
    assistant_binding_id: str | None = None


@dataclass(frozen=True)
class CrossSystemEgressEnvelope:
    """Monotonically-tightened egress intersection across all participating apps and specialists."""

    participants: tuple[AppEgressParticipant, ...]
    effective_allow_external: bool
    effective_max_egress_zone: EgressZone
    allow_org_to_local_write: bool
    allow_intranet_when_no_external: bool = True
    restricting_app_ids: tuple[str, ...] = ()
    restricting_app_names: tuple[str, ...] = ()

    def tightening_with(self, *more: AppEgressParticipant) -> CrossSystemEgressEnvelope:
        """Return a monotonically stricter (or equal) envelope adding more participants."""
        if not more:
            return self
        merged = list(self.participants) + list(more)
        nxt = compute_egress_envelope(
            merged,
            allow_intranet_when_no_external=self.allow_intranet_when_no_external,
        )
        # Monotonic guarantee: never relax below self.
        eff_allow_ext = self.effective_allow_external and nxt.effective_allow_external
        eff_zone = _strictest_zone(self.effective_max_egress_zone, nxt.effective_max_egress_zone)
        if not eff_allow_ext:
            cap: EgressZone = "intranet" if self.allow_intranet_when_no_external else "local"
            eff_zone = _strictest_zone(eff_zone, cap)
        eff_org_to_local = self.allow_org_to_local_write and nxt.allow_org_to_local_write
        return CrossSystemEgressEnvelope(
            participants=nxt.participants,
            effective_allow_external=eff_allow_ext,
            effective_max_egress_zone=eff_zone,
            allow_org_to_local_write=eff_org_to_local,
            allow_intranet_when_no_external=self.allow_intranet_when_no_external,
            restricting_app_ids=nxt.restricting_app_ids,
            restricting_app_names=nxt.restricting_app_names,
        )

    def to_diag_fields(self) -> dict[str, Any]:
        return {
            "participants": ",".join(p.app_id for p in self.participants[:8]),
            "allow_external": str(self.effective_allow_external).lower(),
            "max_zone": self.effective_max_egress_zone,
            "allow_org_to_local": str(self.allow_org_to_local_write).lower(),
            "restricting": ",".join(self.restricting_app_ids[:8]) or "none",
        }


@dataclass(frozen=True)
class ModelEgressBinding:
    """Validated active-model binding for a turn (never auto-switched)."""

    model_entry: dict[str, Any]
    model_name: str
    model_zone: Literal["local", "intranet", "external", "unknown"]
    vision_allowed: bool
    envelope: CrossSystemEgressEnvelope
    suggested_compliant_models: tuple[str, ...] = ()


def resolve_app_egress_participant(
    app_id: str,
    *,
    app_name: str = "",
    app_catalog_entry: dict[str, Any] | None = None,
    enterprise_resolution: dict[str, Any] | None = None,
    assistant_body: dict[str, Any] | None = None,
    assistant_binding_id: str | None = None,
    allow_intranet_when_no_external: bool = True,
    enterprise_governed: bool = True,
    now: datetime | None = None,
) -> AppEgressParticipant:
    """Resolve authoritative egress posture for one app (Fail-Closed for enterprise apps)."""
    clean_id = str(app_id or "").strip()
    clean_name = (str(app_name or "").strip() or clean_id)[:80]
    cat = app_catalog_entry if isinstance(app_catalog_entry, dict) else {}
    res = enterprise_resolution if isinstance(enterprise_resolution, dict) else None
    is_local = bool(
        clean_id.startswith("local:")
        or str(cat.get("source") or "").strip().lower() == "personal"
        or str(cat.get("app_origin") or "").strip().lower() == "local_own"
        or (not enterprise_governed and res is None and str(cat.get("source") or "").strip().lower() != "org")
    )

    allow_org_to_local_write = False
    if is_local:
        allow_external = True
        policy_source: Literal[
            "local_default",
            "enterprise_resolution",
            "enterprise_fail_closed",
            "assistant_policy",
        ] = "local_default"
        allow_org_to_local_write = True
    else:
        expired = _is_resolution_expired(res, now=now)
        explicit_allow: bool | None = None
        if res is not None and not expired:
            for container_key in ("personal_policy", "policy"):
                container = res.get(container_key)
                if isinstance(container, dict):
                    if isinstance(container.get("allow_external_transfer"), bool):
                        explicit_allow = container["allow_external_transfer"]
                    if container.get("allow_org_to_local_write") is True:
                        allow_org_to_local_write = True
                    if explicit_allow is not None:
                        break
        if explicit_allow is None and not expired and isinstance(cat.get("allow_external_transfer"), bool):
            explicit_allow = cat["allow_external_transfer"]

        if explicit_allow is None:
            if not enterprise_governed and res is None:
                # Platform has not pushed any C2 resolution record for this app yet;
                # avoid fabricating an external-model block while keeping allow_org_to_local_write=False.
                allow_external = True
                policy_source = "local_default"
            else:
                # Fail-closed default for enterprise apps missing explicit allow_external_transfer.
                allow_external = False
                policy_source = "enterprise_fail_closed"
        else:
            allow_external = explicit_allow
            policy_source = "enterprise_resolution"

    max_zone: EgressZone = (
        "external"
        if allow_external
        else ("intranet" if allow_intranet_when_no_external else "local")
    )

    # Intersect optional specialist expert.model_policy.max_egress_zone.
    if isinstance(assistant_body, dict):
        expert = assistant_body.get("expert")
        model_policy = expert.get("model_policy") if isinstance(expert, dict) else None
        if isinstance(model_policy, dict):
            raw_zone = str(model_policy.get("max_egress_zone") or "").strip().lower()
            if raw_zone in _VALID_STRICT_ZONES:
                tightened = _strictest_zone(max_zone, raw_zone)  # type: ignore[arg-type]
                if tightened != max_zone:
                    max_zone = tightened
                    policy_source = "assistant_policy"
                if max_zone != "external":
                    allow_external = False
            elif raw_zone == "unknown" and not is_local:
                cap_zone: EgressZone = "intranet" if allow_intranet_when_no_external else "local"
                max_zone = _strictest_zone(max_zone, cap_zone)
                allow_external = False
                policy_source = "assistant_policy"

    return AppEgressParticipant(
        app_id=clean_id,
        app_name=clean_name,
        is_local_app=is_local,
        allow_external_transfer=allow_external,
        max_egress_zone=max_zone,
        allow_org_to_local_write=allow_org_to_local_write,
        policy_source=policy_source,
        assistant_binding_id=assistant_binding_id,
    )


def compute_egress_envelope(
    participants: Iterable[AppEgressParticipant],
    *,
    allow_intranet_when_no_external: bool = True,
) -> CrossSystemEgressEnvelope:
    """Compute the strict egress intersection across all participating apps and specialists."""
    deduped: list[AppEgressParticipant] = []
    by_key: dict[tuple[str, str | None], int] = {}
    for item in participants:
        key = (item.app_id, item.assistant_binding_id)
        if key in by_key:
            # Keep the stricter posture for the same (app_id, binding_id).
            prev_idx = by_key[key]
            prev = deduped[prev_idx]
            strictest = _strictest_zone(prev.max_egress_zone, item.max_egress_zone)
            deduped[prev_idx] = AppEgressParticipant(
                app_id=item.app_id,
                app_name=item.app_name or prev.app_name,
                is_local_app=prev.is_local_app and item.is_local_app,
                allow_external_transfer=prev.allow_external_transfer and item.allow_external_transfer,
                max_egress_zone=strictest,
                allow_org_to_local_write=prev.allow_org_to_local_write and item.allow_org_to_local_write,
                policy_source=item.policy_source if strictest != prev.max_egress_zone else prev.policy_source,
                assistant_binding_id=item.assistant_binding_id,
            )
        else:
            by_key[key] = len(deduped)
            deduped.append(item)

    if not deduped:
        return CrossSystemEgressEnvelope(
            participants=(),
            effective_allow_external=True,
            effective_max_egress_zone="external",
            allow_org_to_local_write=False,
            allow_intranet_when_no_external=allow_intranet_when_no_external,
        )

    eff_allow_ext = all(p.allow_external_transfer for p in deduped)
    eff_zone: EgressZone = "external"
    for p in deduped:
        eff_zone = _strictest_zone(eff_zone, p.max_egress_zone)
    if not eff_allow_ext:
        cap: EgressZone = "intranet" if allow_intranet_when_no_external else "local"
        eff_zone = _strictest_zone(eff_zone, cap)

    enterprise_participants = [p for p in deduped if not p.is_local_app]
    allow_org_to_local = (
        all(p.allow_org_to_local_write for p in enterprise_participants)
        if enterprise_participants
        else True
    )

    restricting_ids: list[str] = []
    restricting_names: list[str] = []
    seen_restrict: set[str] = set()
    for p in deduped:
        if (not p.allow_external_transfer or p.max_egress_zone != "external") and p.app_id not in seen_restrict:
            seen_restrict.add(p.app_id)
            restricting_ids.append(p.app_id)
            restricting_names.append(p.app_name or p.app_id)

    return CrossSystemEgressEnvelope(
        participants=tuple(deduped),
        effective_allow_external=eff_allow_ext,
        effective_max_egress_zone=eff_zone,
        allow_org_to_local_write=allow_org_to_local,
        allow_intranet_when_no_external=allow_intranet_when_no_external,
        restricting_app_ids=tuple(restricting_ids),
        restricting_app_names=tuple(restricting_names),
    )


def _is_valid_model_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    mcc = entry.get("model_client_config")
    return isinstance(mcc, dict) and bool(str(mcc.get("model_name") or "").strip())


def collect_runtime_model_candidates(cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Collect active/available runtime model entries (including overlaid Genesis enterprise models)."""
    raw_cfg = cfg if isinstance(cfg, dict) else (get_config() or {})
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(entry: Any) -> None:
        if not _is_valid_model_entry(entry):
            return
        mcc = entry["model_client_config"]
        key = (
            str(mcc.get("model_name") or "").strip(),
            str(mcc.get("api_base") or entry.get("api_base") or "").strip(),
            str(entry.get("source") or "").strip(),
        )
        if key in seen:
            return
        seen.add(key)
        candidates.append(entry)

    try:
        for item in get_available_models(raw_cfg):
            _add(item)
    except Exception:
        models_section = raw_cfg.get("models") if isinstance(raw_cfg.get("models"), dict) else {}
        defaults = models_section.get("defaults")
        if isinstance(defaults, dict):
            _add(defaults)
        elif isinstance(defaults, list):
            for item in defaults:
                _add(item)

    models_section = raw_cfg.get("models") if isinstance(raw_cfg.get("models"), dict) else {}
    backups = models_section.get("backups")
    if isinstance(backups, list):
        for item in backups:
            _add(item)

    if len(candidates) > 1:
        preferred_idx: int | None = None

        def _match_candidate_index(target: Any) -> int | None:
            if not isinstance(target, dict) or not _is_valid_model_entry(target):
                return None
            target_id = str(target.get("model_id") or "").strip()
            target_mcc = target["model_client_config"]
            target_key = (
                str(target_mcc.get("model_name") or "").strip(),
                str(target_mcc.get("api_base") or target.get("api_base") or "").strip(),
                str(target.get("source") or "").strip(),
            )
            for idx, entry in enumerate(candidates):
                if target_id and str(entry.get("model_id") or "").strip() == target_id:
                    return idx
                emcc = entry["model_client_config"]
                ekey = (
                    str(emcc.get("model_name") or "").strip(),
                    str(emcc.get("api_base") or entry.get("api_base") or "").strip(),
                    str(entry.get("source") or "").strip(),
                )
                if ekey == target_key:
                    return idx
            return None

        has_explicit_selection = isinstance(models_section.get("default_selection"), dict) or any(
            isinstance(g, dict) and g.get("enabled", True) and g.get("is_default")
            for g in (models_section.get("groups") or [])
        )
        if has_explicit_selection:
            try:
                from jiuwenswarm.common.config import resolve_global_default_model_entry

                preferred_idx = _match_candidate_index(resolve_global_default_model_entry(raw_cfg))
            except Exception:
                preferred_idx = None

        if preferred_idx is None:
            preferred_idx = next(
                (idx for idx, entry in enumerate(candidates) if entry.get("is_default") is True),
                None,
            )

        if preferred_idx is None and not has_explicit_selection:
            try:
                from jiuwenswarm.common.config import resolve_global_default_model_entry

                preferred_idx = _match_candidate_index(resolve_global_default_model_entry(raw_cfg))
            except Exception:
                preferred_idx = None

        if preferred_idx is not None and preferred_idx > 0:
            candidates.insert(0, candidates.pop(preferred_idx))

    return candidates


def resolve_active_model_entry(
    cfg: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Return the active default model entry and all known runtime candidates (no auto-switching)."""
    candidates = collect_runtime_model_candidates(cfg)
    return (candidates[0] if candidates else None), candidates


def resolve_vision_model_entry(
    cfg: dict[str, Any] | None = None,
    *,
    active_entry: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve the model config entry used for S4 vision fallback (models.vision -> active_entry)."""
    raw_cfg = cfg if isinstance(cfg, dict) else (get_config() or {})
    models_section = raw_cfg.get("models") if isinstance(raw_cfg.get("models"), dict) else {}
    vision = models_section.get("vision")
    if isinstance(vision, dict) and _is_valid_model_entry(vision):
        return vision
    if isinstance(vision, list):
        for item in vision:
            if _is_valid_model_entry(item):
                return item
    return active_entry


def _is_zone_compliant_with_envelope(
    zone: str,
    envelope: CrossSystemEgressEnvelope,
) -> bool:
    if envelope.effective_allow_external and envelope.effective_max_egress_zone == "external":
        return True
    if zone not in _VALID_STRICT_ZONES:
        return False
    if EGRESS_ZONE_ORDER[zone] > EGRESS_ZONE_ORDER[envelope.effective_max_egress_zone]:
        return False
    try:
        validate_delegate_model_egress(
            model_egress_zone=zone,
            allow_external_transfer=envelope.effective_allow_external,
            allow_intranet_when_no_external=envelope.allow_intranet_when_no_external,
        )
        return True
    except WorkbenchError:
        return False


def validate_active_model_binding(
    active_entry: dict[str, Any] | None,
    *,
    all_candidates: list[dict[str, Any]] | None = None,
    envelope: CrossSystemEgressEnvelope,
    vision_model_entry: dict[str, Any] | None = None,
) -> ModelEgressBinding:
    """Validate the user's active/default model against ``envelope`` without silent switching (Q-01)."""
    candidates = list(all_candidates or ([] if active_entry is None else [active_entry]))
    suggested: list[str] = []
    for cand in candidates:
        cand_zone = classify_model_egress_zone(cand)
        if _is_zone_compliant_with_envelope(cand_zone, envelope):
            name = _extract_model_name(cand)
            if name and name not in suggested:
                suggested.append(name)

    if active_entry is None:
        if envelope.effective_allow_external and envelope.effective_max_egress_zone == "external":
            return ModelEgressBinding(
                model_entry={},
                model_name="",
                model_zone="unknown",
                vision_allowed=True,
                envelope=envelope,
                suggested_compliant_models=tuple(suggested[:5]),
            )
        raise WorkbenchError(
            422,
            "DELEGATE_NO_COMPLIANT_MODEL",
            "当前未配置可用的默认模型。",
            detail={
                "detail_key": "workbenchAssistants.extensions.errors.noCompliantModel",
                "required_max_zone": envelope.effective_max_egress_zone,
                "restricting_apps": list(envelope.restricting_app_ids),
                "restricting_app_names": list(envelope.restricting_app_names),
                "suggested_compliant_models": suggested[:5],
            },
        )

    active_zone = classify_model_egress_zone(active_entry)
    active_name = _extract_model_name(active_entry)

    if not _is_zone_compliant_with_envelope(active_zone, envelope):
        restrict_label = "、".join(envelope.restricting_app_names or envelope.restricting_app_ids) or "当前企业应用"
        zone_label = "本地" if envelope.effective_max_egress_zone == "local" else "内网或本地"
        if suggested:
            hint = f"请手动切换为合规的{zone_label}模型（如：{'、'.join(suggested[:3])}）后重试。"
            raise WorkbenchError(
                403,
                "DELEGATE_MODEL_EGRESS_FORBIDDEN",
                f"应用「{restrict_label}」要求数据不出境，当前默认模型「{active_name or active_zone}」不允许外发数据（系统不会自动切换模型）。{hint}",
                detail={
                    "detail_key": "workbenchAssistants.extensions.errors.modelEgressForbidden",
                    "required_max_zone": envelope.effective_max_egress_zone,
                    "active_model_name": active_name,
                    "active_model_zone": active_zone,
                    "restricting_apps": list(envelope.restricting_app_ids),
                    "restricting_app_names": list(envelope.restricting_app_names),
                    "suggested_compliant_models": suggested[:5],
                },
            )
        raise WorkbenchError(
            422,
            "DELEGATE_NO_COMPLIANT_MODEL",
            f"应用「{restrict_label}」要求数据不出境（仅允许{zone_label}模型），但当前未配置可用的{zone_label}模型。",
            detail={
                "detail_key": "workbenchAssistants.extensions.errors.noCompliantModel",
                "required_max_zone": envelope.effective_max_egress_zone,
                "active_model_name": active_name,
                "active_model_zone": active_zone,
                "restricting_apps": list(envelope.restricting_app_ids),
                "restricting_app_names": list(envelope.restricting_app_names),
                "suggested_compliant_models": [],
            },
        )

    vision_entry = vision_model_entry if vision_model_entry is not None else active_entry
    vision_zone = classify_model_egress_zone(vision_entry)
    vision_allowed = _is_zone_compliant_with_envelope(vision_zone, envelope)

    return ModelEgressBinding(
        model_entry=active_entry,
        model_name=active_name,
        model_zone=active_zone,
        vision_allowed=vision_allowed,
        envelope=envelope,
        suggested_compliant_models=tuple(suggested[:5]),
    )
