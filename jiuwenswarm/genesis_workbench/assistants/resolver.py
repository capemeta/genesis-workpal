"""Pure deterministic binding resolution engine aligned with Platform C1/C2 contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from fnmatch import fnmatch
from typing import Any
from urllib.parse import urlparse

from jiuwenswarm.genesis_workbench.assistants.policy import EffectiveCapabilityPolicy
from jiuwenswarm.genesis_workbench.assistants.schema import sha256_canonical


def _parse_semver(raw: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in (raw or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts or [0])


def _is_version_sufficient(current_version: str, min_version: str | None) -> bool:
    if not min_version:
        return True
    cur = _parse_semver(current_version)
    req = _parse_semver(min_version)
    width = max(len(cur), len(req))
    cur_pad = cur + (0,) * (width - len(cur))
    req_pad = req + (0,) * (width - len(req))
    return cur_pad >= req_pad


def _is_expired(expires_at: str | None, now: datetime) -> bool:
    if not expires_at:
        return False
    try:
        dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return now >= dt
    except ValueError:
        return True


def _normalize_url_for_match(raw_url: str) -> str:
    parsed = urlparse((raw_url or "").strip())
    host = (parsed.hostname or "").lower()
    path = parsed.path or "/"
    return f"{host}{path}"


def match_scene_key(current_url: str, scenes: list[dict[str, Any]]) -> str | None:
    """Match a URL against declared app scenes using longest deterministic non-wildcard prefix."""
    normalized = _normalize_url_for_match(current_url)
    if not normalized or not scenes:
        return None
    best_score = -1
    winners: set[str] = set()
    for scene in scenes:
        if scene.get("status", "enabled") != "enabled":
            continue
        skey = str(scene.get("scene_key") or "").strip()
        if not skey:
            continue
        for raw_pattern in scene.get("url_patterns") or []:
            pattern = str(raw_pattern or "").strip()
            if not pattern:
                continue
            pat_norm = _normalize_url_for_match(pattern) if "://" in pattern else pattern.lower()
            if fnmatch(normalized, pat_norm) or normalized == pat_norm:
                static_prefix = pat_norm.split("*", 1)[0]
                score = len(static_prefix)
                if score > best_score:
                    best_score = score
                    winners = {skey}
                elif score == best_score:
                    winners.add(skey)
    if len(winners) == 1:
        return next(iter(winners))
    return None


def _check_package_readiness(
    *,
    content_digest: str,
    installed_digests: dict[str, str] | None,
    required_capabilities: list[str],
    device_capabilities: set[str],
) -> tuple[str, str | None]:
    if installed_digests is not None:
        if content_digest not in installed_digests:
            return "needs_install", "package_not_installed"
        if installed_digests[content_digest] != content_digest:
            return "incompatible", "package_digest_mismatch"
    missing_caps = [cap for cap in required_capabilities if cap not in device_capabilities]
    if missing_caps:
        return "incompatible", "device_capability_missing"
    return "ready", None


def resolve_assistant_context(
    *,
    host_context: dict[str, Any],
    app_catalog_entry: dict[str, Any],
    capability_policy: EffectiveCapabilityPolicy,
    enterprise_resolution: dict[str, Any] | None = None,
    shared_assistants: list[dict[str, Any]] | None = None,
    personal_settings: dict[str, Any] | None = None,
    local_personal_revisions: dict[str, dict[str, Any]] | None = None,
    local_general_assistants: list[dict[str, Any]] | None = None,
    device_readiness: dict[str, Any] | None = None,
    tab_override: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Deterministically resolve effective assistant candidates and default for an app scene.

    Never mutates inputs, never loads models or MCP connections, and strictly enforces
    instance isolation (local:* never inherits enterprise bindings) and forced bindings.
    """
    current_time = now if now is not None else datetime.now(timezone.utc)
    device = device_readiness or {}
    client_version = str(device.get("client_version") or "1.0.0")
    device_caps = set(str(c) for c in device.get("capabilities", ["file.write_local"]))
    installed_digests: dict[str, str] | None = device.get("installed_digests")

    app_instance_id = str(host_context.get("app_instance_id") or app_catalog_entry.get("app_instance_id") or "").strip()
    is_local_own_app = (
        str(app_catalog_entry.get("source") or "") == "personal"
        or app_instance_id.startswith("local:")
    )

    scenes = list(app_catalog_entry.get("scenes") or [])
    explicit_scene = str(host_context.get("scene_key") or "").strip() or None
    resolved_scene = explicit_scene or match_scene_key(str(host_context.get("current_url") or ""), scenes)

    candidates: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    forced_candidates: list[dict[str, Any]] = []

    # 1. Enterprise bindings (strictly skipped for self-added local:* applications).
    ent_policy_raw = (enterprise_resolution or {}).get("personal_policy") if not is_local_own_app else None
    ent_expired = False
    ent_client_too_old = False
    if not is_local_own_app and enterprise_resolution is not None:
        meta = enterprise_resolution.get("meta") or {}
        ent_expired = _is_expired(meta.get("expires_at"), current_time)
        ent_client_too_old = not _is_version_sufficient(client_version, meta.get("min_client_version"))
        if ent_expired:
            blockers.append({"code": "ENTERPRISE_RESOLUTION_EXPIRED", "reason_key": "enterprise_resolution_expired"})
        if ent_client_too_old:
            blockers.append({
                "code": "CLIENT_VERSION_TOO_LOW",
                "reason_key": "client_version_too_low",
                "min_client_version": meta.get("min_client_version"),
            })

        for binding in enterprise_resolution.get("bindings", []):
            b_scene = binding.get("scene_key")
            if b_scene is not None and b_scene != resolved_scene:
                continue
            pkg = binding.get("package") or {}
            digest = str(pkg.get("content_digest") or "")
            if ent_expired:
                status, reason = "unauthorized", "enterprise_resolution_expired"
            elif ent_client_too_old:
                status, reason = "incompatible", "client_version_too_low"
            else:
                status, reason = _check_package_readiness(
                    content_digest=digest,
                    installed_digests=installed_digests,
                    required_capabilities=list(pkg.get("requires") or []),
                    device_capabilities=device_caps,
                )
            candidate = {
                "source": "official",
                "binding_id": str(binding["binding_id"]),
                "selection": str(binding.get("selection") or "optional"),
                "priority": int(binding.get("priority", 100)),
                "scene_key": b_scene,
                "name": str(pkg.get("name") or binding["binding_id"]),
                "package_ref": {
                    "package_id": str(pkg.get("package_id") or ""),
                    "revision_no": int(pkg.get("revision_no") or 1),
                    "content_digest": digest,
                },
                "ceiling": int(binding.get("ceiling", pkg.get("ceiling", 0))),
                "allowed_tasks": list(binding.get("tasks") or []),
                "status": status,
                "reason_key": reason,
            }
            candidates.append(candidate)
            if candidate["selection"] == "forced":
                forced_candidates.append(candidate)

    # 2. Forced enterprise binding takes absolute precedence (never falls back to personal).
    if forced_candidates:
        forced_candidates.sort(key=lambda item: (item["priority"], item["binding_id"]))
        ready_forced = [c for c in forced_candidates if c["status"] == "ready"]
        default_sel = (
            {"source": "official", "binding_id": ready_forced[0]["binding_id"]}
            if ready_forced
            else None
        )
        if not ready_forced:
            blockers.append({
                "code": "FORCED_TARGET_UNAVAILABLE",
                "reason_key": "forced_target_unavailable",
                "binding_id": forced_candidates[0]["binding_id"],
            })
        return _finalize_resolution(
            host_context=host_context,
            app_instance_id=app_instance_id,
            resolved_scene=resolved_scene,
            candidates=forced_candidates,
            default_selection=default_sel,
            personal_allowed=False,
            general_allowed=False,
            personal_default_allowed=False,
            blockers=blockers,
            extensions_allowed=False,
        )

    # 3. Determine personal policy boundaries (compatible with Platform C2 PersonalPolicy).
    if is_local_own_app:
        allow_personal = True
        allow_general = True
        allow_personal_default = True
    elif ent_policy_raw is not None:
        allow_personal = bool(ent_policy_raw.get("allow_personal", True))
        raw_gen = ent_policy_raw.get("allow_general_assistant")
        allow_general = allow_personal if raw_gen is None else (allow_personal and bool(raw_gen))
        allow_personal_default = allow_personal and bool(ent_policy_raw.get("allow_personal_default", False))
    else:
        # Enterprise app without a trusted resolution payload must not silently unlock personal access.
        allow_personal = False
        allow_general = False
        allow_personal_default = False
        blockers.append({"code": "TRUSTED_POLICY_MISSING", "reason_key": "trusted_policy_missing"})

    # 4. Accepted colleague shares (only active & accepted shares targeting this app/scene or general).
    if not is_local_own_app:
        for share in shared_assistants or []:
            if share.get("acceptance_status") != "accepted" or share.get("state") != "active":
                continue
            share_scope = str(share.get("scope") or "page_bound")
            if share_scope == "page_bound":
                if str(share.get("app_instance_id") or "") != app_instance_id:
                    continue
                share_scene = share.get("scene_key")
                if share_scene is not None and share_scene != resolved_scene:
                    continue
            elif not allow_general:
                continue
            digest = str(share.get("content_digest") or "")
            status, reason = _check_package_readiness(
                content_digest=digest,
                installed_digests=installed_digests,
                required_capabilities=list(share.get("requires") or []),
                device_capabilities=device_caps,
            )
            candidates.append({
                "source": "shared",
                "binding_id": str(share["share_id"]),
                "selection": "optional",
                "priority": 500,
                "scene_key": share.get("scene_key"),
                "name": str(share.get("name") or share["share_id"]),
                "shared_by": str(share.get("shared_by") or ""),
                "package_ref": {
                    "package_key": str(share.get("package_key") or ""),
                    "revision_no": int(share.get("revision_no") or 1),
                    "content_digest": digest,
                },
                "ceiling": int(share.get("ceiling", 0)),
                "allowed_tasks": list(share.get("tasks") or []),
                "status": status,
                "reason_key": reason,
            })

    # 5. Scoped personal bindings + general personal assistants.
    scene_settings: dict[str, Any] = {}
    if personal_settings and not personal_settings.get("deleted", False) and resolved_scene:
        scene_settings = (personal_settings.get("scenes") or {}).get(resolved_scene) or {}

    if allow_personal:
        for binding in scene_settings.get("personal_bindings", []):
            if not binding.get("enabled", True):
                continue
            ref = binding["assistant_ref"]
            pkg_key = str(ref["package_key"])
            rev = (local_personal_revisions or {}).get(pkg_key)
            if rev is None:
                status, reason = "incompatible", "personal_assistant_missing"
                display_name = pkg_key
                ceiling = 0
                tasks: list[str] = []
            elif rev.get("content_digest") != ref["content_digest"]:
                status, reason = "incompatible", "personal_assistant_digest_changed"
                display_name = str((rev.get("body") or {}).get("name", {}).get("zh") or pkg_key)
                ceiling = int((rev.get("derived") or {}).get("ceiling", 0))
                tasks = [t["task_key"] for t in (rev.get("body") or {}).get("tasks", [])]
            else:
                status, reason = "ready", None
                display_name = str((rev.get("body") or {}).get("name", {}).get("zh") or pkg_key)
                ceiling = int((rev.get("derived") or {}).get("ceiling", 0))
                tasks = [t["task_key"] for t in (rev.get("body") or {}).get("tasks", [])]
            candidates.append({
                "source": "personal",
                "binding_id": str(binding["binding_id"]),
                "selection": "optional",
                "priority": 700,
                "scene_key": resolved_scene,
                "name": display_name,
                "package_ref": dict(ref),
                "ceiling": ceiling,
                "allowed_tasks": tasks,
                "status": status,
                "reason_key": reason,
            })

    if allow_general:
        for gen in local_general_assistants or []:
            candidates.append({
                "source": "personal",
                "binding_id": f"general-{gen['package_key']}",
                "selection": "optional",
                "priority": 800,
                "scene_key": None,
                "name": str((gen.get("name") or {}).get("zh") if isinstance(gen.get("name"), dict) else gen.get("name") or gen["package_key"]),
                "package_ref": {
                    "package_key": str(gen["package_key"]),
                    "revision_no": int(gen.get("revision_no") or 1),
                    "content_digest": str(gen.get("content_digest") or ""),
                },
                "ceiling": int(gen.get("ceiling", 0)),
                "allowed_tasks": list(gen.get("tasks") or []),
                "status": "ready",
                "reason_key": None,
            })

    # Self-added local apps always include a zero-config local default general assistant.
    if is_local_own_app and not any(c["status"] == "ready" for c in candidates):
        candidates.append({
            "source": "personal",
            "binding_id": "local-default-general",
            "selection": "default",
            "priority": 900,
            "scene_key": None,
            "name": "通用助理",
            "package_ref": {
                "package_key": "default-general",
                "revision_no": 1,
                "content_digest": "",
            },
            "ceiling": 0,
            "allowed_tasks": [],
            "status": "ready",
            "reason_key": None,
        })

    # 6. Resolve default selection strictly following priority hierarchy.
    ready_index = {(c["source"], c["binding_id"]): c for c in candidates if c["status"] == "ready"}

    def _pick_if_ready(sel: dict[str, Any] | None, *, allow_personal_pick: bool) -> dict[str, str] | None:
        if not isinstance(sel, dict):
            return None
        src = str(sel.get("source") or "")
        bid = str(sel.get("binding_id") or "")
        if src == "personal" and not allow_personal_pick:
            return None
        if (src, bid) in ready_index:
            return {"source": src, "binding_id": bid}
        return None

    default_selection = (
        _pick_if_ready(tab_override, allow_personal_pick=allow_personal)
        or _pick_if_ready(scene_settings.get("preferred"), allow_personal_pick=allow_personal_default)
        or _pick_if_ready(
            (personal_settings or {}).get("app_default") if not (personal_settings or {}).get("deleted", False) else None,
            allow_personal_pick=allow_personal_default,
        )
    )

    if default_selection is None and not is_local_own_app and enterprise_resolution is not None and resolved_scene:
        scene_def_id = (enterprise_resolution.get("scene_defaults") or {}).get(resolved_scene)
        if scene_def_id:
            default_selection = _pick_if_ready({"source": "official", "binding_id": scene_def_id}, allow_personal_pick=False)

    if default_selection is None:
        official_defaults = sorted(
            [c for c in candidates if c["source"] == "official" and c["selection"] == "default" and c["status"] == "ready"],
            key=lambda item: (item["priority"], item["binding_id"]),
        )
        if official_defaults:
            default_selection = {"source": "official", "binding_id": official_defaults[0]["binding_id"]}

    if default_selection is None and len(ready_index) == 1:
        only_src, only_bid = next(iter(ready_index.keys()))
        if only_src != "personal" or allow_personal_default or is_local_own_app:
            default_selection = {"source": only_src, "binding_id": only_bid}

    return _finalize_resolution(
        host_context=host_context,
        app_instance_id=app_instance_id,
        resolved_scene=resolved_scene,
        candidates=candidates,
        default_selection=default_selection,
        personal_allowed=allow_personal,
        general_allowed=allow_general,
        personal_default_allowed=allow_personal_default,
        blockers=blockers,
        extensions_allowed=(not is_local_own_app and bool(scene_settings.get("extensions")) and not ent_expired),
        can_edit_personal=capability_policy.allows("local_app" if is_local_own_app else "personal"),
    )


