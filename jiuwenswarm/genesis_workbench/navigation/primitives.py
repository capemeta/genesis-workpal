# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Python-side wrapper over the three browser primitives (scan / act / verify)."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from jiuwenswarm.genesis_workbench.navigation.models import Candidate, ScanResult

# (tool_name, ui_label, arguments) -> (ok, parsed_payload)
NavCall = Callable[[str, str, dict[str, Any]], Awaitable[tuple[bool, dict[str, Any]]]]


class BrowserPrimitives:
    """Thin, strategy-free adapter. Every browser interaction of the engine goes through it."""

    def __init__(self, call: NavCall) -> None:
        self._call = call

    async def baseline_seq(self) -> int:
        """Network-ring sequence before the first interaction (contract invariant I-1)."""
        ok, payload = await self._call("workbench_list_apis", "检查页面接口基线", {})
        seq = payload.get("seq") if ok else None
        return seq if isinstance(seq, int) and not isinstance(seq, bool) else 0

    async def scan(
        self,
        query: str,
        *,
        point: dict[str, float] | None = None,
    ) -> tuple[ScanResult | None, dict[str, Any]]:
        args: dict[str, Any] = {"query": query, "include_collapsed": True}
        if isinstance(point, dict) and "x" in point and "y" in point:
            args["point"] = {"x": float(point["x"]), "y": float(point["y"])}
        ok, payload = await self._call(
            "workbench_nav_scan", "识别页面菜单", args,
        )
        if not ok:
            return None, payload
        parsed = ScanResult.from_payload(payload)
        return parsed, payload if parsed is None else {}

    async def act(
        self,
        scan: ScanResult,
        candidate: Candidate,
        *,
        via: str,
        label: str,
        expect_list_api: bool = False,
        kind_hint: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "generation": scan.generation,
            "candidate_id": candidate.id,
            "via": via,
            "kind_hint": kind_hint or candidate.kind,
        }
        if expect_list_api:
            args["expect_list_api"] = True
        ok, payload = await self._call("workbench_nav_act", label, args)
        result = dict(payload)
        result["ok"] = bool(ok and payload.get("ok") is not False and not payload.get("error"))
        return result

    async def verify(self, expected: dict[str, Any]) -> dict[str, Any]:
        ok, payload = await self._call("workbench_nav_verify", "核对到达页面", {"expected": expected})
        return payload if ok else {"signals": [], "contradictions": [], "error": payload.get("error") or "VERIFY_FAILED"}

    async def shot(self, clip: dict[str, int] | None = None) -> dict[str, Any]:
        args: dict[str, Any] = {"clip": clip} if isinstance(clip, dict) else {}
        ok, payload = await self._call("workbench_nav_shot", "截取页面导航区", args)
        result = dict(payload)
        result["ok"] = bool(ok and payload.get("ok") is True and isinstance(payload.get("data_url"), str))
        return result
