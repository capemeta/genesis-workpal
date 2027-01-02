# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""S4 visual fallback strategy (design §5.4, §5.11, I-09, NAV-V-21).

Activates ONLY in interactive mode when DOM perception is empty or all non-visual
strategies fail. Strictly governed by ``WORKPAL_PAGE_VISION`` via ``vision_ocr._page_vision_caller``
(default local loopback only, never fails over to another destination).

Never executes blind coordinate clicks: every visual proposal is mapped back onto a
safety-verified DOM candidate (via label match, candidate rect hit, or browser
``elementFromPoint`` through ``workbench_nav_scan(point=...)``) and goes through the
same safety kernel, landing verification, and Tier C confirmation gate.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import os
import re
import time
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.navigation.diag import log_nav_diag
from jiuwenswarm.genesis_workbench.navigation.matching import is_exact, path_matches, squash_label
from jiuwenswarm.genesis_workbench.navigation.models import Candidate, ScanResult
from jiuwenswarm.genesis_workbench.navigation.policy import contrast_conflict
from jiuwenswarm.genesis_workbench.navigation.primitives import BrowserPrimitives
from jiuwenswarm.genesis_workbench.navigation.strategies.llm import sanitize_prompt_for_nav

MAX_VISION_ROUNDS = 2
_VALID_VISION_POLICIES = frozenset({"local", "configured", "enterprise"})
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_VALID_ACTIONS = frozenset({"open", "expand", "none"})
_VALID_CONFIDENCE = frozenset({"high", "medium", "low"})

VisionCaller = Callable[[list[dict[str, Any]]], str]


@dataclass(frozen=True)
class VisionNavProposal:
    """Visual proposal mapped back to an authoritative DOM candidate and scan generation."""

    action: str  # open | expand
    candidate: Candidate
    scan: ScanResult
    confidence: str = "medium"


def page_vision_policy(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return str(source.get("WORKPAL_PAGE_VISION", "local") or "local").strip().lower()


def is_page_vision_available(
    env: Mapping[str, str] | None = None,
    *,
    has_custom_caller: bool = False,
) -> bool:
    """Return True only when ``WORKPAL_PAGE_VISION`` permits page screenshots and an endpoint exists.

    Performs zero network requests so disabled/unconfigured environments skip S4 silently (NAV-V-21).
    """
    policy = page_vision_policy(env)
    if policy not in _VALID_VISION_POLICIES:
        return False
    if has_custom_caller:
        return True
    if policy == "enterprise":
        source = os.environ if env is None else env
        return bool(str(source.get("WORKPAL_PAGE_VISION_MODEL", "") or "").strip())
    from jiuwenswarm.genesis_workbench.vision_ocr import _resolve_local_vision_endpoint

    local_cfg = _resolve_local_vision_endpoint(explicit=True)
    if local_cfg is None:
        return False
    if policy == "local":
        host = (urlparse(local_cfg[0]).hostname or "").lower()
        return host in _LOOPBACK_HOSTS
    return True


def choose_nav_clip(scan: ScanResult | None) -> dict[str, int] | None:
    """Prefer cropping to the sidebar or top navigation strip when layout is known."""
    if scan is None:
        return None
    vp = scan.stats.get("viewport")
    vw = int(vp.get("width") or 1280) if isinstance(vp, Mapping) else 1280
    vh = int(vp.get("height") or 800) if isinstance(vp, Mapping) else 800
    vw = max(320, min(vw, 4096))
    vh = max(240, min(vh, 4096))
    by_region = scan.stats.get("by_region")
    if not isinstance(by_region, Mapping):
        return None
    sidebar = int(by_region.get("sidebar") or 0)
    top = int(by_region.get("top") or 0)
    if sidebar >= 2 and top == 0:
        return {"x": 0, "y": 0, "width": min(420, max(260, int(vw * 0.35))), "height": vh}
    if top >= 2 and sidebar == 0:
        return {"x": 0, "y": 0, "width": vw, "height": min(240, max(140, int(vh * 0.28)))}
    return None


def _parse_vision_response(raw_text: str) -> dict[str, Any] | None:
    cleaned = str(raw_text or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start:end + 1])
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    action = str(parsed.get("action") or "none").strip().lower()
    if action not in _VALID_ACTIONS:
        return None
    label = str(parsed.get("label") or "").strip()[:60] or None
    x_ratio = _bounded_ratio(parsed.get("x_ratio"))
    y_ratio = _bounded_ratio(parsed.get("y_ratio"))
    conf = str(parsed.get("confidence") or "medium").strip().lower()
    if conf not in _VALID_CONFIDENCE:
        conf = "medium"
    return {
        "action": action,
        "label": label,
        "x_ratio": x_ratio,
        "y_ratio": y_ratio,
        "confidence": conf,
    }


