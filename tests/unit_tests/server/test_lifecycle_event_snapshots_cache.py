"""Unit tests for read-only event_snapshots() caching in lifecycle.py."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from jiuwenswarm.common import paths as common_paths
from jiuwenswarm.server.runtime.session import lifecycle as lc


@pytest.fixture
def isolated_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True)
    monkeypatch.setattr(lc, "get_agent_root_dir", lambda: root)
    monkeypatch.setattr(lc, "get_agent_sessions_dir", lambda: root / "sessions")
    monkeypatch.setattr(common_paths, "get_lifecycle_dir", lambda: root / "lifecycle")
    lc.invalidate_event_snapshots_cache()
    yield root
    lc.invalidate_event_snapshots_cache()


def test_event_snapshots_hits_cache_when_unchanged(
    isolated_lifecycle: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lc.begin("session", "sess_1", "archive")
    lc.complete("session", "sess_1")

    reads = 0
    real_read_json = lc.read_json

    def counting_read_json(path: Path) -> dict:
        nonlocal reads
        reads += 1
        return real_read_json(path)

    monkeypatch.setattr(lc, "read_json", counting_read_json)

    first = lc.event_snapshots()
    assert len(first) == 1
    assert first[0]["payload"]["session_id"] == "sess_1"
    assert reads == 1

    # Mutating the returned object must not corrupt the cached copy.
    first[0]["payload"]["session_id"] = "tampered"

    second = lc.event_snapshots()
    assert reads == 1  # Zero disk reads on cache hit.
    assert second[0]["payload"]["session_id"] == "sess_1"


def test_event_snapshots_invalidates_immediately_on_lifecycle_write(
    isolated_lifecycle: Path,
) -> None:
    lc.begin("session", "sess_1", "archive")
    snap1 = lc.event_snapshots()
    assert len(snap1) == 1
    assert snap1[0]["completed"] is False

    lc.complete("session", "sess_1")
    snap2 = lc.event_snapshots()
    assert len(snap2) == 1
    assert snap2[0]["completed"] is True


def test_event_snapshots_detects_external_archive_dir_and_file_changes(
    isolated_lifecycle: Path,
) -> None:
    lc.begin("session", "sess_1", "archive")
    lc.complete("session", "sess_1")
    snap1 = lc.event_snapshots()
    assert snap1[0]["payload"]["execution_blocked"] is False

    # Simulate an external process moving the session into sessions_archived.
    archived_dir = isolated_lifecycle / "sessions_archived" / "sess_1"
    archived_dir.mkdir(parents=True)
    snap2 = lc.event_snapshots()
    assert snap2[0]["payload"]["execution_blocked"] is True

    # Simulate an external process creating a brand-new lifecycle file via rename.
    res_dir = isolated_lifecycle / "lifecycle" / "resources"
    raw = (res_dir / "session_sess_1.json").read_text(encoding="utf-8").replace("sess_1", "sess_2")
    tmp_file = res_dir / ".ext.tmp"
    tmp_file.write_text(raw, encoding="utf-8")
    os.replace(tmp_file, res_dir / "session_sess_2.json")

    snap3 = lc.event_snapshots()
    sids = {item["payload"]["session_id"] for item in snap3}
    assert sids == {"sess_1", "sess_2"}


def test_event_snapshots_fallback_ttl_reuses_unchanged_file_cache(
    isolated_lifecycle: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lc.begin("session", "sess_1", "archive")
    lc.complete("session", "sess_1")

    reads = 0
    real_read_json = lc.read_json

    def counting_read_json(path: Path) -> dict:
        nonlocal reads
        reads += 1
        return real_read_json(path)

    monkeypatch.setattr(lc, "read_json", counting_read_json)

    clock = {"now": 100.0}
    monkeypatch.setattr(lc.time, "monotonic", lambda: clock["now"])

    lc.event_snapshots()
    assert reads == 1

    # Advance past TTL: rescans directory metadata but reuses per-file parsed cache.
    clock["now"] = 200.0
    snap = lc.event_snapshots()
    assert len(snap) == 1
    assert reads == 1


def test_event_snapshots_cache_isolated_across_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lc.invalidate_event_snapshots_cache()
    root_a = tmp_path / "tenant_a"
    root_b = tmp_path / "tenant_b"
    (root_a / "sessions").mkdir(parents=True)
    (root_b / "sessions").mkdir(parents=True)

    current = {"root": root_a}
    monkeypatch.setattr(lc, "get_agent_root_dir", lambda: current["root"])
    monkeypatch.setattr(lc, "get_agent_sessions_dir", lambda: current["root"] / "sessions")
    monkeypatch.setattr(common_paths, "get_lifecycle_dir", lambda: current["root"] / "lifecycle")

    lc.begin("session", "sess_a", "archive")
    assert [e["payload"]["session_id"] for e in lc.event_snapshots()] == ["sess_a"]

    current["root"] = root_b
    assert lc.event_snapshots() == []

    lc.begin("session", "sess_b", "archive")
    assert [e["payload"]["session_id"] for e in lc.event_snapshots()] == ["sess_b"]

    current["root"] = root_a
    assert [e["payload"]["session_id"] for e in lc.event_snapshots()] == ["sess_a"]
    lc.invalidate_event_snapshots_cache()


def test_event_snapshots_cache_evicts_lru_without_clearing_hot_tenants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lc.invalidate_event_snapshots_cache()
    monkeypatch.setattr(lc, "_EVENT_SNAPSHOT_MAX_DIRS", 2)

    roots = {}
    for name in ("t1", "t2", "t3"):
        r = tmp_path / name
        (r / "sessions").mkdir(parents=True)
        roots[name] = r

    current = {"root": roots["t1"]}
    monkeypatch.setattr(lc, "get_agent_root_dir", lambda: current["root"])
    monkeypatch.setattr(lc, "get_agent_sessions_dir", lambda: current["root"] / "sessions")
    monkeypatch.setattr(common_paths, "get_lifecycle_dir", lambda: current["root"] / "lifecycle")

    # Populate t1, then t2, then touch t1 so t2 becomes least-recently-used.
    lc.event_snapshots()
    current["root"] = roots["t2"]
    lc.event_snapshots()
    current["root"] = roots["t1"]
    lc.event_snapshots()

    # Adding t3 must evict t2 while keeping hot tenant t1 cached.
    current["root"] = roots["t3"]
    lc.event_snapshots()
    assert len(lc._EVENT_SNAPSHOT_CACHE) == 2
    cached_dirs = {key[0] for key in lc._EVENT_SNAPSHOT_CACHE}
    assert any("t1" in d for d in cached_dirs)
    assert any("t3" in d for d in cached_dirs)
    assert not any("t2" in d for d in cached_dirs)
    lc.invalidate_event_snapshots_cache()
