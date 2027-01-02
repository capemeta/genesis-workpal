"""API capture must own its staging area until every callback and write settles."""

import asyncio
import json
from pathlib import Path
from threading import Event

import pytest

from jiuwenswarm.genesis_workbench.datasets import save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.page_stream import CaptureWorker, capture_stream

_ORIGIN = "https://fixture.test"
_URL = _ORIGIN + "/api"
_TAB = "tab_" + "a" * 32


def _pages() -> list[dict]:
    return [
        {"ok": True, "done": False, "sequence": 0, "pass": 1, "records": [{"id": 1}], "continuation": "next"},
        {"ok": True, "done": False, "sequence": 1, "pass": 2, "records": [{"id": 1}], "continuation": "end"},
        {"ok": True, "done": True, "sequence": 2, "pages_fetched": 1, "second_pages": 1, "count": 1,
         "scope_digest": "a" * 64, "source_url": _URL},
    ]


async def _capture(root, stream, verify=None, read=None):
    if stream:
        pages = iter(_pages())

        async def pull(_request):
            return next(pages)

        return await capture_stream(
            root, "orders", _TAB, [_ORIGIN], {"max_pages": 2, "max_records": 12000, "record_key": "id"},
            "Orders", read or pull, verify_source=verify,
        )

    def save(_cancelled):
        return save_dataset(
            root, '[{"id":1}]', name="Orders", source_app_id="orders", source_url=_URL,
            pages_fetched=1, source_kind="api_capture", source_tab_id=_TAB,
        )

    return await CaptureWorker(verify).run(save)


@pytest.mark.parametrize("stream", [False, True])
async def test_revocation_at_publish_discards_staged_rows(tmp_path, stream):
    root = tmp_path / "work/datasets"

    async def revoke():
        assert list(root.rglob("metadata.json"))
        assert not list(root.glob("ds_*"))
        raise WorkbenchError(403, "WORKBENCH_REPLAY_NOT_ALLOWED", "revoked")

    with pytest.raises(WorkbenchError) as exc:
        await _capture(tmp_path, stream, revoke)
    assert exc.value.code == "WORKBENCH_REPLAY_NOT_ALLOWED"
    assert not list(root.iterdir())


@pytest.mark.parametrize("phase", ["read", "save", "stream"])
async def test_cancel_waits_for_callback_cleanup_even_when_cancelled_again(tmp_path, phase):
    entered, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def blocked():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            closing.set()
            await release.wait()

    task = asyncio.create_task(_capture(
        tmp_path, phase != "save", blocked, (lambda _: blocked()) if phase == "read" else None,
    ))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        await asyncio.wait_for(closing.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
    assert not list((tmp_path / "work/datasets").iterdir())


@pytest.mark.parametrize("stream", [False, True])
async def test_cancel_after_commit_preserves_rows_and_waits_for_writer(tmp_path, stream, monkeypatch):
    loop = asyncio.get_running_loop()
    committed, release = asyncio.Event(), Event()
    rename = Path.rename

    def pause_after_commit(path, target):
        result = rename(path, target)
        if result.name.startswith("ds_"):
            loop.call_soon_threadsafe(committed.set)
            assert release.wait(10)
        return result

    monkeypatch.setattr(Path, "rename", pause_after_commit)
    task = asyncio.create_task(_capture(tmp_path, stream))
    try:
        await asyncio.wait_for(committed.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
    [saved] = (tmp_path / "work/datasets").iterdir()
    assert json.loads((saved / "metadata.json").read_text(encoding="utf8"))["total_records"] == 1


@pytest.mark.parametrize("invalid", [{"continuation": "next"}, {"pass": True}, {"sequence": True}])
async def test_rejected_stream_packet_never_drives_a_followup_read(tmp_path, invalid):
    pages = _pages()
    pages[1].update(invalid)

    async def pull(_request):
        return pages.pop(0)

    with pytest.raises(WorkbenchError) as exc:
        await _capture(tmp_path, True, read=pull)
    assert exc.value.code == "COLLECTION_PAGE_GAP"
    assert len(pages) == 1
    assert not list((tmp_path / "work/datasets").iterdir())


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("committed", [False, True])
async def test_tool_rechecks_before_publish_and_before_delivery(tmp_path, stream, committed):
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    events = []
    root = tmp_path / "work/datasets"
    pages = iter(_pages())

    async def read(_tool, _args):
        part = next(pages) if stream else {
            "ok": True, "records": [{"id": 1}], "pages_fetched": 1, "source_url": _URL,
        }
        return True, json.dumps(part)

    async def check():
        if list(root.glob("ds_*")) or (not committed and list(root.rglob("metadata.json"))):
            raise WorkbenchError(403, "WORKBENCH_REPLAY_NOT_ALLOWED", "revoked")

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto", context_tab_id=_TAB,
        check_runtime_access=check, runtime_permissions=frozenset(["read_api_data", "fetch_paginated"]),
        read_target_tabs={_TAB: "orders"}, read_targets={"orders": [_ORIGIN]}, browser_snapshot_available=True,
        allowed_origins=[_ORIGIN], read_registered_browser=read, emit=lambda name, data: events.append((name, data)),
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    result = json.loads(await tools["workbench_capture_api_dataset"].invoke({
        "req_id": "r1", "dataset_name": "Orders", "fetch_all_pages": True, "max_records": 12000 if stream else 50,
        "scope_filters": {}, "record_key": "id", "tab_id": _TAB,
    }))
    assert result["ok"] is False and result["code"] == "WORKBENCH_REPLAY_NOT_ALLOWED"
    assert "dataset_id" not in result and "sample_records" not in result
    assert collector.hard_collection_failure
    assert all("dataset_id" not in data for _, data in events)
    assert len(list(root.iterdir())) == int(committed)
