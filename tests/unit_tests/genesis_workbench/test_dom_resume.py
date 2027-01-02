"""Guard the DOM resume boundary through WorkPal host tools and the selected browser pool slot."""

import asyncio
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from jiuwenswarm.genesis_workbench import dom_resume, workbench_toolset
from jiuwenswarm.genesis_workbench.browser_pool import WorkbenchBrowserPool
from jiuwenswarm.genesis_workbench.datasets import list_datasets, load_dataset, save_dataset
from jiuwenswarm.genesis_workbench.dom_resume import MISMATCH, PAGER
from jiuwenswarm.genesis_workbench.workbench_toolset import (
    WorkbenchTurnEventCollector, build_workbench_host_tools, resume_paginated_capture,
)

ORIGIN = "https://orders.example.test"
TAB = "tab_" + "1" * 32
URL = ORIGIN + "/orders"
OLD = {"id": "甲😀", "name": "old"}


def _pause(path, *, rows=None, pages=1, cp_patch=None):
    rows = rows or [OLD]
    cp = {
        "captured_pages": pages, "captured_rows": len(rows), "canonical_url": URL,
        "scope_digest": "a" * 64, "last_page_fingerprint": "b" * 64, "max_pages": 5, "max_records": 8,
        "read_plan": {"table_index": 1, "record_key": "id", "collect_all_pages": True},
        **(cp_patch or {}),
    }
    return save_dataset(
        path, json.dumps(rows), name="orders", source_app_id="orders", source_url=URL,
        pages_fetched=pages, source_kind="visible_table", source_tab_id=TAB, resume_checkpoint=cp,
        coverage={"channel": "ui_pagination", "status": "partial", "reason": "WORKBENCH_TARGET_UNVERIFIED",
                  "captured_pages": pages, "captured_rows": len(rows), "traversal": "interrupted"},
    )[:2]


def _turn(path, dataset_id):
    return WorkbenchTurnEventCollector(
        path, "orders", "Orders", "guided_auto", context_tab_id=TAB, browser_snapshot_available=True,
        read_target_tabs={TAB: "orders"}, read_targets={"orders": [ORIGIN]}, allowed_origins=[ORIGIN],
        runtime_permissions=frozenset({"inspect_page", "fetch_paginated"}), resume_dom_dataset_id=dataset_id,
    )


def _receipt():
    return {
        "ok": True, "mode": "detail", "frame_id": "main", "columns": ["id", "name"], "source_url": URL,
        "records": [{"id": "2", "name": "next"}], "pages_fetched": 2, "resume_mode": "next_page",
        "resumed_from_pages": 1, "resume_scope_digest": "a" * 64,
        "coverage": {"status": "unknown", "reason": "FULL_SCOPE_UNVERIFIED", "traversal": "exhausted",
                     "captured_pages": 2, "captured_rows": 2, "channel": "url_pagination"},
    }


def _card(version=1):
    nested = {key: {"type": kind} for kind, fields in (
        ("array", ["columns", "seen_fingerprints", "seen_keys"]),
        ("integer", ["captured_rows", "captured_pages"]),
        ("string", ["scope_digest", "last_page_fingerprint", "canonical_url"]),
    ) for key in fields}
    nested["version"] = {"type": "integer", "enum": [version]}
    return SimpleNamespace(name=PAGER, input_params={"properties": {
        "mode": {"enum": ["detail", "project"]}, "resume_state": {"type": "object", "properties": nested},
        "record_key": {"oneOf": [{"type": "string"}]}, "max_pages": {"type": "integer"},
        "max_records": {"type": "integer"}, "table_index": {"type": "integer"},
    }})


class _Client:
    def __init__(self, card, packet=None):
        self.card = card
        self.packet = packet or json.dumps(_receipt())
        self.calls = []
        self.lists = self.closed = 0

    async def connect(self, *, timeout):
        return True

    async def disconnect(self, *, timeout):
        self.closed += 1

    async def list_tools(self, *, timeout):
        self.lists += 1
        return [self.card]

    async def call_tool(self, name, args, *, timeout):
        assert name == PAGER and timeout == 300
        self.calls.append(args)
        return self.packet


