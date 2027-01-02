"""Cold-start the HTTP admission layer against the isolated test workspace."""

import asyncio
import json
from pathlib import Path
import sys

import httpx
import pytest

from jiuwenswarm.genesis_workbench import reload_operations as ro
from tests.unit_tests.genesis_workbench import test_workbench_execution_acceptance as acceptance


async def replay(root: Path, owner: str, origin: str, payload: dict) -> None:
    with pytest.MonkeyPatch.context() as patch:
        fixture = acceptance.runtime_fixture(root.parent, patch, origin=origin)
        fixture.owner = owner
        execution = fixture.bridge.execution
        policy = ro.ReloadPolicy(execution.owner, {"orders": "synthetic"}, lambda _: True, lambda _: False)
        service = ro.ReloadOperations(root, policy)
        service.recover()
        execution.reload_operations = service
        ref = service.pending_reference(owner, "orders")
        assert ref is not None and ref.wb_session_id == payload["wb_session_id"]
        attempts = []

        async def unexpected_dispatch(request, session_id):
            attempts.append(session_id)
            yield "event: unexpected_dispatch\ndata: {}\n\n"

        patch.setattr(fixture.bridge, "_stream_session_turn", unexpected_dispatch)
        transport = httpx.ASGITransport(app=fixture.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            other = await acceptance.bind(client, "wb_second", tab=acceptance.TAB_B)
            for body in (payload, {**payload, **other, "turn_request_id": "read-other-tab"}):
                response = await client.post(acceptance.API + "/turn", json=body)
                assert "event: turn.incomplete" in response.text and ro.UNVERIFIED in response.text
                assert ref.operation_id in response.text and not attempts


if __name__ == "__main__":
    asyncio.run(replay(Path(sys.argv[1]), sys.argv[2], sys.argv[3], json.load(sys.stdin)))
