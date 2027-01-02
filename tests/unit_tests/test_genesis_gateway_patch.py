# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for jiuwenswarm.genesis_gateway_patch."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web import web_connect
from agent_gateway.routing.keys import AgentRef, RoutingKey
from jiuwenswarm.genesis_gateway_patch import (
    _is_detached_origin_live,
    install_web_lineage_patch,
)


class _FakeWs:
    """Minimal WebSocket stub compatible with WebChannel routing tables."""

    def __init__(self, label: str, user_id: str | None = None) -> None:
        self.label = label
        self._web_connection_user_id = user_id
        self.closed = False
        self.remote_address = ("127.0.0.1", 50000)

    @property
    def ws_id(self) -> str:
        return str(getattr(self, "_jiuwen_ws_id", ""))


def _make_channel() -> web_connect.WebChannel:
    return web_connect.WebChannel(
        web_connect.WebChannelConfig(host="127.0.0.1", port=0),
        RobotMessageRouter(),
    )


def _rk(session_id: str, user_id: str | None = None) -> RoutingKey:
    return RoutingKey(
        channel_id="web",
        user_id=user_id or "default",
        session_id=session_id,
        app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"),
    )


def _attach_ws(
    channel: web_connect.WebChannel,
    ws: _FakeWs,
    session_ids: list[str],
) -> str:
    """Register ws into channel routing tables and return its assigned ws_id."""
    for sid in session_ids:
        asyncio.run(channel.register_ws(ws, _rk(sid, ws._web_connection_user_id)))
    return ws.ws_id


def _detach_ws(channel: web_connect.WebChannel, ws: _FakeWs) -> None:
    """Simulate socket close + unregister."""
    ws.closed = True
    asyncio.run(channel.unregister_ws(ws))


def test_install_web_lineage_patch_is_idempotent() -> None:
    assert install_web_lineage_patch() is True
    assert install_web_lineage_patch() is True
    assert getattr(web_connect.WebChannel._lineage_peer, "jiuwenswarm_web_lineage_patched", False)
    assert getattr(
        web_connect.WebChannel._remember_detached_origin,
        "jiuwenswarm_web_lineage_patched",
        False,
    )