def _pool(c, client):
    pool = WorkbenchBrowserPool(client, c, lambda *_: None)
    c.read_observation = pool.read_tab_unlocked
    return pool


@pytest.mark.parametrize("fault", ["legacy", "wrong_version", "bool", "missing_field", "missing_client", "write"])
async def test_unsupported_resume_never_falls_back(tmp_path, fault):
    meta, _ = _pause(tmp_path)
    c = _turn(tmp_path, meta["dataset_id"])
    client = _Client(_card({"bool": True, "wrong_version": 2}.get(fault, 1)))
    props = client.card.input_params["properties"]
    if fault == "legacy":
        props["resume_state"] = {"type": "object"}
    if fault == "missing_field":
        del props["record_key"]
    if fault == "write":
        c.evidence.pending_operations["held"] = ("submit", TAB)
    pool = _pool(c, client)
    if fault == "missing_client":
        c.read_observation = None
    c.read_registered_browser = lambda *_: pytest.fail("No generic dispatch")
    tool = next(t for t in build_workbench_host_tools(c) if t.card.name == "workbench_capture_visible_table")
    assert not json.loads(await tool.invoke({"dataset_name": "other", "collect_all_pages": True}))["ok"]
    async with c.browser_read_lock:
        assert not (await pool.read_tab_unlocked(TAB, PAGER, {"resume_state": {"version": 1}}))[0]
    assert not (await resume_paginated_capture(c))["ok"]
    assert client.calls == [] and not c.evidence.sources


@pytest.mark.parametrize("fault", [
    "missing", "bool", "prefix", "duplicate_json", "infinite", "failed", "mixed", "no_progress", "wrong_total",
    "columns", "frame", "path", "digest", "duplicate_row", "page_gap", "failed_again", "bad_count", "lost",
])
async def test_reject_unproven_tail_without_retry_or_publication(tmp_path, fault):
    meta, _ = _pause(tmp_path)
    c = _turn(tmp_path, meta["dataset_id"])
    r = _receipt()
    if fault == "missing":
        del r["resume_mode"]
    elif fault == "bool":
        r["resumed_from_pages"] = True
    elif fault == "no_progress":
        r.update(records=[], pages_fetched=1, resume_mode="same_page")
        r["coverage"].update(captured_pages=1, captured_rows=1, status="partial", traversal="interrupted",
                             reason="WORKBENCH_TARGET_UNVERIFIED")
    elif fault == "wrong_total":
        r["coverage"]["expected_rows"] = 3
    elif fault == "columns":
        r["columns"] = ["id", "other"]
    elif fault == "frame":
        r["frame_id"] = "frame_2"
    elif fault == "path":
        r["source_url"] += "/unrelated"
    elif fault == "digest":
        r["resume_scope_digest"] = "0" * 64
    elif fault == "duplicate_row":
        r["records"] = [OLD]
    elif fault == "page_gap":
        r["pages_fetched"] = r["coverage"]["captured_pages"] = 3
    elif fault == "failed_again":
        r["coverage"].update(status="partial", reason="WORKBENCH_TARGET_UNVERIFIED", traversal="interrupted")
    elif fault == "bad_count":
        r["coverage"]["captured_rows"] = True
    raw = json.dumps(r)
    packet = {
        "prefix": "status: " + raw, "duplicate_json": '{"ok":false,' + raw[1:], "infinite": '{"x":1e999,' + raw[1:],
        "failed": SimpleNamespace(success=False, error=raw), "mixed": raw + "\n{}", "lost": None,
    }.get(fault, raw)
    client = _Client(_card())
    client.packet = packet
    _pool(c, client)
    assert not (await resume_paginated_capture(c))["ok"]
    assert not (await resume_paginated_capture(c))["ok"]
    assert len(client.calls) == 1 and not c.evidence.sources and len(list_datasets(tmp_path)) == 1