def _finalize_resolution(
    *,
    host_context: dict[str, Any],
    app_instance_id: str,
    resolved_scene: str | None,
    candidates: list[dict[str, Any]],
    default_selection: dict[str, str] | None,
    personal_allowed: bool,
    general_allowed: bool,
    personal_default_allowed: bool,
    blockers: list[dict[str, Any]],
    extensions_allowed: bool,
    can_edit_personal: bool = True,
) -> dict[str, Any]:
    ordered = sorted(candidates, key=lambda c: (c["priority"], c["source"], c["binding_id"]))
    summary = {
        "app_instance_id": app_instance_id,
        "resolved_scene_key": resolved_scene,
        "default_selection": default_selection,
        "personal_allowed": personal_allowed,
        "general_allowed": general_allowed,
        "personal_default_allowed": personal_default_allowed,
        "can_edit_personal": can_edit_personal,
        "extensions_allowed": extensions_allowed,
        "candidates": ordered,
        "blockers": blockers,
    }
    summary["policy_digest"] = sha256_canonical({
        "owner": host_context.get("owner_key"),
        "app_instance_id": app_instance_id,
        "scene": resolved_scene,
        "default": default_selection,
        "candidates": [
            (c["source"], c["binding_id"], c["status"], c.get("package_ref"))
            for c in ordered
        ],
    })
    return summary
