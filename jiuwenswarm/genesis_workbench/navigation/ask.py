# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Server-side menu choice/confirmation tokens and session-scoped user decisions (M2 / I-06).

Tokens are one-time, bound to ``wb_session_id``, and store the authoritative option list on
the server so the frontend can only return ``{token, option_id}`` and never forge labels.
"""

from __future__ import annotations

import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from jiuwenswarm.genesis_workbench.navigation.matching import norm_label, squash_label
from jiuwenswarm.genesis_workbench.navigation.memory import (
    NavFingerprint,
    normalize_href_path,
    normalize_origin,
)
from jiuwenswarm.genesis_workbench.navigation.models import Candidate

_TOKEN_TTL_S = 30 * 60.0
_MAX_TOKENS_PER_SESSION = 16
_MAX_OPTIONS = 12


@dataclass(frozen=True)
class NavOption:
    """One authoritative menu option issued by the server for user selection/confirmation."""

    id: str
    label: str
    path: tuple[str, ...] = ()
    href_path: str | None = None
    kind: str = "unknown"
    frame: str = "main"

    @property
    def full_menu_path(self) -> list[str]:
        parts = [p for p in self.path if p]
        if not parts or squash_label(parts[-1]) != squash_label(self.label):
            parts.append(self.label)
        return parts

    def to_fingerprint(self) -> NavFingerprint:
        return NavFingerprint(
            label=self.label,
            path=self.path,
            href_path=normalize_href_path(self.href_path),
            kind=self.kind if self.kind in {"link", "toggle", "unknown"} else "unknown",
            frame=self.frame or "main",
        )

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "path": list(self.path),
        }

    @classmethod
    def from_meta_dict(cls, raw: Mapping[str, Any], *, option_id: str) -> "NavOption | None":
        label = str(raw.get("label") or "").strip()[:60]
        if not label:
            return None
        raw_path = raw.get("path")
        path = tuple(
            str(seg).strip()[:60] for seg in raw_path if isinstance(seg, str) and seg.strip()
        )[:4] if isinstance(raw_path, list) else ()
        href = raw.get("href_path")
        raw_kind = str(raw.get("kind") or "unknown").strip().lower()
        kind = raw_kind if raw_kind in {"link", "toggle", "unknown"} else "unknown"
        return cls(
            id=option_id,
            label=label,
            path=path,
            href_path=str(href)[:300] if isinstance(href, str) and href else None,
            kind=kind,
            frame=str(raw.get("frame") or "main")[:32],
        )


@dataclass
class _IssuedToken:
    token: str
    session_id: str
    turn_id: str
    action: str  # choose_menu | confirm_menu
    requested_menu_path: tuple[str, ...]
    original_prompt: str
    options: dict[str, NavOption]
    opened_option_id: str | None = None
    target_tab_id: str | None = None
    origin: str = ""
    created_at: float = field(default_factory=time.monotonic)
    consumed: bool = False


@dataclass(frozen=True)
class ResolvedNavChoice:
    """Validated result of consuming a one-time ``nav_choice`` from the frontend."""

    action: str  # choose_menu | confirm_menu
    selected: NavOption
    requested_menu_path: tuple[str, ...]
    already_open: bool
    rejected_option: NavOption | None = None
    target_tab_id: str | None = None
    origin: str = ""


def build_option_dicts_from_candidates(
    candidates: Iterable[Candidate],
    *,
    prioritize: Iterable[Candidate] = (),
    exclude_labels: Iterable[str] = (),
    limit: int = _MAX_OPTIONS,
) -> list[dict[str, Any]]:
    """Build de-duplicated, safe, ranked option dicts from scanned candidates."""
    excluded = {squash_label(lbl) for lbl in exclude_labels if squash_label(lbl)}
    seen: set[tuple[str, tuple[str, ...]]] = set()
    out: list[dict[str, Any]] = []

    def _add(cand: Candidate) -> None:
        if cand.unsafe or len(out) >= limit:
            return
        lbl_key = squash_label(cand.label)
        if not lbl_key or lbl_key in excluded:
            return
        path_key = tuple(squash_label(p) for p in cand.path)
        dedup_key = (lbl_key, path_key)
        if dedup_key in seen:
            return
        seen.add(dedup_key)
        out.append({
            "label": cand.label,
            "path": list(cand.path),
            **({"href_path": cand.href_path} if cand.href_path else {}),
            "kind": cand.kind,
            "frame": cand.frame,
        })

    for cand in prioritize:
        _add(cand)

    ranked = sorted(
        (c for c in candidates if not c.unsafe),
        key=lambda c: (
            0 if c.kind == "link" else (1 if c.kind == "unknown" else 2),
            {"sidebar": 0, "top": 1}.get(c.region, 2),
            0 if c.visible else 1,
        ),
    )
    for cand in ranked:
        _add(cand)
        if len(out) >= limit:
            break
    return out


class NavTokenStore:
    """Session-scoped store for one-time navigation tokens and confirmed/rejected mappings."""

    def __init__(self, *, ttl_s: float = _TOKEN_TTL_S, max_tokens: int = _MAX_TOKENS_PER_SESSION) -> None:
        self._ttl_s = float(ttl_s)
        self._max_tokens = int(max_tokens)
        self._tokens: OrderedDict[str, _IssuedToken] = OrderedDict()
        # (normalized_origin, tab_id, normalized requested menu_path) -> resolved menu_path
        self._confirmed_aliases: dict[tuple[str, str, tuple[str, ...]], list[str]] = {}
        # (normalized_origin, tab_id, normalized failed leaf label) -> set of rejected candidate labels
        self._rejected_targets: dict[tuple[str, str, str], set[str]] = {}

    @staticmethod
    def _scope(origin: str = "", tab_id: str | None = None) -> tuple[str, str]:
        return (normalize_origin(origin) if origin else "", str(tab_id or "").strip())

    def _prune(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        expired = [tok for tok, rec in self._tokens.items() if ts - rec.created_at > self._ttl_s]
        for tok in expired:
            self._tokens.pop(tok, None)
        while len(self._tokens) > self._max_tokens:
            self._tokens.popitem(last=False)

    def lookup_confirmed_alias(
        self,
        menu_path: list[str],
        *,
        origin: str = "",
        tab_id: str | None = None,
    ) -> list[str] | None:
        key = tuple(squash_label(seg) for seg in menu_path if squash_label(seg))
        if not key:
            return None
        scope_origin, scope_tab = self._scope(origin, tab_id)
        found = self._confirmed_aliases.get((scope_origin, scope_tab, key))
        if found:
            return list(found)
        # Legacy unscoped callers (neither origin nor tab_id supplied) may match unscoped-origin entries.
        if not scope_origin and not scope_tab:
            matches = [
                val for (o, _t, k), val in self._confirmed_aliases.items()
                if not o and k == key
            ]
            if len(matches) == 1:
                return list(matches[0])
        return None

    def rejected_labels_for(
        self,
        failed_menu: str,
        *,
        origin: str = "",
        tab_id: str | None = None,
    ) -> frozenset[str]:
        key = squash_label(failed_menu)
        if not key:
            return frozenset()
        scope_origin, scope_tab = self._scope(origin, tab_id)
        exact = self._rejected_targets.get((scope_origin, scope_tab, key))
        if exact is not None or scope_origin or scope_tab:
            return frozenset(exact or ())
        # Legacy unscoped callers (neither origin nor tab_id supplied) aggregate unscoped-origin rejections.
        combined: set[str] = set()
        for (o, _t, k), labels in self._rejected_targets.items():
            if not o and k == key:
                combined.update(labels)
        return frozenset(combined)

    def issue(
        self,
        *,
        session_id: str,
        turn_id: str,
        action: str,
        requested_menu_path: list[str],
        original_prompt: str,
        raw_options: list[Mapping[str, Any]],
        raw_alternatives: list[Mapping[str, Any]] | None = None,
        blocked_url: str = "",
        target_tab_id: str | None = None,
        origin: str = "",
    ) -> dict[str, Any] | None:
        """Mint a one-time token and return the wire ``recovery`` dict for ``turn.incomplete``."""
        if action not in {"choose_menu", "confirm_menu"}:
            return None
        self._prune()
        option_map: dict[str, NavOption] = {}
        primary_wire: list[dict[str, Any]] = []
        alt_wire: list[dict[str, Any]] = []
        idx = 0

        for raw in (raw_options or [])[:_MAX_OPTIONS]:
            if not isinstance(raw, Mapping):
                continue
            idx += 1
            opt = NavOption.from_meta_dict(raw, option_id=f"opt_{idx}")
            if opt is None:
                continue
            option_map[opt.id] = opt
            primary_wire.append(opt.to_wire_dict())

        if not primary_wire:
            return None

        opened_id: str | None = primary_wire[0]["id"] if action == "confirm_menu" else None
        if action == "confirm_menu" and raw_alternatives:
            opened_key = (
                squash_label(option_map[opened_id].label),
                tuple(squash_label(p) for p in option_map[opened_id].path),
            ) if opened_id else None
            seen_alt = {opened_key} if opened_key else set()
            for raw in raw_alternatives[:_MAX_OPTIONS]:
                if not isinstance(raw, Mapping):
                    continue
                idx += 1
                opt = NavOption.from_meta_dict(raw, option_id=f"opt_{idx}")
                if opt is None:
                    continue
                alt_key = (squash_label(opt.label), tuple(squash_label(p) for p in opt.path))
                if alt_key in seen_alt:
                    continue
                seen_alt.add(alt_key)
                option_map[opt.id] = opt
                alt_wire.append(opt.to_wire_dict())

        token = f"navt_{secrets.token_hex(12)}"
        clean_req_path = tuple(str(seg).strip()[:60] for seg in requested_menu_path if isinstance(seg, str) and seg.strip())
        self._tokens[token] = _IssuedToken(
            token=token,
            session_id=session_id,
            turn_id=turn_id,
            action=action,
            requested_menu_path=clean_req_path,
            original_prompt=str(original_prompt or ""),
            options=option_map,
            opened_option_id=opened_id,
            target_tab_id=target_tab_id,
            origin=normalize_origin(origin) if origin else "",
        )
        self._prune()
        question_key = "workbenchPlan.confirmMenu" if action == "confirm_menu" else "workbenchPlan.chooseMenu"
        return {
            "action": action,
            "question_key": question_key,
            "nav_token": token,
            "options": primary_wire,
            **({"alternatives": alt_wire} if alt_wire else {}),
            "target_menu": list(clean_req_path),
            "original_prompt": str(original_prompt or ""),
            **({"blocked_url": blocked_url} if blocked_url else {}),
            **({"target_tab_id": target_tab_id} if target_tab_id else {}),
        }

    def consume(
        self,
        *,
        token: str,
        option_id: str,
        session_id: str,
    ) -> ResolvedNavChoice | None:
        """Atomically consume a one-time token and return the server-authoritative choice."""
        self._prune()
        record = self._tokens.get(token)
        if record is None or record.consumed or record.session_id != session_id:
            return None
        selected = record.options.get(option_id)
        if selected is None:
            return None
        record.consumed = True

        already_open = record.action == "confirm_menu" and option_id == record.opened_option_id
        rejected_opt: NavOption | None = None
        if record.action == "confirm_menu" and not already_open and record.opened_option_id:
            rejected_opt = record.options.get(record.opened_option_id)

        # Record rejection immediately (even before re-navigation), but defer
        # ``_confirmed_aliases`` until navigation actually succeeds (or already_open)
        # so a failed/unsafe selection never pollutes the session alias cache.
        req_key = tuple(squash_label(seg) for seg in record.requested_menu_path if squash_label(seg))
        scope_origin, scope_tab = self._scope(record.origin, record.target_tab_id)
        if req_key:
            req_leaf = req_key[-1]
            if already_open:
                self._confirmed_aliases[(scope_origin, scope_tab, req_key)] = selected.full_menu_path
            if rejected_opt is not None:
                rej_key = squash_label(rejected_opt.label)
                if rej_key:
                    self._rejected_targets.setdefault((scope_origin, scope_tab, req_leaf), set()).add(rej_key)
            # If the user later explicitly chose a previously rejected label, un-reject it.
            sel_key = squash_label(selected.label)
            if (scope_origin, scope_tab, req_leaf) in self._rejected_targets:
                self._rejected_targets[(scope_origin, scope_tab, req_leaf)].discard(sel_key)

        return ResolvedNavChoice(
            action=record.action,
            selected=selected,
            requested_menu_path=record.requested_menu_path,
            already_open=already_open,
            rejected_option=rejected_opt,
            target_tab_id=record.target_tab_id,
            origin=record.origin,
        )

    def confirm_alias(
        self,
        requested_menu_path: Iterable[str],
        resolved_menu_path: Iterable[str],
        *,
        origin: str = "",
        tab_id: str | None = None,
    ) -> None:
        """Promote a user-chosen alias into session cache after navigation succeeds."""
        req_key = tuple(squash_label(seg) for seg in requested_menu_path if squash_label(seg))
        resolved = [str(seg).strip()[:60] for seg in resolved_menu_path if isinstance(seg, str) and seg.strip()][:6]
        if req_key and resolved:
            scope_origin, scope_tab = self._scope(origin, tab_id)
            self._confirmed_aliases[(scope_origin, scope_tab, req_key)] = resolved