@pytest.mark.parametrize("fault", ["hole", "masked", "duplicate", "limit", "too_long", "bad_hash", "changed"])
async def test_old_evidence_stops_before_pager(tmp_path, fault):
    rows = [OLD, {"id": "2", "name": "x"}]
    patch = {}
    if fault == "masked":
        rows[1]["id"] = "[REDACTED]"
    if fault == "too_long":
        rows[1]["id"] = "😀" * 257
    if fault == "duplicate":
        rows[1]["id"] = OLD["id"]
    if fault == "limit":
        patch["max_records"] = 2
    if fault == "bad_hash":
        patch["scope_digest"] = "x"
    meta, path = _pause(tmp_path, pages=2 if fault == "hole" else 1, rows=rows, cp_patch=patch)
    if fault == "changed":
        path.write_text("[]", encoding="utf-8")
    c = _turn(tmp_path, meta["dataset_id"])
    client = _Client(_card())
    _pool(c, client)
    assert (await resume_paginated_capture(c))["code"] == MISMATCH
    assert not client.calls and not client.lists


@pytest.mark.parametrize("start", ["same_page", "next_page", "restart_first", "end"])
async def test_start_selected_once_with_exact_byte_budget(tmp_path, start):
    old = {**OLD, "name": "x" * (2 * 1024 * 1024)}
    meta, _ = _pause(tmp_path, rows=[old])
    c = _turn(tmp_path, meta["dataset_id"])
    r = _receipt()
    r["resume_mode"] = start
    r["records"][0]["name"] = "y" * (1024 * 1024)
    if start == "restart_first":
        r.update(resumed_from_pages=0, pages_fetched=1)
        r["coverage"].update(captured_rows=1, captured_pages=1)
    if start == "end":
        r.update(resume_mode="same_page", records=[], pages_fetched=1)
        r["coverage"].update(captured_rows=1, captured_pages=1)
    client = _Client(_card(), json.dumps(r))
    pool = _pool(c, client)
    pool.observations.register(client, {PAGER: client.card})
    result = await resume_paginated_capture(c)
    assert len(client.calls) == 1 and client.lists == 0
    state = client.calls[0]["resume_state"]
    assert state["seen_keys"] == [sha256('["甲😀"]'.encode()).hexdigest()]
    assert state["seen_fingerprints"] == ["b" * 64]
    if start == "restart_first":
        assert result["code"] == "COLLECTION_SNAPSHOT_CHANGED"
        assert load_dataset(tmp_path, meta["dataset_id"])[1] == [old]
    elif start == "end":
        assert result["ok"], result.get("code")
        assert load_dataset(tmp_path, result["dataset_id"])[1] == [old]
    else:
        assert result["code"] == "API_CAPTURE_LIMIT" and c.stopped_pagers and not c.evidence.sources
    assert load_dataset(tmp_path, meta["dataset_id"])[1] == [old]


@pytest.mark.parametrize("fault", ["disk", "revoked", "tamper", "cancel", "late", "concurrent"])
async def test_single_use_and_publication_guards(tmp_path, fault, monkeypatch):
    meta, path = _pause(tmp_path)
    c = _turn(tmp_path, meta["dataset_id"])
    client = _Client(_card())
    _pool(c, client)
    start, release = asyncio.Event(), asyncio.Event()

    async def blocked(name, args, *, timeout):
        client.calls.append(name)
        start.set()
        await release.wait()
        return json.dumps(_receipt())

    client.call_tool = blocked
    if fault == "disk":
        def no_space(*args, **kwargs):
            raise OSError("no space")
        monkeypatch.setattr(workbench_toolset, "save_dataset", no_space)
    task = asyncio.create_task(resume_paginated_capture(c))
    await asyncio.wait_for(start.wait(), 5)
    assert not (await resume_paginated_capture(c))["ok"]
    if fault == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert client.closed == 1
    else:
        if fault == "late":
            c.collections.seal()
        if fault == "revoked":
            c.runtime_permissions = frozenset()
        if fault == "tamper":
            path.write_text("[]", encoding="utf-8")
        release.set()
        result = await task
        assert result["ok"] == (fault == "concurrent")
    assert client.calls == [PAGER]
    assert bool(c.evidence.sources) == (fault == "concurrent")
    assert len(list_datasets(tmp_path)) == (2 if fault == "concurrent" else 1)


