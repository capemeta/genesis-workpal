"""Turn-local authentication handoff. Only the active turn can resume dispatch."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class HandoffPrompt:
    tab_id: str
    reason_code: str
    availability: str
    deadline: float
    expires_at_ms: int


async def verify_handoff(
    tab_id: str,
    *,
    probe: Callable[[str], Awaitable[dict]],
    authorize: Callable[[], Awaitable[None]],
    wait: Callable[[HandoffPrompt], Awaitable[str]],
    emit: Callable[[str, dict], None],
    attempts: dict[str, int],
    timeout: float,
) -> str:
    """Return a terminal reason or 'verified'. Each check consumes one prompt."""
    deadline = time.monotonic() + timeout
    expires = int((time.time() + timeout) * 1000)
    async with asyncio.timeout(timeout):
        await authorize()
        result = await probe("begin")
        if result.get("state") not in {"sign_in", "verification"}:
            return "unavailable"
        while attempts.get(tab_id, 0) < 3:
            state = result.get("state")
            availability = result.get("availability")
            if availability not in {"visible", "switchable"} or state not in {"sign_in", "verification", "not_ready"}:
                return "unavailable"
            count = attempts.get(tab_id, 0)
            attempts[tab_id] = count + 1
            reason = "still_blocked" if count and state in {"sign_in", "verification"} else state
            approval_id = await wait(HandoffPrompt(tab_id, reason, availability, deadline, expires))
            if not approval_id:
                return "timeout"
            ref = {"approval_id": approval_id}
            emit("handoff.checking", ref)
            await authorize()
            result = await probe("verify")
            if result.get("state") == "identity_unverified":
                return "identity_unverified"
            if result == {"state": "ready", "availability": "visible"}:
                await authorize()
                if time.monotonic() >= deadline:
                    return "timeout"
                if await probe("finish") != {"state": "closed"}:
                    return "unavailable"
                if time.monotonic() >= deadline:
                    return "timeout"
                emit("handoff.verified", ref)
                return "verified"
        return "limit"
