# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Plain data carried between the browser primitives and the engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


class FailureClass(str, Enum):
    """Why a navigation could not be completed (design 5.8)."""

    NOT_PRESENT = "NOT_PRESENT"  # A menu structure exists but nothing matches the target.
    PERCEPTION_EMPTY = "PERCEPTION_EMPTY"  # No trustworthy menu structure was recognised.
    AMBIGUOUS = "AMBIGUOUS"
    LANDING_MISMATCH = "LANDING_MISMATCH"
    UNSAFE = "UNSAFE"
    NEW_PAGE_OPENED = "NEW_PAGE_OPENED"
    LEAF_NOT_REVEALED = "LEAF_NOT_REVEALED"
    NO_EFFECT = "NAVIGATION_NO_EFFECT"
    ACT_FAILED = "ACT_FAILED"
    SCAN_FAILED = "SCAN_FAILED"
    BUDGET_EXCEEDED = "NAVIGATION_BUDGET_EXCEEDED"
    FINGERPRINT_DRIFT = "FINGERPRINT_DRIFT"


@dataclass(frozen=True)
class Candidate:
    """One clickable menu-like element reported by ``workbench_nav_scan``."""

    id: str
    label: str
    kind: str = "unknown"  # link | toggle | unknown
    path: tuple[str, ...] = ()
    visible: bool = True
    parent_id: str | None = None
    active: bool = False
    expanded: bool = False
    href_path: str | None = None
    frame: str = "main"
    region: str = ""
    unsafe: bool = False
    target: str = ""
    rect: tuple[int, int, int, int] | None = None
    frame_scope: str = ""
    attempt_eligible: bool = True

    @classmethod
    def from_payload(cls, raw: Mapping[str, Any]) -> "Candidate | None":
        cid = raw.get("id")
        label = raw.get("label")
        if not isinstance(cid, str) or not cid or not isinstance(label, str) or not label.strip():
            return None
        path = raw.get("path")
        parent = raw.get("parent_id")
        href = raw.get("href_path")
        raw_rect = raw.get("rect")
        rect: tuple[int, int, int, int] | None = None
        if isinstance(raw_rect, Mapping):
            try:
                rx, ry, rw, rh = int(raw_rect["x"]), int(raw_rect["y"]), int(raw_rect["w"]), int(raw_rect["h"])
                if rw > 0 and rh > 0:
                    rect = (rx, ry, rw, rh)
            except (KeyError, TypeError, ValueError):
                rect = None
        return cls(
            id=cid,
            label=label.strip(),
            kind=str(raw.get("kind") or "unknown"),
            path=tuple(str(p) for p in path if isinstance(p, str)) if isinstance(path, list) else (),
            visible=bool(raw.get("visible", True)),
            parent_id=parent if isinstance(parent, str) and parent else None,
            active=bool(raw.get("active", False)),
            expanded=bool(raw.get("expanded", False)),
            href_path=href if isinstance(href, str) and href else None,
            frame=str(raw.get("frame") or "main"),
            region=str(raw.get("region") or ""),
            unsafe=bool(raw.get("unsafe", False)),
            target=str(raw.get("target") or ""),
            rect=rect,
            frame_scope=raw["frame_scope"] if isinstance(raw.get("frame_scope"), str) else "",
            attempt_eligible=raw.get("attempt_eligible", True) is True,
        )


@dataclass
class ScanResult:
    """Candidate tree of the current page generation."""

    generation: int
    candidates: list[Candidate]
    stats: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._by_id = {c.id: c for c in self.candidates}

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "ScanResult | None":
        generation = payload.get("generation")
        raw = payload.get("candidates")
        if not isinstance(generation, int) or isinstance(generation, bool) or not isinstance(raw, list):
            return None
        items = [c for c in (Candidate.from_payload(r) for r in raw if isinstance(r, Mapping)) if c is not None]
        stats = payload.get("stats")
        return cls(generation, items, dict(stats) if isinstance(stats, Mapping) else {})

    def get(self, candidate_id: str | None) -> Candidate | None:
        return self._by_id.get(candidate_id) if candidate_id else None

    @property
    def point_candidate_id(self) -> str | None:
        cid = self.stats.get("point_candidate_id")
        return cid if isinstance(cid, str) and cid else None

    @property
    def has_menu_structure(self) -> bool:
        """True when at least one group of >=3 visible peers was recognised."""
        try:
            return int(self.stats.get("clusters") or 0) >= 1
        except (TypeError, ValueError):
            return False

    def ancestors(self, candidate: Candidate) -> list[Candidate]:
        """Owning toggles, nearest first. Cycles are cut defensively."""
        chain: list[Candidate] = []
        seen = {candidate.id}
        current = self.get(candidate.parent_id)
        while current is not None and current.id not in seen and len(chain) < 6:
            chain.append(current)
            seen.add(current.id)
            current = self.get(current.parent_id)
        return chain

    def visible_labels(self, limit: int = 30) -> list[str]:
        """Safe, de-duplicated labels of what the user can currently see (sidebar/top first)."""
        ranked = sorted(
            (c for c in self.candidates if c.visible and not c.unsafe),
            key=lambda c: {"sidebar": 0, "top": 1}.get(c.region, 2),
        )
        seen: set[str] = set()
        labels: list[str] = []
        for cand in ranked:
            key = cand.label.strip().lower()
            if key in seen:
                continue
            seen.add(key)
            labels.append(cand.label)
            if len(labels) >= limit:
                break
        return labels


@dataclass
class NavResult:
    """Outcome handed back to ``_run_guided_navigation``."""

    ok: bool
    reason: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def as_tuple(self) -> tuple[bool, str, dict[str, Any]]:
        return self.ok, self.reason, self.meta