@pytest.mark.parametrize("target", ["primary", "secondary"])
async def test_released_slot_cannot_reuse_the_last_capability(tmp_path, target):
    from jiuwenswarm.genesis_workbench.collection_state import CollectionState

    meta, _ = _pause(tmp_path)
    c = _turn(tmp_path, meta["dataset_id"])
    if target == "secondary":
        c.context_tab_id = "tab_" + "2" * 32
    host = _Client(_card())
    pool = WorkbenchBrowserPool(
        host if target == "primary" else None, c, lambda *_: SimpleNamespace(), client_factory=lambda _: host,
        read_client_fn=lambda *_: pytest.fail("Private arguments entered the rendered route"),
    )
    c.read_observation = pool.read_tab_unlocked
    assert (await resume_paginated_capture(c))["ok"]
    assert host.lists == 1 and len(host.calls) == 1
    await pool.close_secondary()
    host.card = _card(2)
    c.collections.seal()
    c.collections = CollectionState()
    c.evidence.sources.clear()
    result = await resume_paginated_capture(c)
    assert not result["ok"] and not c.evidence.sources
    assert host.lists == 2 and len(host.calls) == 1
    await pool.close_secondary()


async def test_cancel_during_storage_joins_worker_before_releasing_turn(tmp_path, monkeypatch):
    import threading

    meta, _ = _pause(tmp_path)
    c = _turn(tmp_path, meta["dataset_id"])
    _pool(c, _Client(_card()))
    writing, release, finished = threading.Event(), threading.Event(), threading.Event()
    original = workbench_toolset.save_dataset

    def wait_then_save(*args, **kwargs):
        writing.set()
        try:
            assert release.wait(10)
            return original(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(workbench_toolset, "save_dataset", wait_then_save)
    task = asyncio.create_task(resume_paginated_capture(c))
    try:
        assert await asyncio.to_thread(writing.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set() and not c.evidence.sources and len(list_datasets(tmp_path)) == 1


async def test_recovery_card_never_guesses_between_two_matching_pauses(tmp_path):
    from jiuwenswarm.genesis_workbench.runtime_bridge import _build_collection_resume_recovery

    first, _ = _pause(tmp_path)
    second, _ = _pause(tmp_path)
    c = _turn(tmp_path, None)
    c.emit_collection(first, required_full=True)
    c.emit_collection(second, required_full=True)
    assert _build_collection_resume_recovery(
        c, reason="WORKBENCH_TARGET_UNVERIFIED", original_prompt="read", context_tab_id=TAB,
    ) is None
    c = _turn(tmp_path, second["dataset_id"])
    client = _Client(_card())
    _pool(c, client)
    assert (await resume_paginated_capture(c))["ok"]
    assert first["dataset_id"] not in c.evidence.sources and len(client.calls) == 1


@pytest.mark.parametrize("case", ["ready", "rejected"])
async def test_resume_drops_predecessor_after_turn_even_when_collector_is_cached(tmp_path, monkeypatch, case):
    import gc
    import weakref

    refs = []
    load = dom_resume.DomResume.load

    def track(path, dataset_id, turn):
        resume = load(path, dataset_id, turn)
        refs.append(weakref.ref(resume))
        return resume

    monkeypatch.setattr(dom_resume.DomResume, "load", staticmethod(track))
    meta, _ = _pause(tmp_path)
    c = _turn(tmp_path, meta["dataset_id"])
    host = _Client(_card(1 if case == "ready" else 2))
    _pool(c, host)
    assert (await resume_paginated_capture(c))["ok"] == (case == "ready")
    c.collections.seal()
    await asyncio.sleep(0)
    gc.collect()
    assert len(refs) == 1 and refs[0]() is None
