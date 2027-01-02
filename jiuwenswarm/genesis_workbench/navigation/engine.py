# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Navigation engine: resolve a menu path against the live page and open it safely.
Strategies in this milestone (M1): exact, structural (word-form containment guarded by
contrast words) and an interim single model repair that is never allowed to cross a
contrast word. The browser only reports; every decision is made here.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from jiuwenswarm.genesis_workbench.navigation.ask import (
    NavTokenStore,
    build_option_dicts_from_candidates,
)
from jiuwenswarm.genesis_workbench.navigation.diag import log_nav_diag
from jiuwenswarm.genesis_workbench.navigation.landing import grade_landing
from jiuwenswarm.genesis_workbench.navigation.matching import is_exact, path_matches, squash_label
from jiuwenswarm.genesis_workbench.navigation.memory import (
    NavFingerprint,
    NavigationAttempts,
    NavMemoryEntry,
    NavMemoryStore,
    fingerprint_matches_candidate,
)
from jiuwenswarm.genesis_workbench.navigation.models import Candidate, FailureClass, NavResult, ScanResult
from jiuwenswarm.genesis_workbench.navigation.policy import (
    Tier,
    contrast_conflict,
    grade_match,
    is_contrast_near,
)
from jiuwenswarm.genesis_workbench.navigation.primitives import BrowserPrimitives
from jiuwenswarm.genesis_workbench.page_observation import Baseline, InvalidObservation
from jiuwenswarm.genesis_workbench.navigation.strategies.llm import LlmStrategy
from jiuwenswarm.genesis_workbench.navigation.strategies.vision import VisionStrategy

# (failed_menu, available_menus) -> (matched_menu | None, replaces_remaining)
RepairFn = Callable[[str, list[str]], Awaitable[tuple[str | None, bool]]]

MAX_ROUNDS = 8
_UNSAFE_ACT_ERRORS = frozenset({
    "UNSAFE_ACTION_TARGET", "UNSAFE_WRITE_BLOCKED", "UNSAFE_WRITE_REQUEST_DETECTED", "OUT_OF_SCOPE_NAVIGATION",
    "UNSAFE_DIALOG", "WORKBENCH_PAGE_OUTSIDE_SCOPE", "LINK_REQUIRES_MANUAL_ACTION",
})


@dataclass
class _Resolution:
    kind: str  # found | ambiguous | expand | missing | unsafe | drift
    leaf: Candidate | None = None
    tier: Tier | None = None
    strategy: str = ""
    options: list[Candidate] = field(default_factory=list)


@dataclass
class _Run:
    started: float
    deadline: float
    baseline: Baseline | None = None
    rounds: int = 0
    clicks: int = 0
    scans: int = 0
    repair_used: bool = False
    attempts: NavigationAttempts = field(default_factory=NavigationAttempts)
    tried: dict[str, str] = field(default_factory=dict)
    last_scan: ScanResult | None = None
    strategy: str = "exact"
    tier: Tier = Tier.A
    semantic: bool = False
    visual_match: bool = False
    session_confirmed: bool = False
    requested_target: list[str] = field(default_factory=list)
    requested_leaf: str = ""
    memory_entry: NavMemoryEntry | None = None
    active_fingerprint: NavFingerprint | None = None
    memory_state: str = "miss"  # hit | miss | drift | disabled
    memory_rejected: frozenset[str] = field(default_factory=frozenset)
    llm_rounds: int = 0
    llm_elapsed_s: float = 0.0
    vision_rounds: int = 0
    leaf_via_click: bool = False