def _bounded_ratio(raw: Any) -> float | None:
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if 0.0 <= val <= 1.0:
        return val
    return None


def _find_rect_hit(scan: ScanResult, px: float, py: float) -> Candidate | None:
    hits: list[tuple[int, Candidate]] = []
    for cand in scan.candidates:
        # Candidate rects from scan_dom.cjs are frame-local; only match main-frame rects
        # directly against top-level screenshot coordinates (iframes go through scan(point)).
        if cand.frame != "main" or not cand.visible or cand.unsafe or cand.rect is None:
            continue
        rx, ry, rw, rh = cand.rect
        if rx <= px <= rx + rw and ry <= py <= ry + rh:
            hits.append((rw * rh, cand))
    if not hits:
        return None
    hits.sort(key=lambda pair: pair[0])
    return hits[0][1]


def _find_label_hit(scan: ScanResult, label: str, parents: list[str]) -> Candidate | None:
    matches = [c for c in scan.candidates if not c.unsafe and is_exact(label, c.label)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1 and parents:
        narrowed = [c for c in matches if c.path and path_matches(c.path, parents)]
        if len(narrowed) == 1:
            return narrowed[0]
    return None


class VisionStrategy:
    """S4 visual navigation fallback via ``workbench_nav_shot`` and ``_page_vision_caller``."""

    def __init__(
        self,
        *,
        vision_caller: VisionCaller | None = None,
        max_rounds: int = MAX_VISION_ROUNDS,
        diag_context: dict[str, str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._custom_caller = vision_caller
        self.max_rounds = max(1, min(int(max_rounds), MAX_VISION_ROUNDS))
        self._diag_context = diag_context
        self._env = env

    def is_available(self) -> bool:
        return is_page_vision_available(self._env, has_custom_caller=self._custom_caller is not None)

    async def propose(
        self,
        primitives: BrowserPrimitives,
        scan: ScanResult,
        *,
        target: list[str],
        requested_leaf: str,
        expanded_parents: set[str],
        tried_ids: set[str],
        rejected_labels: frozenset[str],
        rounds_used: int,
        remaining_deadline_s: float,
        project_tried: Callable[[ScanResult], dict[str, str]] | None = None,
    ) -> VisionNavProposal | None:
        if rounds_used >= self.max_rounds or remaining_deadline_s <= 1.0:
            return None
        if not self.is_available():
            log_nav_diag(self._diag_context, "nav_vision", status="disabled", policy=page_vision_policy(self._env))
            return None

        # Round 1 prefers cropped nav strip; Round 2 falls back to full viewport so right-side
        # drawers or opposite-edge hamburger icons are never permanently blind.
        clip = choose_nav_clip(scan) if rounds_used == 0 else None
        shot_res = await primitives.shot(clip=clip)
        if not shot_res.get("ok") or not isinstance(shot_res.get("data_url"), str):
            log_nav_diag(self._diag_context, "nav_vision", status="shot_failed", err=shot_res.get("error") or "SHOT_FAILED")
            return None

        shot_clip = shot_res.get("clip")
        if not isinstance(shot_clip, Mapping):
            shot_clip = clip or {"x": 0, "y": 0, "width": 1280, "height": 800}

        target_desc = " -> ".join(
            sanitize_prompt_for_nav(seg, max_len=60)
            for seg in target
            if isinstance(seg, str) and sanitize_prompt_for_nav(seg, max_len=60)
        )
        system = (
            "You are a read-only navigation menu locator.\n"
            "Look ONLY at the navigation menu/sidebar/top bar in the screenshot.\n"
            "Do NOT read or summarize business tables or page data.\n"
            "Locate either:\n"
            "- the exact target menu item to open (`action: \"open\"`), OR\n"
            "- a collapsed parent menu / hamburger icon that must be expanded first (`action: \"expand\"`), OR\n"
            "- `action: \"none\"` if no matching menu or menu toggle is visible.\n"
            "Never substitute opposite-meaning menus (e.g. 待审核 vs 已审核, 统计 vs 列表).\n"
            "Return ONLY one JSON object: "
            "{\"action\":\"open|expand|none\",\"label\":\"<visible menu text or null>\","
            "\"x_ratio\":0.0,\"y_ratio\":0.0,\"confidence\":\"high|medium|low\"}, "
            "where x_ratio and y_ratio are normalized coordinates (0.0 to 1.0) inside this image."
        )
        messages = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"Target menu path: {target_desc}"},
                    {"type": "image_url", "image_url": {"url": shot_res["data_url"]}},
                ],
            },
        ]

        if self._custom_caller is not None:
            caller = self._custom_caller
        else:
            from jiuwenswarm.genesis_workbench.vision_ocr import _page_vision_caller

            caller = _page_vision_caller

        t0 = time.monotonic()
        try:
            raw_reply = await asyncio.wait_for(
                asyncio.to_thread(caller, messages),
                timeout=min(15.0, max(2.0, remaining_deadline_s)),
            )
        except WorkbenchError as exc:
            log_nav_diag(self._diag_context, "nav_vision", status="unavailable", code=exc.code, ms=int((time.monotonic() - t0) * 1000))
            return None
        except Exception as exc:
            log_nav_diag(self._diag_context, "nav_vision", status="error", exc=type(exc).__name__, ms=int((time.monotonic() - t0) * 1000))
            return None

        parsed = _parse_vision_response(raw_reply)
        if parsed is None or parsed["action"] == "none":
            log_nav_diag(self._diag_context, "nav_vision", status="no_match", ms=int((time.monotonic() - t0) * 1000))
            return None

        action = parsed["action"]
        resolved_scan = scan
        candidate: Candidate | None = None

        # 1. Prefer mapping visual coordinates back to a safe DOM candidate (rect hit -> elementFromPoint).
        if parsed["x_ratio"] is not None and parsed["y_ratio"] is not None:
            try:
                clip_w = float(shot_clip.get("width", 1280))
                clip_h = float(shot_clip.get("height", 800))
                px = float(shot_clip.get("x", 0)) + parsed["x_ratio"] * clip_w if clip_w > 0 else -1.0
                py = float(shot_clip.get("y", 0)) + parsed["y_ratio"] * clip_h if clip_h > 0 else -1.0
            except (TypeError, ValueError):
                px = py = -1.0
            if px >= 0.0 and py >= 0.0:
                candidate = _find_rect_hit(scan, px, py)
                if candidate is None:
                    pt_scan, _ = await primitives.scan(target[-1], point={"x": px, "y": py})
                    if pt_scan is not None:
                        # Always adopt the fresh scan generation because scan(point) overwrote
                        # the browser's candidate registry; keeps label fallback from STALE_SCAN.
                        resolved_scan = pt_scan
                        if pt_scan.point_candidate_id:
                            pt_cand = pt_scan.get(pt_scan.point_candidate_id)
                            if pt_cand is not None and not pt_cand.unsafe:
                                candidate = pt_cand

        # 2. Fallback to exact label match in scanned candidates if visual text was recognised.
        if candidate is None and parsed["label"]:
            candidate = _find_label_hit(resolved_scan, parsed["label"], target[:-1])

        if candidate is None or candidate.unsafe:
            log_nav_diag(self._diag_context, "nav_vision", status="unmapped", ms=int((time.monotonic() - t0) * 1000))
            return None
        if resolved_scan is not scan:
            tried_ids = set(project_tried(resolved_scan)) if project_tried else set()
        if candidate.id in tried_ids:
            log_nav_diag(self._diag_context, "nav_vision", status="discarded_repeat", ms=int((time.monotonic() - t0) * 1000))
            return None
        is_synthetic_toggle = candidate.id.endswith(":pt1") and candidate.kind == "toggle" and not candidate.href_path
        is_collapsed_parent = (
            candidate.kind == "toggle"
            and not candidate.href_path
            and not candidate.expanded
            and candidate.visible
            and not is_exact(requested_leaf, candidate.label)
        )
        if action == "open" and (is_synthetic_toggle or is_collapsed_parent):
            action = "expand"
        if action == "expand":
            if not candidate.visible or candidate.expanded:
                log_nav_diag(self._diag_context, "nav_vision", status="discarded_expand", ms=int(
                    (time.monotonic() - t0) * 1000,
                ))
                return None
            log_nav_diag(
                self._diag_context, "nav_vision",
                status="proposed", action="expand", conf=parsed["confidence"], ms=int((time.monotonic() - t0) * 1000),
            )
            return VisionNavProposal(action="expand", candidate=candidate, scan=resolved_scan, confidence=parsed["confidence"])

        if squash_label(candidate.label) in rejected_labels:
            log_nav_diag(self._diag_context, "nav_vision", status="discarded_rejected", ms=int((time.monotonic() - t0) * 1000))
            return None
        if contrast_conflict(requested_leaf, candidate.label):
            log_nav_diag(self._diag_context, "nav_vision", status="discarded_contrast", ms=int((time.monotonic() - t0) * 1000))
            return None
        log_nav_diag(
            self._diag_context, "nav_vision",
            status="proposed", action="open", conf=parsed["confidence"], ms=int((time.monotonic() - t0) * 1000),
        )
        return VisionNavProposal(action="open", candidate=candidate, scan=resolved_scan, confidence=parsed["confidence"])
