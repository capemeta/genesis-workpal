# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Python-side wrapper over the three browser primitives (scan / act / verify)."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from jiuwenswarm.genesis_workbench.navigation.models import Candidate, ScanResult
from jiuwenswarm.genesis_workbench.page_observation import Baseline

# (tool_name, ui_label, arguments) -> (ok, parsed_payload)
NavCall = Callable[[str, str, dict[str, Any]], Awaitable[tuple[bool, dict[str, Any]]]]


class BrowserPrimitives:
    """Thin, strategy-free adapter. Every browser interaction of the engine goes through it."""

    def __init__(self, call: NavCall) -> None:
        self._call = call

    async def baseline_seq(self) -> int | Baseline:
        """Network-ring sequence before the first interaction (contract invariant I-1)."""
        ok, payload = await self._call("workbench_list_apis", "检查页面接口基线", {})
        if ok and isinstance(payload.get("baseline"), Baseline):
            return payload["baseline"]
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
        expected: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if type(scan.stats.get("nav_binding_version")) is not int or scan.stats["nav_binding_version"] != 1:
            return {"ok": False, "error": "NAVIGATION_BINDING_UNSUPPORTED", "dispatched": False}
        args: dict[str, Any] = {
            "generation": scan.generation,
            "candidate_id": candidate.id,
            "via": via,
            "kind_hint": kind_hint or candidate.kind,
            "expected": expected or {
                "href_path": candidate.href_path or "", "labels": [candidate.label], "known_href_paths": [],
            },
        }
        if expect_list_api:
            args["expect_list_api"] = True
        ok, payload = await self._call("workbench_nav_act", label, args)
        result = dict(payload)
        result["ok"] = bool(
            ok and payload.get("ok") is True and not payload.get("error")
            and payload.get("dispatched") is not False and not payload.get("unsafe_effect")
        )
        if payload.get("ok") is True and payload.get("dispatched") is False:
            result.pop("dispatched")
        if not result["ok"] and not result.get("error"):
            result["error"] = "NAV_ACT_FAILED"
        if result["ok"] or result.get("error") == "NAVIGATION_NO_EFFECT":
            token = result.get("action_id")
            if not isinstance(token, str) or not token.strip() or len(token) > 128:
                return {"ok": False, "error": "NAVIGATION_RECEIPT_INVALID", "dispatched": True}
        return result

    async def verify(self, expected: dict[str, Any], *, action_id: str) -> dict[str, Any]:
        ok, payload = await self._call(
            "workbench_nav_verify", "核对到达页面", {"expected": expected, "action_id": action_id},
        )
        if not ok or payload.get("error"):
            return {"error": payload.get("error") or "VERIFY_FAILED"}
        if (
            payload.get("action_id") != action_id
            or not isinstance(payload.get("signals"), list)
            or not isinstance(payload.get("contradictions"), list)
        ):
            return {"error": "NAVIGATION_RECEIPT_INVALID"}
        return payload

    async def shot(self, clip: dict[str, int] | None = None) -> dict[str, Any]:
        args: dict[str, Any] = {"clip": clip} if isinstance(clip, dict) else {}
        ok, payload = await self._call("workbench_nav_shot", "截取页面导航区", args)
        result = dict(payload)
        result["ok"] = bool(ok and payload.get("ok") is True and isinstance(payload.get("data_url"), str))
        return result