class NavigationEngine:
    """Resolve and open ``menu_path`` through the browser primitives."""

    def __init__(
        self,
        primitives: BrowserPrimitives,
        *,
        mode: str = "interactive",
        repair: RepairFn | None = None,
        llm_strategy: LlmStrategy | None = None,
        vision_strategy: VisionStrategy | None = None,
        prompt: str = "",
        diag_context: dict[str, str] | None = None,
        budget_s: float = 30.0,
        session_decisions: NavTokenStore | None = None,
        authorized_override: bool = False,
        memory: NavMemoryStore | None = None,
        origin: str = "",
        tab_id: str | None = None,
        expected_fingerprint: NavFingerprint | None = None,
    ) -> None:
        self._prim = primitives
        self._interactive = mode != "unattended"
        # Unattended runs (recipe replay, scheduled flows) only accept exact/fingerprint matches.
        self._repair = repair if self._interactive else None
        self._llm = llm_strategy if self._interactive else None
        self._vision = vision_strategy if self._interactive else None
        self._prompt = str(prompt or "")
        self._diag_context = diag_context
        self._budget_s = float(budget_s)
        self._decisions = session_decisions if self._interactive else None
        self._authorized_override = bool(authorized_override)
        self._memory = memory if self._interactive else None
        self._origin = str(origin or "").strip()
        self._tab_id = str(tab_id or "").strip() or None
        self._expected_fingerprint = expected_fingerprint

    def _new_run(self) -> _Run:
        started = time.monotonic()
        return _Run(started=started, deadline=started + self._budget_s)

    def _rejected_labels(self, run: _Run, failed_label: str) -> frozenset[str]:
        out: set[str] = set(run.memory_rejected)
        if self._decisions is not None:
            out.update(
                self._decisions.rejected_labels_for(
                    run.requested_leaf or failed_label,
                    origin=self._origin,
                    tab_id=self._tab_id,
                ),
            )
        return frozenset(out)

    async def _record_memory_landing_failure(self, run: _Run) -> None:
        if run.memory_entry is None or self._memory is None or not self._origin:
            return
        try:
            await asyncio.to_thread(
                self._memory.record_landing_failure,
                self._origin,
                list(run.requested_target),
            )
        except Exception:
            pass

    # ---- public API -------------------------------------------------------------

    async def navigate(self, menu_path: list[str]) -> NavResult:
        target = [item.strip() for item in menu_path if isinstance(item, str) and item.strip()]
        if not target:
            return NavResult(False, "navigationBlocked", {"error": FailureClass.NOT_PRESENT.value})
        run = self._new_run()
        run.requested_target = list(target)
        run.requested_leaf = target[-1]
        if self._memory is not None and self._origin:
            try:
                run.memory_rejected = frozenset(
                    await asyncio.to_thread(self._memory.rejected_labels, self._origin, list(target)),
                )
            except Exception:
                run.memory_rejected = frozenset()
        if not self._interactive:
            run.memory_state = "disabled"
            run.active_fingerprint = self._expected_fingerprint
        elif self._authorized_override:
            run.memory_state = "disabled"
            # Preserve chosen candidate's fingerprint so duplicate-label siblings without
            # distinct parent paths disambiguate cleanly instead of looping chooseMenu.
            run.active_fingerprint = self._expected_fingerprint
        else:
            confirmed = (
                self._decisions.lookup_confirmed_alias(
                    target,
                    origin=self._origin,
                    tab_id=self._tab_id,
                )
                if self._decisions is not None
                else None
            )
            if confirmed:
                target = confirmed
                run.session_confirmed = True
            elif self._memory is not None and self._origin:
                try:
                    entry = await asyncio.to_thread(self._memory.lookup, self._origin, target)
                except Exception:
                    entry = None
                if entry is not None:
                    target = list(entry.resolved_path)
                    run.memory_entry = entry
                    run.active_fingerprint = entry.fingerprint
                    run.memory_state = "hit"
                else:
                    run.memory_state = "miss"
            else:
                run.memory_state = "disabled"
        try:
            baseline = await self._prim.baseline_seq()
        except InvalidObservation:
            return NavResult(False, "WORKBENCH_QUERY_SCOPE_CHANGED")
        if isinstance(baseline, Baseline):
            run.baseline = baseline
        result = await self._loop(target, run, run.baseline.seq if run.baseline else baseline)
        if result.ok and run.baseline:
            result.meta.update(run.baseline.meta())
        self._log(run, result)
        return result

    # ---- main loop --------------------------------------------------------------

    async def _loop(self, target: list[str], run: _Run, nav_start_seq: int) -> NavResult:
        while run.rounds < MAX_ROUNDS:
            if time.monotonic() >= run.deadline:
                return self._fail(FailureClass.BUDGET_EXCEEDED, run.last_scan, target)
            run.rounds += 1
            scan, raw = await self._prim.scan(target[-1])
            run.scans += 1
            if scan is None:
                return self._scan_failure(raw, target)
            run.last_scan = scan
            resolution = self._resolve(scan, target, run)
            if resolution.kind in {"drift", "missing"} and run.memory_entry is not None and self._interactive:
                # Persisted memory drifted (fingerprint changed or candidate vanished):
                # downgrade cleanly to interactive resolution on the original request.
                drifted_leaf = target[-1]
                run.memory_state = "drift"
                run.memory_entry = None
                run.active_fingerprint = None
                target = list(run.requested_target)
                if scan.stats.get("truncated") and squash_label(drifted_leaf) != squash_label(target[-1]):
                    rescan, rescan_raw = await self._prim.scan(target[-1])
                    run.scans += 1
                    if rescan is not None:
                        scan = rescan
                        run.last_scan = scan
                    elif rescan_raw:
                        return self._scan_failure(rescan_raw, target)
                resolution = self._resolve(scan, target, run)

            if resolution.kind == "drift":
                return self._fail(FailureClass.FINGERPRINT_DRIFT, scan, target, options=resolution.options)
            if resolution.kind == "unsafe":
                return self._fail(FailureClass.UNSAFE, scan, target, error="UNSAFE_ACTION_TARGET")
            if resolution.kind == "ambiguous":
                return self._choose_or_fail(
                    FailureClass.AMBIGUOUS, scan, target, options=resolution.options,
                )
            if resolution.kind == "missing":
                if not self._interactive and run.active_fingerprint is not None:
                    return self._fail(FailureClass.FINGERPRINT_DRIFT, scan, target)
                # S3: bounded candidate-ID LLM loop (<=3 rounds, <=30s, <=120 candidates).
                if (
                    self._llm is not None
                    and not self._authorized_override
                    and scan.candidates
                    and run.llm_rounds < self._llm.max_rounds
                    and run.llm_elapsed_s < self._llm.max_budget_s
                ):
                    proposal, spent = await self._llm.propose(
                        scan,
                        target=target,
                        requested_leaf=run.requested_leaf or target[-1],
                        prompt=self._prompt,
                        expanded_parents={c.label for c in scan.candidates if c.id in run.tried},
                        tried_ids=set(run.tried),
                        rejected_labels=self._rejected_labels(run, target[-1]),
                        rounds_used=run.llm_rounds,
                        elapsed_s=run.llm_elapsed_s,
                        remaining_deadline_s=run.deadline - time.monotonic(),
                    )
                    run.llm_rounds += 1
                    run.llm_elapsed_s += spent
                    if proposal is not None:
                        if proposal.action == "expand":
                            step = await self._expand_parent(scan, proposal.candidate, run)
                            if step is not None:
                                return step
                            continue
                        cand = proposal.candidate
                        cand_target = [*cand.path, cand.label] if cand.path else [*target[:-1], cand.label]
                        run.semantic = not is_exact(run.requested_leaf or target[-1], cand.label)
                        run.strategy = "llm_repair"
                        run.tier = Tier.C if run.semantic else Tier.A
                        if not cand.visible:
                            step = await self._reveal(scan, cand, cand_target, run, nav_start_seq)
                            if step is not None:
                                return step
                            target = cand_target
                            continue
                        return await self._open_leaf(scan, cand, cand_target, run, nav_start_seq)
                elif self._llm is None:
                    adopted = await self._try_repair(scan, target, run)
                    if adopted is not None:
                        target = adopted
                        continue

                # S4: visual fallback (interactive only, strictly governed by WORKPAL_PAGE_VISION).
                contrast_near = [
                    c for c in scan.candidates
                    if not c.unsafe and target and is_contrast_near(target[-1], c.label)
                ]
                if (
                    self._vision is not None
                    and self._interactive
                    and not self._authorized_override
                    and (not scan.has_menu_structure or not contrast_near)
                    and run.vision_rounds < self._vision.max_rounds
                    and self._vision.is_available()
                ):
                    v_prop = await self._vision.propose(
                        self._prim,
                        scan,
                        target=target,
                        requested_leaf=run.requested_leaf or target[-1],
                        expanded_parents=set(),
                        tried_ids=set(run.tried),
                        project_tried=run.attempts.project,
                        rejected_labels=self._rejected_labels(run, target[-1]),
                        rounds_used=run.vision_rounds,
                        remaining_deadline_s=run.deadline - time.monotonic(),
                    )
                    run.vision_rounds += 1
                    if v_prop is not None:
                        run.last_scan = v_prop.scan
                        if v_prop.action == "expand":
                            step = await self._expand_parent(v_prop.scan, v_prop.candidate, run)
                            if step is not None:
                                return step
                            continue
                        cand = v_prop.candidate
                        cand_target = [*cand.path, cand.label] if cand.path else [*target[:-1], cand.label]
                        run.visual_match = True
                        run.semantic = not is_exact(run.requested_leaf or target[-1], cand.label)
                        run.strategy = "vision"
                        run.tier = Tier.C
                        if not cand.visible:
                            step = await self._reveal(v_prop.scan, cand, cand_target, run, nav_start_seq)
                            if step is not None:
                                return step
                            target = cand_target
                            continue
                        return await self._open_leaf(v_prop.scan, cand, cand_target, run, nav_start_seq)
                return self._missing(scan, target)
            if resolution.kind == "expand":
                step = await self._expand_parent(scan, resolution.leaf, run)
                if step is not None:
                    return step
                continue

            leaf = resolution.leaf
            assert leaf is not None  # resolution.kind == "found" always carries a leaf
            run.strategy, run.tier = resolution.strategy, resolution.tier or Tier.A
            if not leaf.visible:
                step = await self._reveal(scan, leaf, target, run, nav_start_seq)
                if step is not None:
                    return step
                continue
            return await self._open_leaf(scan, leaf, target, run, nav_start_seq)
        return self._fail(FailureClass.BUDGET_EXCEEDED, run.last_scan, target)

    # ---- resolution -------------------------------------------------------------

    def _narrow(
        self,
        candidates: list[Candidate],
        parents: list[str],
        *,
        scan: ScanResult | None = None,
        run: _Run | None = None,
    ) -> list[Candidate]:
        """Prefer candidates whose owner chain matches the parents the user named.

        B02: When explicit parents are requested, never fall back to a candidate whose
        observed owner chain explicitly belongs to a different parent menu, unless
        LLM/Vision already semantically mapped and expanded that alternate parent and
        none of the requested parent names exist on the page.
        """
        if not candidates or not parents:
            return candidates
        strong = [c for c in candidates if c.path and path_matches(c.path, parents)]
        if strong:
            return strong
        requested_parent_exists = bool(
            scan is not None
            and any(
                not c.unsafe and is_exact(p, c.label)
                for p in parents
                for c in scan.candidates
            )
        )
        semantic_expanded = bool(
            run is not None
            and (run.llm_rounds > 0 or run.vision_rounds > 0)
            and not requested_parent_exists
        )
        out: list[Candidate] = []
        for c in candidates:
            if not c.path:
                out.append(c)
            elif semantic_expanded and scan and run:
                owners = scan.ancestors(c)
                if not owners and not c.parent_id:
                    # Older scans report only a path. Require one exact owner in the same frame.
                    owners = [
                        a for a in scan.candidates
                        if a.frame == c.frame and a.frame_scope == c.frame_scope
                        and (*a.path, a.label) == tuple(c.path)
                    ]
                    if len(owners) != 1:
                        continue
                if any(a.id in run.tried for a in owners):
                    out.append(c)
        return out

    def _resolve(self, scan: ScanResult, target: list[str], run: _Run) -> _Resolution:
        run.tried = run.attempts.project(scan)
        leaf_label, parents = target[-1], target[:-1]
        exact = [c for c in scan.candidates if is_exact(leaf_label, c.label)]
        safe_exact = [c for c in exact if not c.unsafe]
        if exact and not safe_exact:
            return _Resolution("unsafe")

        if run.active_fingerprint is not None and safe_exact:
            fp_matched = [c for c in safe_exact if fingerprint_matches_candidate(run.active_fingerprint, c)]
            narrowed_fp = self._narrow(fp_matched, parents, scan=scan, run=run)
            if len(narrowed_fp) == 1:
                strat = (
                    "memory" if run.memory_entry is not None
                    else ("user_choice" if self._authorized_override else "exact")
                )
                return _Resolution("found", narrowed_fp[0], Tier.A, strat)
            if len(narrowed_fp) > 1:
                return _Resolution("ambiguous", options=narrowed_fp)
            has_unexpanded_parent = any(
                c.visible and not c.unsafe and not c.expanded
                and c.id not in run.tried
                and is_exact(p, c.label)
                for p in parents
                for c in scan.candidates
            )
            if not (self._authorized_override and has_unexpanded_parent):
                return _Resolution("drift", options=self._narrow(safe_exact, parents, scan=scan, run=run))
            safe_exact = []

        narrowed = self._narrow(safe_exact, parents, scan=scan, run=run)
        # P0-6: when user named explicit parent(s) and the only visible exact leaf sits under
        # a different parent while the requested parent is visible & unexpanded, expand the
        # requested parent first instead of auto-clicking the wrong parent's duplicate leaf.
        if (
            len(narrowed) == 1
            and parents
            and narrowed[0].path
            and not path_matches(narrowed[0].path, parents)
        ):
            has_unexpanded_requested_parent = any(
                c.visible and not c.unsafe and not c.expanded
                and c.id not in run.tried
                and is_exact(p, c.label)
                for p in parents
                for c in scan.candidates
            )
            if has_unexpanded_requested_parent:
                narrowed = []
        if len(narrowed) == 1:
            if (run.semantic or run.visual_match or run.memory_state == "drift") and self._interactive and not self._authorized_override:
                strat = "vision" if run.visual_match else ("llm_repair" if run.semantic else "memory_drift")
                return _Resolution("found", narrowed[0], Tier.C, strat)
            strat = "session_confirmed" if run.session_confirmed else ("user_choice" if self._authorized_override else "exact")
            return _Resolution("found", narrowed[0], Tier.A, strat)
        if len(narrowed) > 1:
            return _Resolution("ambiguous", options=narrowed)

        if self._interactive and not self._authorized_override and run.active_fingerprint is None:
            rejected = self._rejected_labels(run, leaf_label)
            near = [
                c for c in scan.candidates
                if not c.unsafe
                and squash_label(c.label) not in rejected
                and grade_match(leaf_label, c.label) is Tier.B
            ]
            near = self._narrow(near, parents, scan=scan, run=run)
            if len(near) == 1:
                tier = Tier.C if run.memory_state == "drift" else Tier.B
                return _Resolution("found", near[0], tier, "structural")
            if len(near) > 1:
                return _Resolution("ambiguous", options=near)

        # Lazily rendered subtrees: the parent is visible and collapsed, its children do not exist yet.
        for depth in range(len(parents) - 1, -1, -1):
            label = parents[depth]
            owners = [
                c for c in scan.candidates
                if c.visible and not c.unsafe and not c.expanded and c.id not in run.tried and is_exact(label, c.label)
            ]
            owners = self._narrow(owners, parents[:depth])
            if len(owners) == 1:
                return _Resolution("expand", owners[0], Tier.A, "exact")
        return _Resolution("missing")

    # ---- steps ------------------------------------------------------------------

    async def _expand_parent(self, scan: ScanResult, owner: Candidate | None, run: _Run) -> NavResult | None:
        assert owner is not None
        res = await self._prim.act(scan, owner, via="click", label=f"展开菜单「{owner.label}」", kind_hint="toggle")
        if res["ok"]:
            run.clicks += 1
            run.attempts.record(scan, owner, "click")
            return None
        return self._act_failure(res, scan, [owner.label])

    async def _reveal(
        self, scan: ScanResult, leaf: Candidate, target: list[str], run: _Run, nav_start_seq: int,
    ) -> NavResult | None:
        ancestors = scan.ancestors(leaf)
        if any(a.unsafe for a in ancestors):
            return self._fail(FailureClass.UNSAFE, scan, target)
        opener = next((a for a in ancestors if a.visible), None)
        if opener is None:
            if leaf.kind == "link" and leaf.href_path:
                return await self._open_leaf(scan, leaf, target, run, nav_start_seq, prefer_goto=True)
            return self._fail(FailureClass.LEAF_NOT_REVEALED, scan, target)
        previous = run.attempts.project(scan).get(opener.id)
        if previous == "hover":
            return self._fail(FailureClass.LEAF_NOT_REVEALED, scan, target)
        # A hidden leaf cannot sit in an expanded group: click first, hover second.
        via = "hover" if previous == "click" else "click"
        res = await self._prim.act(
            scan, opener, via=via, label=f"展开菜单「{opener.label}」", kind_hint="toggle",
        )
        if res["ok"]:
            run.attempts.record(scan, opener, via)
            run.clicks += 1
            return None
        return self._act_failure(res, scan, target)

    async def _open_leaf(
        self, scan: ScanResult, leaf: Candidate, target: list[str], run: _Run, nav_start_seq: int,
        *, prefer_goto: bool = False,
    ) -> NavResult:
        via = "goto" if prefer_goto else "click"
        label = f"进入「{leaf.label}」" if via == "goto" else f"打开菜单「{leaf.label}」"
        expected = {
            "href_path": leaf.href_path or "",
            "labels": [*target[:-1], leaf.label],
            "known_href_paths": [
                c.href_path for c in scan.candidates if c.href_path and c.href_path != leaf.href_path
            ][:200],
        }
        res = await self._prim.act(scan, leaf, via=via, label=label, expect_list_api=True, expected=expected)
        no_effect = (
            not res["ok"] and res.get("error") == "NAVIGATION_NO_EFFECT" and not res.get("unsafe_effect")
            and res.get("dispatched") is not False
        )
        if not res["ok"] and not no_effect:
            if res.get("error") in {"ACTION_FAILED", "NOT_CLICKABLE"} and res.get("dispatched") is True:
                if isinstance(res.get("action_id"), str) and res["action_id"]:
                    await self._prim.verify(expected, action_id=res["action_id"])
            return self._act_failure(res, scan, target)

        action_id = res.get("action_id")
        if not isinstance(action_id, str) or not action_id:
            return self._act_failure({"error": "NAVIGATION_RECEIPT_INVALID"}, scan, target)
        verify = await self._prim.verify(expected, action_id=action_id)
        already_on_target = verify.get("already_on_target") is True
        actual_via = str(res.get("via") or via)
        run.leaf_via_click = not already_on_target and actual_via in {"click", "hover"}
        if run.leaf_via_click:
            run.clicks += 1
        grade, contradiction = grade_landing(verify, res.get("effect"))
        if no_effect and grade not in {"verify_error", "contradiction"}:
            # A read-only check can establish an existing landing. Never issue another action.
            if not already_on_target or (grade != "strong" and (leaf.href_path or grade != "medium")):
                return self._act_failure(res, scan, target)
            res = {**res, "url": res.get("url") or verify.get("url") or ""}

        # Guard against false-positive medium landing when a click on a link with known href_path
        # only toggled a sidebar active class without any actual URL/DOM/API transition.
        effect_dict = res.get("effect") if isinstance(res.get("effect"), dict) else None
        explicitly_no_transition = (
            effect_dict is not None
            and not already_on_target
            and not effect_dict.get("url_changed")
            and not effect_dict.get("doc_replaced")
            and int(effect_dict.get("new_list_api_count") or 0) == 0
        )
        if leaf.href_path and grade in {"medium", "weak"} and explicitly_no_transition:
            await self._record_memory_landing_failure(run)
            return self._fail(
                FailureClass.LANDING_MISMATCH, scan, target, error="LANDING_UNCONFIRMED", dispatch_unverified=True,
            )
        if grade == "verify_error":
            err_code = contradiction or "VERIFY_FAILED"
            klass = (
                FailureClass.BUDGET_EXCEEDED
                if any(tok in err_code for tok in ("TIMEOUT", "BUDGET"))
                else FailureClass.ACT_FAILED
            )
            return self._fail(klass, scan, target, error=err_code, dispatch_unverified=True)
        if grade == "contradiction":
            await self._record_memory_landing_failure(run)
            if contradiction in {"out_of_scope", "unsafe_effect"}:
                error = "OUT_OF_SCOPE_NAVIGATION" if contradiction == "out_of_scope" else "UNSAFE_WRITE_REQUEST_DETECTED"
                return self._fail(FailureClass.UNSAFE, scan, target, error=error, unsafe_effect=True)
            return self._fail(
                FailureClass.LANDING_MISMATCH, scan, target, error=contradiction or "LANDING_MISMATCH",
                dispatch_unverified=True,
            )
        # Tier C (semantic approximation) or effect_only landing with no identifying signal:
        # in interactive mode (when not already relying on persisted memory), pause with
        # confirmMenu (open-then-confirm, D-05) instead of blindly accepting a possible /login redirect.
        needs_confirm = (
            self._interactive
            and not self._authorized_override
            and (
                (run.tier is Tier.C and grade != "none")
                or (grade == "effect_only" and run.memory_entry is None)
            )
        )
        if needs_confirm:
            opened_path = list(leaf.path) if leaf.path else list(target[:-1])
            opened_opt: dict[str, Any] = {
                "label": leaf.label,
                "path": opened_path,
                **({"href_path": leaf.href_path} if leaf.href_path else {}),
                "kind": leaf.kind,
                "frame": leaf.frame,
            }
            alternatives = build_option_dicts_from_candidates(
                scan.candidates,
                exclude_labels=[leaf.label],
            )
            return NavResult(
                False,
                "confirmMenu",
                {
                    "error": "CONFIRM_MENU_REQUIRED",
                    "tier": Tier.C.value,
                    "strategy": run.strategy,
                    "landing": grade,
                    "url": res.get("url"),
                    "nav_start_seq": nav_start_seq or int(res.get("nav_start_seq") or 0),
                    "resolved_menu_path": [*opened_path, leaf.label],
                    "nav_fingerprint": NavFingerprint.from_candidate(leaf).to_dict(),
                    "via_click": run.leaf_via_click,
                    "semantic_repair": run.semantic,
                    "options": [opened_opt],
                    "alternatives": alternatives,
                    "available_menus": scan.visible_labels(),
                },
            )
        # Unattended, memory-hit, or unconfirmed landing with no identifying evidence cannot pass.
        if grade in {"none", "effect_only", "weak"}:
            await self._record_memory_landing_failure(run)
            return self._fail(FailureClass.LANDING_MISMATCH, scan, target, error="LANDING_UNCONFIRMED", dispatch_unverified=True)
        meta: dict[str, Any] = {
            "nav_start_seq": nav_start_seq or int(res.get("nav_start_seq") or 0),
            "resolved_menu_path": [*target[:-1], leaf.label],
            "nav_fingerprint": NavFingerprint.from_candidate(leaf).to_dict(),
            "url": res.get("url"),
            "via_click": run.leaf_via_click,
            "already_on_target": already_on_target,
            "doc_replaced": bool((res.get("effect") or {}).get("doc_replaced")),
            "tier": run.tier.value,
            "strategy": run.strategy,
            "landing": grade,
        }
        if run.tier is Tier.B and run.requested_leaf and squash_label(run.requested_leaf) != squash_label(leaf.label):
            meta["disclosed_match"] = {"requested": run.requested_leaf, "actual": leaf.label}
        if run.memory_entry is not None:
            meta["memory_hit"] = True
            meta["memory_requested_path"] = list(run.requested_target)
            if run.requested_leaf:
                meta["disclosed_match"] = {"requested": run.requested_leaf, "actual": leaf.label}
        if run.session_confirmed:
            meta["session_confirmed"] = True
        if run.semantic:
            meta["semantic_repair"] = True
        if run.visual_match:
            meta["visual_fallback"] = True
        return NavResult(True, "", meta)

    # ---- interim model repair (Tier C open-then-confirm in M2; full ID loop in M4) ----

    async def _try_repair(self, scan: ScanResult, target: list[str], run: _Run) -> list[str] | None:
        if self._repair is None or run.repair_used or self._authorized_override or not scan.visible_labels():
            return None
        run.repair_used = True
        failed = target[-1]
        rejected = self._rejected_labels(run, failed)
        available = [
            lbl for lbl in (
                scan.visible_labels() + [
                    c.label for c in scan.candidates if not c.visible and not c.unsafe
                ][:10]
            )
            if squash_label(lbl) not in rejected
        ]
        if not available:
            return None
        matched, _ = await self._repair(failed, available)
        if not matched or squash_label(matched) in rejected or contrast_conflict(failed, matched):
            return None
        if not any(is_exact(matched, c.label) and not c.unsafe for c in scan.candidates):
            return None
        run.semantic = True
        return [*target[:-1], matched]

    # ---- failures ---------------------------------------------------------------

    def _scan_failure(self, raw: dict[str, Any], target: list[str]) -> NavResult:
        error = str(raw.get("error") or FailureClass.SCAN_FAILED.value)
        failure = (
            FailureClass.BUDGET_EXCEEDED
            if error in {"NAVIGATION_BUDGET_EXCEEDED", "NAVIGATION_TIMEOUT"}
            else FailureClass.SCAN_FAILED
        )
        meta: dict[str, Any] = {"error": error, "failure_class": failure.value}
        if target:
            meta["failed_menu"] = target[-1]
        return NavResult(False, "navigationBlocked", meta)

    def _missing(self, scan: ScanResult, target: list[str]) -> NavResult:
        # "Not present" is only claimed when a menu structure was actually recognised.
        if not (scan.has_menu_structure and scan.candidates):
            return self._fail(FailureClass.PERCEPTION_EMPTY, scan, target)
        contrast_near = [
            c for c in scan.candidates
            if not c.unsafe and target and is_contrast_near(target[-1], c.label)
        ]
        if self._interactive:
            option_dicts = build_option_dicts_from_candidates(
                scan.candidates,
                prioritize=contrast_near,
            )
            if option_dicts:
                return self._fail(
                    FailureClass.NOT_PRESENT,
                    scan,
                    target,
                    reason_override="chooseMenu",
                    tier=Tier.D.value,
                    contrast_conflict=bool(contrast_near),
                    option_dicts=option_dicts,
                )
        return self._fail(FailureClass.NOT_PRESENT, scan, target)

    def _choose_or_fail(
        self,
        failure: FailureClass,
        scan: ScanResult,
        target: list[str],
        *,
        options: list[Candidate],
    ) -> NavResult:
        if self._interactive and options:
            return self._fail(
                failure,
                scan,
                target,
                options=options,
                reason_override="chooseMenu",
                tier=Tier.D.value,
            )
        return self._fail(failure, scan, target, options=options)

    def _act_failure(self, res: dict[str, Any], scan: ScanResult | None, target: list[str]) -> NavResult:
        error = str(res.get("error") or "ACT_FAILED")
        if error in _UNSAFE_ACT_ERRORS:
            klass = FailureClass.UNSAFE
        elif error == "NEW_PAGE_OPENED":
            klass = FailureClass.NEW_PAGE_OPENED
        elif error == "NAVIGATION_NO_EFFECT":
            klass = FailureClass.NO_EFFECT
        elif error in {"NAVIGATION_BUDGET_EXCEEDED", "NAVIGATION_TIMEOUT"}:
            klass = FailureClass.BUDGET_EXCEEDED
        else:
            klass = FailureClass.ACT_FAILED
        extra: dict[str, Any] = {"error": error}
        if res.get("unsafe_effect") is True:
            extra["unsafe_effect"] = True
        if res.get("dispatched") is False:
            extra["dispatched"] = False
        elif error != "UNSAFE_WRITE_BLOCKED":
            # A missing or unreadable receipt cannot prove that no input was sent.
            extra["dispatch_unverified"] = True
        if isinstance(res.get("reason"), str) and res["reason"]:
            extra["reason"] = res["reason"][:80]
        changed_keys = res.get("changed_keys")
        if isinstance(changed_keys, list):
            extra["changed_keys"] = [str(key)[:40] for key in changed_keys[:8]]
        return self._fail(klass, scan, target, **extra)

    def _fail(
        self,
        failure: FailureClass,
        scan: ScanResult | None,
        target: list[str],
        *,
        error: str | None = None,
        options: list[Candidate] | None = None,
        option_dicts: list[dict[str, Any]] | None = None,
        reason_override: str | None = None,
        **extra: Any,
    ) -> NavResult:
        meta: dict[str, Any] = {
            "error": error or failure.value,
            "failure_class": failure.value,
            "failed_menu": target[-1] if target else "",
        }
        if scan is not None:
            meta["available_menus"] = scan.visible_labels()
            meta["scan_stats"] = {
                key: scan.stats.get(key) for key in ("candidates", "visible", "collapsed", "clusters", "frames")
            }
        if option_dicts is not None:
            meta["options"] = option_dicts[:12]
        elif options:
            meta["options"] = [
                {
                    "id": c.id,
                    "label": c.label,
                    "path": list(c.path),
                    **({"href_path": c.href_path} if c.href_path else {}),
                    "kind": c.kind,
                    "frame": c.frame,
                }
                for c in options[:12]
            ]
        meta.update(extra)
        return NavResult(False, reason_override or "navigationBlocked", meta)

    # ---- diagnostics ------------------------------------------------------------

    def _log(self, run: _Run, result: NavResult) -> None:
        stats = run.last_scan.stats if run.last_scan else {}
        log_nav_diag(
            self._diag_context, "nav_engine",
            ok=int(result.ok), strategy=result.meta.get("strategy") or run.strategy, tier=result.meta.get("tier") or "-",
            failure=result.meta.get("failure_class") or "-", landing=result.meta.get("landing") or "-",
            memory=run.memory_state,
            rounds=run.rounds, scans=run.scans, clicks=run.clicks,
            llm_rounds=run.llm_rounds, vision_rounds=run.vision_rounds,
            candidates=stats.get("candidates"), visible=stats.get("visible"), collapsed=stats.get("collapsed"),
            clusters=stats.get("clusters"), frames=stats.get("frames"),
            mode="interactive" if self._interactive else "unattended",
            ms=int((time.monotonic() - run.started) * 1000),
        )