def test_adopted_lineage_survives_beyond_55s_grace_window(monkeypatch: pytest.MonkeyPatch) -> None:
    assert install_web_lineage_patch() is True
    now = [1000.0]
    monkeypatch.setattr(web_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("jiuwenswarm.genesis_gateway_patch.time.monotonic", lambda: now[0])

    ch = _make_channel()
    ws1 = _FakeWs("ws-1", user_id="u1")
    ws1_id = _attach_ws(ch, ws1, ["sess-1"])

    # Disconnect at t=1000 -> grace window ends at t=1055.
    _detach_ws(ch, ws1)

    # Reconnect at t=1003.5 (within 55s) and adopt ws-1.
    now[0] = 1003.5
    ws2 = _FakeWs("ws-2", user_id="u1")
    _attach_ws(ch, ws2, ["sess-1"])

    assert ch._lineage_peer(ws1_id, "sess-1") is ws2

    # Advance well past the 55s grace window (10 minutes later): stream MUST stay alive.
    now[0] = 1600.0
    assert ch._lineage_peer(ws1_id, "sess-1") is ws2


def test_unclaimed_detached_origin_still_expires_after_55s(monkeypatch: pytest.MonkeyPatch) -> None:
    assert install_web_lineage_patch() is True
    now = [1000.0]
    monkeypatch.setattr(web_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("jiuwenswarm.genesis_gateway_patch.time.monotonic", lambda: now[0])

    ch = _make_channel()
    ws1 = _FakeWs("ws-1", user_id="u1")
    ws1_id = _attach_ws(ch, ws1, ["sess-1"])
    _detach_ws(ch, ws1)

    # Reconnect AFTER 55s grace window: must NOT adopt ws-1.
    now[0] = 1060.0
    ws2 = _FakeWs("ws-2", user_id="u1")
    _attach_ws(ch, ws2, ["sess-1"])

    assert ch._lineage_peer(ws1_id, "sess-1") is None


def test_multi_session_same_tab_isolates_unregistered_session(monkeypatch: pytest.MonkeyPatch) -> None:
    assert install_web_lineage_patch() is True
    now = [1000.0]
    monkeypatch.setattr(web_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("jiuwenswarm.genesis_gateway_patch.time.monotonic", lambda: now[0])

    ch = _make_channel()
    ws1 = _FakeWs("ws-1", user_id="u1")
    ws1_id = _attach_ws(ch, ws1, ["sess-a", "sess-b"])
    _detach_ws(ch, ws1)

    # Page reloads on sess-a only.
    now[0] = 1004.0
    ws2 = _FakeWs("ws-2", user_id="u1")
    _attach_ws(ch, ws2, ["sess-a"])

    # Past 55s: sess-a delivers to ws2, sess-b MUST NOT leak to ws2 until ws2 registers sess-b.
    now[0] = 1200.0
    assert ch._lineage_peer(ws1_id, "sess-a") is ws2
    assert ch._lineage_peer(ws1_id, "sess-b") is None

    # User switches to sess-b on ws2 -> ws2 registers sess-b -> stream resumes cleanly.
    now[0] = 1210.0
    asyncio.run(ch.register_ws(ws2, _rk("sess-b", "u1")))
    assert ch._lineage_peer(ws1_id, "sess-b") is ws2


def test_multi_tab_parallel_distinct_sessions_do_not_cross_bind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert install_web_lineage_patch() is True
    now = [1000.0]
    monkeypatch.setattr(web_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("jiuwenswarm.genesis_gateway_patch.time.monotonic", lambda: now[0])

    ch = _make_channel()
    ws_a1 = _FakeWs("ws-a1", user_id="u1")
    ws_b1 = _FakeWs("ws-b1", user_id="u1")
    ws_a1_id = _attach_ws(ch, ws_a1, ["sess-a"])
    ws_b1_id = _attach_ws(ch, ws_b1, ["sess-b"])

    # Both tabs drop simultaneously.
    now[0] = 1010.0
    _detach_ws(ch, ws_a1)
    _detach_ws(ch, ws_b1)

    # Both tabs reconnect within 55s.
    now[0] = 1014.0
    ws_a2 = _FakeWs("ws-a2", user_id="u1")
    ws_b2 = _FakeWs("ws-b2", user_id="u1")
    _attach_ws(ch, ws_a2, ["sess-a"])
    _attach_ws(ch, ws_b2, ["sess-b"])

    # Long after 55s, each session routes strictly to its own tab's successor.
    now[0] = 1500.0
    assert ch._lineage_peer(ws_a1_id, "sess-a") is ws_a2
    assert ch._lineage_peer(ws_b1_id, "sess-b") is ws_b2
    assert ch._lineage_peer(ws_a1_id, "sess-b") is None
    assert ch._lineage_peer(ws_b1_id, "sess-a") is None


def test_multi_tab_same_session_ambiguous_disconnect_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert install_web_lineage_patch() is True
    now = [1000.0]
    monkeypatch.setattr(web_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("jiuwenswarm.genesis_gateway_patch.time.monotonic", lambda: now[0])

    ch = _make_channel()
    ws_a = _FakeWs("ws-a", user_id="u1")
    ws_b = _FakeWs("ws-b", user_id="u1")
    ws_a_id = _attach_ws(ch, ws_a, ["sess-shared"])
    ws_b_id = _attach_ws(ch, ws_b, ["sess-shared"])

    now[0] = 1010.0
    _detach_ws(ch, ws_a)
    _detach_ws(ch, ws_b)

    # Ambiguous (2 detached origins for same session): must refuse to guess.
    now[0] = 1015.0
    ws_new = _FakeWs("ws-new", user_id="u1")
    _attach_ws(ch, ws_new, ["sess-shared"])

    assert ch._lineage_peer(ws_a_id, "sess-shared") is None
    assert ch._lineage_peer(ws_b_id, "sess-shared") is None


def test_different_user_cannot_adopt_detached_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    assert install_web_lineage_patch() is True
    now = [1000.0]
    monkeypatch.setattr(web_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("jiuwenswarm.genesis_gateway_patch.time.monotonic", lambda: now[0])

    ch = _make_channel()
    ws1 = _FakeWs("ws-1", user_id="user-a")
    ws1_id = _attach_ws(ch, ws1, ["sess-1"])
    _detach_ws(ch, ws1)

    now[0] = 1005.0
    ws_other = _FakeWs("ws-other", user_id="user-b")
    _attach_ws(ch, ws_other, ["sess-1"])

    assert ch._lineage_peer(ws1_id, "sess-1") is None


def test_multi_hop_reconnect_chain_survives_across_multiple_55s_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert install_web_lineage_patch() is True
    now = [1000.0]
    monkeypatch.setattr(web_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("jiuwenswarm.genesis_gateway_patch.time.monotonic", lambda: now[0])

    ch = _make_channel()
    ws1 = _FakeWs("ws-1", user_id="u1")
    ws1_id = _attach_ws(ch, ws1, ["sess-1"])
    _detach_ws(ch, ws1)

    # First reconnect at t=1005.
    now[0] = 1005.0
    ws2 = _FakeWs("ws-2", user_id="u1")
    ws2_id = _attach_ws(ch, ws2, ["sess-1"])
    assert ch._lineage_peer(ws1_id, "sess-1") is ws2

    # Second disconnect at t=1120 (well past ws-1's original 55s window!).
    # ws-1 MUST NOT be prematurely pruned while ws-2 is in its fresh 55s window.
    now[0] = 1120.0
    _detach_ws(ch, ws2)
    assert ws1_id in ch._detached_origins
    assert ws2_id in ch._detached_origins
    assert ch._lineage_peer(ws1_id, "sess-1") is None

    # Second reconnect at t=1125 -> ws-3 adopts ws-2.
    now[0] = 1125.0
    ws3 = _FakeWs("ws-3", user_id="u1")
    _attach_ws(ch, ws3, ["sess-1"])

    # Long after both 55s windows, ws-1 -> ws-2 -> ws-3 STILL delivers cleanly.
    now[0] = 1500.0
    assert ch._lineage_peer(ws1_id, "sess-1") is ws3


def test_multi_hop_successor_registered_before_previous_disconnect_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ws-3 connects before ws-2 finishes unregister_ws, ws-1 -> ws-2 -> ws-3 still holds."""
    assert install_web_lineage_patch() is True
    now = [1000.0]
    monkeypatch.setattr(web_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("jiuwenswarm.genesis_gateway_patch.time.monotonic", lambda: now[0])

    ch = _make_channel()
    ws1 = _FakeWs("ws-1", user_id="u1")
    ws1_id = _attach_ws(ch, ws1, ["sess-1"])
    _detach_ws(ch, ws1)

    now[0] = 1005.0
    ws2 = _FakeWs("ws-2", user_id="u1")
    _attach_ws(ch, ws2, ["sess-1"])

    # At t=1120 (> 55s after ws-1), ws-3 connects BEFORE ws-2's teardown runs.
    now[0] = 1120.0
    ws3 = _FakeWs("ws-3", user_id="u1")
    _attach_ws(ch, ws3, ["sess-1"])

    now[0] = 1120.5
    _detach_ws(ch, ws2)

    now[0] = 1500.0
    assert ch._lineage_peer(ws1_id, "sess-1") is ws3


def test_dead_adopted_chain_is_pruned_after_grace_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert install_web_lineage_patch() is True
    now = [1000.0]
    monkeypatch.setattr(web_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("jiuwenswarm.genesis_gateway_patch.time.monotonic", lambda: now[0])

    ch = _make_channel()
    ws1 = _FakeWs("ws-1", user_id="u1")
    ws1_id = _attach_ws(ch, ws1, ["sess-1"])
    _detach_ws(ch, ws1)

    now[0] = 1005.0
    ws2 = _FakeWs("ws-2", user_id="u1")
    ws2_id = _attach_ws(ch, ws2, ["sess-1"])

    # ws2 drops at t=1120 and never reconnects.
    now[0] = 1120.0
    _detach_ws(ch, ws2)
    assert _is_detached_origin_live(ch, ws1_id, now[0]) is True

    # After t=1180 (> 1120 + 55), both ws-1 and ws-2 are dead and pruned on next disconnect.
    now[0] = 1180.0
    assert _is_detached_origin_live(ch, ws1_id, now[0]) is False
    assert _is_detached_origin_live(ch, ws2_id, now[0]) is False

    ws_other = _FakeWs("ws-other", user_id="u2")
    ws_other_id = _attach_ws(ch, ws_other, ["sess-other"])
    _detach_ws(ch, ws_other)

    assert ws1_id not in ch._detached_origins
    assert ws2_id not in ch._detached_origins
    assert ws_other_id in ch._detached_origins


def test_capacity_eviction_prefers_unclaimed_over_active_adopted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert install_web_lineage_patch() is True
    now = [1000.0]
    monkeypatch.setattr(web_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("jiuwenswarm.genesis_gateway_patch.time.monotonic", lambda: now[0])
    monkeypatch.setattr(web_connect, "_WEB_DETACHED_ORIGINS_KEPT", 3)

    ch = _make_channel()
    # Active adopted chain ws-1 -> ws-2.
    ws1 = _FakeWs("ws-1", user_id="u1")
    ws1_id = _attach_ws(ch, ws1, ["sess-1"])
    _detach_ws(ch, ws1)

    now[0] = 1002.0
    ws2 = _FakeWs("ws-2", user_id="u1")
    _attach_ws(ch, ws2, ["sess-1"])

    # Fill remaining capacity with unclaimed live detached origins inside 55s window.
    for idx in range(3):
        now[0] += 1.0
        ws_tmp = _FakeWs(f"ws-unclaimed-{idx}", user_id=f"u-tmp-{idx}")
        _attach_ws(ch, ws_tmp, [f"sess-tmp-{idx}"])
        _detach_ws(ch, ws_tmp)

    assert len(ch._detached_origins) <= 3
    # Active adopted origin ws-1 must survive while older unclaimed entry was evicted.
    assert ws1_id in ch._detached_origins
    assert ch._lineage_peer(ws1_id, "sess-1") is ws2


def test_gateway_entry_installs_lineage_patch_before_gateway_main(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.channels.desktop import gateway_entry

    call_order: list[str] = []
    monkeypatch.setattr(gateway_entry, "configure_gateway_environment", lambda: call_order.append("env"))
    monkeypatch.setattr("jiuwenswarm.common.utils.prepare_local_gateway_config", lambda env: call_order.append("cfg"))
    monkeypatch.setattr(
        "jiuwenswarm.genesis_updates.isolation.configure_isolation_env",
        lambda env: call_order.append("iso"),
    )
    monkeypatch.setattr(
        "jiuwenswarm.genesis_gateway_patch.install_web_lineage_patch",
        lambda: call_order.append("lineage_patch") or True,
    )
    fake_app_gateway = SimpleNamespace(main=MagicMock(side_effect=lambda: call_order.append("gateway_main")))
    monkeypatch.setitem(__import__("sys").modules, "agent_gateway.app_gateway", fake_app_gateway)

    gateway_entry.main()

    assert call_order == ["env", "cfg", "iso", "lineage_patch", "gateway_main"]
