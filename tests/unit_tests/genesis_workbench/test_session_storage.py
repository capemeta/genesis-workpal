"""Behavioral tests for session quotas, cleanup and bounded ingestion."""

import os
import time
from threading import Event

import pytest

from jiuwenswarm.genesis_workbench import batch_store, datasets, history_store
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.table_ingest import import_table


def _limits(monkeypatch, cap):
    monkeypatch.setattr(batch_store, "budget", lambda: batch_store.Budget(1000000, 128 * batch_store.MIB, cap))


def test_budget_counts_reports_uploads_and_abandoned_work_for_both_writers(tmp_path, monkeypatch):
    _limits(monkeypatch, 32000)
    for folder in ("artifacts", "uploads", "outputs"):
        path = tmp_path / folder
        path.mkdir()
        (path / "file").write_bytes(b"a" * 11000)
    with pytest.raises(WorkbenchError) as exc:
        datasets.save_dataset(
            tmp_path, '[{"id":"1"}]', name="test", source_app_id="test", source_url="", pages_fetched=1,
        )
    assert exc.value.code == "DATASET_SESSION_LIMIT"
    with pytest.raises(WorkbenchError) as exc:
        with batch_store.BatchWriter(tmp_path) as writer:
            writer.add({"id": "1"})
            writer.finish("test", "exported_file")
    assert exc.value.code == "DATASET_SESSION_LIMIT"
    assert not list((tmp_path / "work/datasets").iterdir())


def test_over_budget_blocks_upload_without_losing_terminal_history(tmp_path, monkeypatch):
    _limits(monkeypatch, 1)
    args = dict(wb_session_id="test", app_id="app", owner_key="me", base_dir=tmp_path)
    with pytest.raises(WorkbenchError) as exc:
        history_store.save_session_upload(**args, attachment_id="a", filename="readme.txt", raw_bytes=b"too large")
    assert exc.value.code == "DATASET_SESSION_LIMIT"
    messages = [{"role": "assistant", "content": "stopped", "screenshots": [{"dataUrl": "data:image/png;base64,AAAA"}]}]
    saved = history_store.save_session_snapshot(**args, app_name="Demo", messages=messages)
    assert saved["messages"][0]["content"] == "stopped"
    assert saved["messages"][0]["screenshots"] == []
    assert not list((tmp_path / "test/screenshots").glob("*.png"))


def _stage(session, key, age, filename="0.json"):
    stage = session / "work/datasets" / (".p-" + key * 32)
    stage.mkdir(parents=True)
    file = stage / filename
    file.write_bytes(b"[]")
    when = time.time() - age
    os.utime(file, (when, when))
    os.utime(stage, (when, when))
    return stage


def test_cleanup_keeps_recent_foreign_and_published_files_and_honors_runtime_lock(tmp_path):
    from jiuwenswarm.genesis_workbench.session_storage import cleanup_session_storage, session_storage_summary

    session = tmp_path / "demo"
    old = _stage(session, "a", 90000)
    new = _stage(session, "b", 60)
    foreign = _stage(session, "c", 90000, "note.txt")
    with batch_store.BatchWriter(session) as writer:
        writer.add({"id": "001"})
        meta = writer.finish("published", "exported_file")
    for category in ("artifacts", "uploads", "outputs", "screenshots"):
        (session / category).mkdir()
        (session / category / "user.txt").write_bytes(b"user")
    summary = session_storage_summary(session)
    assert summary["reclaimable_bytes"] == 2 and summary["reclaimable_count"] == 1
    assert summary["uploads_bytes"] == 4 and summary["artifacts_bytes"] == 8
    assert summary["checkpoints_bytes"] == 6
    assert summary["total_bytes"] == sum(p.stat().st_size for p in session.rglob("*") if p.is_file())
    with history_store.claim_session_activity("demo", base_dir=tmp_path):
        with pytest.raises(WorkbenchError) as exc:
            cleanup_session_storage(session)
        assert exc.value.code == "WORKBENCH_TURN_BUSY"
    assert old.exists()
    result = cleanup_session_storage(session)
    assert result["removed_count"] == 1 and result["removed_bytes"] == 2
    assert result["total_bytes"] == summary["total_bytes"] - 2
    assert result["reclaimable_count"] == 0 and not old.exists()
    assert new.exists() and foreign.exists()
    assert datasets.load_dataset(session, meta["dataset_id"])[1] == [{"id": "001"}]
    assert cleanup_session_storage(session)["removed_count"] == 0


def test_large_csv_uses_one_full_verification_and_listing_cannot_certify(tmp_path, monkeypatch):
    path = tmp_path / "input.csv"
    path.write_text('id,token,note\r\n' + ''.join(f'{i},private," A\r\n B "\r\n' for i in range(12000)), encoding="utf-8-sig", newline="")
    scans = []
    original = batch_store.DatasetRows.verify

    def verify(rows):
        scans.append(rows.count)
        original(rows)

    monkeypatch.setattr(batch_store.DatasetRows, "verify", verify)
    meta, _, sample = import_table(tmp_path, "source", str(path), "input", None, Event())
    assert sample[0] == {"id": "0", "note": " A\r\n B "}
    listing = datasets.list_datasets(tmp_path)[0]
    assert scans == [12000]
    assert listing["verification"] == "metadata_only" and "derivation" not in listing
    assert listing["coverage"]["status"] == "unknown"
    final_block = tmp_path / "work/datasets" / meta["dataset_id"] / "11.json"
    final_block.write_bytes(b"[]")
    with pytest.raises(WorkbenchError):
        datasets.load_dataset(tmp_path, meta["dataset_id"])


@pytest.mark.parametrize("kind", ["docx", "xlsx", "stream", "reconciliation"])
def test_over_budget_reports_reject_publication_and_leave_no_orphan_snapshot(tmp_path, monkeypatch, kind):
    from jiuwenswarm.genesis_automation.excel_exporter import export_records_to_excel
    from jiuwenswarm.genesis_workbench.analysis import analyze_dataset
    from jiuwenswarm.genesis_workbench.reconciliation import generate_report, reconcile_datasets
    from jiuwenswarm.genesis_workbench.session_storage import session_storage_summary
    from jiuwenswarm.genesis_workbench.word_report import generate_word_report

    path = tmp_path / "source.csv"
    path.write_bytes(b"id,group\n001,one\n002,two\n")
    first, _, sample = import_table(tmp_path, "app", str(path), "one", None, Event())
    if kind == "docx":
        report = analyze_dataset(tmp_path, first["dataset_id"], "count", metric="count", group_column="group")
    elif kind == "reconciliation":
        second = import_table(tmp_path, "app", str(path), "two", None, Event())[0]
        report, _ = reconcile_datasets(
            tmp_path, first["dataset_id"], second["dataset_id"], "id", "id", "check", "one_to_one",
        )
    initial = session_storage_summary(tmp_path)["total_bytes"]
    _limits(monkeypatch, initial + 100)
    with pytest.raises(WorkbenchError) as exc:
        if kind == "docx":
            generate_word_report(tmp_path, title="Count", sections=[{"dataset_id": report["dataset_id"]}])
        elif kind == "reconciliation":
            generate_report(tmp_path, report["dataset_id"], "xlsx")
        else:
            rows = batch_store.DatasetRows(path.parent / "work/datasets" / first["dataset_id"], first)
            export_records_to_excel(
                rows if kind == "stream" else sample, literal_text=True,
                runs_base_dir=tmp_path / "artifacts", session_dir=tmp_path,
            )
    assert exc.value.code == "DATASET_SESSION_LIMIT"
    assert session_storage_summary(tmp_path)["total_bytes"] == initial


def test_stage_with_unknown_contents_is_not_reused_or_deleted(tmp_path):
    writer = batch_store.BatchWriter(tmp_path, "csv")
    writer.stage.mkdir()
    unknown = writer.stage / "readme.txt"
    unknown.write_bytes(b"keep")
    with pytest.raises(WorkbenchError):
        with writer:
            writer.restore()
    assert unknown.read_bytes() == b"keep"


def test_upload_during_import_rechecks_quota_and_keeps_checkpoint(tmp_path, monkeypatch):
    _limits(monkeypatch, 32000)
    with pytest.raises(WorkbenchError) as exc:
        with batch_store.BatchWriter(tmp_path, "csv") as writer:
            writer.add({"id": "001"}, 10)
            writer.flush()
            (tmp_path / "other").write_bytes(b"b" * 32000)
            writer.finish("test", "exported_file")
    assert exc.value.code == "DATASET_SESSION_LIMIT"
    assert not list(writer.root.glob("ds_*"))
    assert {path.name for path in writer.stage.iterdir()} == {"progress", "0.json"}
    (tmp_path / "other").unlink()
    with batch_store.BatchWriter(tmp_path, "csv") as retry:
        retry.restore()
        assert retry.count == 1
        result = retry.finish("test", "exported_file")
    assert datasets.load_dataset(tmp_path, result["dataset_id"])[1] == [{"id": "001"}]


def test_usage_race_cannot_suppress_terminal_message(tmp_path, monkeypatch):
    def changing(_):
        raise WorkbenchError(409, "DATASET_UNAVAILABLE", "changing")

    monkeypatch.setattr(history_store, "session_storage_summary", changing)
    messages = [{"role": "assistant", "content": "paused", "screenshots": [{"dataUrl": "data:image/png;base64,AAAA"}]}]
    saved = history_store.save_session_snapshot(
        wb_session_id="demo", app_id="app", owner_key="me", base_dir=tmp_path, app_name="Demo", messages=messages,
    )
    assert saved["messages"][0] == {"role": "assistant", "content": "paused", "screenshots": []}


def test_storage_api_checks_owner_and_explicit_cleanup(tmp_path, monkeypatch):
    import io
    import json
    from types import SimpleNamespace
    from urllib.parse import urlparse
    from jiuwenswarm.genesis_workbench.router import dispatch_genesis_workbench_request

    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    history_store.save_session_snapshot(
        wb_session_id="wb_storage", app_id="orders", app_name="Orders", messages=[{"role": "user", "content": "Read orders"}], owner_key="a",
    )
    old = _stage(tmp_path / "workbench_sessions/wb_storage", "f", 93000)
    endpoint = urlparse("/api/genesis/workbench/sessions/wb_storage/storage")

    def request(method, user, action=None, preview=None):
        monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: user)
        payload = json.dumps({"action": action, "preview": preview}).encode()
        statuses = []
        handler = SimpleNamespace(
            command=method, headers={"Content-Length": str(len(payload))},
            rfile=io.BytesIO(payload), wfile=io.BytesIO(), send_response=statuses.append,
            send_header=lambda *_: None, end_headers=lambda: None,
        )
        assert dispatch_genesis_workbench_request(handler, endpoint, store=object(), platform_client=object())
        return statuses[0], json.loads(handler.wfile.getvalue())

    assert request("GET", "b")[0] == 404
    assert request("POST", "b", "cleanup_expired")[0] == 404
    assert request("POST", "a")[0] == 400
    summary = request("GET", "a")[1]
    assert summary["reclaimable_count"] == 1 and old.is_dir()
    assert request("POST", "a", "cleanup_expired")[0] == 409
    with history_store.claim_desktop():
        assert request("POST", "a", "cleanup_expired", summary["preview"])[0] == 409
    old = old.rename(old.with_name(".p-" + "c" * 32))
    assert request("POST", "a", "cleanup_expired", summary["preview"])[0] == 409
    assert old.is_dir()
    current = request("GET", "a")[1]["preview"]
    assert request("POST", "a", "cleanup_expired", current)[1]["removed_bytes"] == 2
    assert not old.exists()
    assert request("POST", "a", "cleanup_expired", current)[0] == 409


def test_desktop_storage_rechecks_owner_dry_run_and_limits(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import storage_manager as manager

    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    for user in ("a", "b"):
        history_store.save_session_snapshot(
            wb_session_id="wb_storage_" + user, app_id="orders", app_name="Orders",
            messages=[{"role": "user", "content": "hello"}], owner_key=user,
        )
    root = tmp_path / "workbench_sessions"
    left, right = root / "wb_storage_a", root / "wb_storage_b"
    old = _stage(left, "a", 93000)
    other = _stage(right, "b", 93000)
    recent = _stage(left, "c", 60)
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "a")
    view = manager.manage()
    assert view["reclaimable_bytes"] == 2 and len(view["sessions"]) == 1
    old = old.rename(old.with_name(".p-" + "e" * 32))
    with pytest.raises(WorkbenchError, match="Refresh"):
        manager.manage({"action": "cleanup", "revision": view["revision"]})
    view = manager.manage()
    assert old.exists()
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "b")
    with pytest.raises(WorkbenchError):
        manager.manage({"action": "cleanup", "revision": view["revision"]})
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "a")
    with history_store.claim_session_activity(left.name):
        with pytest.raises(WorkbenchError):
            manager.manage({"action": "cleanup", "revision": view["revision"]})
    assert old.exists()
    policy = {"auto_cleanup": True, "retention_days": 7, "limit_gib": 2}
    updated = manager.manage({"action": "configure", "revision": view["revision"], **policy})
    assert updated["policy"] == policy
    with pytest.raises(WorkbenchError):
        manager.manage({"action": "cleanup", "revision": view["revision"]})
    assert old.exists()
    manager.maintain(left.parent, "a")
    assert not old.exists() and recent.exists() and other.exists()
    with pytest.raises(WorkbenchError) as exhausted:
        manager.check_growth(left, 2 * 1024**3)
    assert exhausted.value.code == "DATASET_WORKSPACE_LIMIT"
    for bad in ({"auto_cleanup": 1}, {"limit_gib": True}, {"retention_days": 0}, {"path": str(right)}):
        with pytest.raises(WorkbenchError):
            manager.manage({"action": "configure", "revision": manager.manage()["revision"], **policy, **bad})


@pytest.mark.parametrize("protected", ["active", "fresh", "unknown", "extra", "tampered", "foreign", "disabled", "expired"])
def test_storage_management_route_and_idle_expiry_keep_reports(tmp_path, monkeypatch, protected):
    import io
    import json
    from contextlib import nullcontext
    from types import SimpleNamespace
    from urllib.parse import urlparse

    from jiuwenswarm.genesis_workbench import storage_manager as manager
    from jiuwenswarm.genesis_workbench.router import dispatch_genesis_workbench_request

    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "current")
    owner = "other" if protected == "foreign" else "current"
    history_store.save_session_snapshot(
        wb_session_id="wb_idle", app_id="demo", app_name="Example",
        messages=[{"role": "user", "content": "hello"}], owner_key=owner,
    )
    session = tmp_path / "workbench_sessions/wb_idle"
    meta, _, _ = datasets.save_dataset(
        session, '[{"id":1}]', name="source", source_app_id="demo",
        source_url="https://example.test/", pages_fetched=1,
    )
    data = session / "work/datasets" / meta["dataset_id"]
    (session / "artifacts").mkdir(exist_ok=True)
    report = session / "artifacts/report.docx"
    report.write_bytes(b"verified separately")
    if protected == "extra":
        (data / "99.json").write_bytes(b"[]")
    if protected == "tampered":
        (data / "records.json").write_bytes(b"[]")
    if protected == "unknown":
        (data / "unrelated.txt").write_text("keep", encoding="utf8")
    old = time.time() - 10 * 86400
    for item in [*session.rglob("*"), session]:
        os.utime(item, (old, old))
    if protected == "fresh":
        (session / "messages.json").touch()

    def request(command=None):
        payload = json.dumps(command).encode()
        statuses = []
        handler = SimpleNamespace(
            command="POST" if command else "GET", headers={"Content-Length": str(len(payload))},
            rfile=io.BytesIO(payload), wfile=io.BytesIO(), send_response=statuses.append,
            send_header=lambda *_: None, end_headers=lambda: None,
        )
        endpoint = urlparse("/api/genesis/workbench/storage")
        assert dispatch_genesis_workbench_request(handler, endpoint, store=object(), platform_client=object())
        assert statuses == [200]
        return json.loads(handler.wfile.getvalue())

    view = request()
    assert len(view["sessions"]) == int(protected != "foreign")
    if protected != "disabled":
        saved = request({"action": "configure", "revision": view["revision"],
                         "auto_cleanup": False, "retention_days": 7, "limit_gib": 5})
        assert saved["policy"]["retention_days"] == 7
    assert data.exists()
    with history_store.claim_session_activity(session.name) if protected == "active" else nullcontext():
        manager.maintain(session.parent, "current")
    assert data.exists() == (protected != "expired")
    assert report.read_bytes() == b"verified separately"
    assert (session / "binding.json").is_file()
    if protected == "expired":
        with pytest.raises(WorkbenchError):
            datasets.load_dataset(session, meta["dataset_id"])


def test_extension_uses_same_desktop_slot_as_assistant(tmp_path):
    from types import SimpleNamespace
    from urllib.parse import urlparse

    from jiuwenswarm.genesis_workbench.assistants.extension_routes import dispatch_extension_request

    service = SimpleNamespace(workspace_root=tmp_path, confirm_and_run=pytest.fail)
    with history_store.claim_desktop(tmp_path / "workbench_sessions"), pytest.raises(WorkbenchError) as busy:
        dispatch_extension_request(
            method="POST", rest="extensions/runs", parsed=urlparse("/extensions/runs"),
            read_json_body=dict, write_json=pytest.fail, owner_key="owner", extension_service=service,
        )
    assert busy.value.code == "WORKBENCH_DESKTOP_BUSY"


def test_sqlite_indexes_retire_on_error_and_crashed_indexes_are_reclaimable(tmp_path):
    from jiuwenswarm.genesis_workbench.session_storage import cleanup_session_storage, temporary_index

    session = tmp_path / "wb_index"
    session.mkdir()
    with pytest.raises(ValueError):
        with temporary_index(session) as index:
            assert index.is_relative_to(session)
            (index / "keys.db").write_bytes(b"private")
            raise ValueError
    assert not index.exists()
    index.mkdir()
    db = index / "join.db"
    db.write_bytes(b"private")
    stamp = time.time() - 93000
    for entry in (db, index):
        os.utime(entry, (stamp, stamp))
    assert cleanup_session_storage(session)["removed_bytes"] == 7
    assert not index.exists()


def test_dashboard_lists_old_sessions_beyond_recent_history_without_purging(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import storage_manager as manager

    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "current")
    for i in range(7):
        history_store.save_session_snapshot(
            wb_session_id=f"wb_recent_{i}", app_id="orders", app_name="Orders",
            messages=[{"role": "user", "content": "hello"}],
        )
    assert len(history_store.list_app_sessions("orders", limit=5)) == 5
    assert len(history_store.list_app_sessions("orders")) == 7
    assert len(manager.manage()["sessions"]) == 7


def test_cleanup_rejects_changed_dashboard_receipt(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import storage_manager as manager

    monkeypatch.setattr(history_store, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(history_store, "resolve_active_owner_key", lambda: "current")
    history_store.save_session_snapshot(
        wb_session_id="wb_receipt", app_id="orders", app_name="Orders",
        messages=[{"role": "user", "content": "hello"}],
    )
    old = _stage(tmp_path / "workbench_sessions/wb_receipt", "a", 93000)
    view = manager.manage()
    cleaned = manager.manage({"action": "cleanup", "revision": view["revision"]})
    assert cleaned["removed_bytes"] == 2 and not old.exists()
    with pytest.raises(WorkbenchError) as stale:
        manager.manage({"action": "cleanup", "revision": view["revision"]})
    assert stale.value.code == "STORAGE_CHANGED"


def test_process_exit_releases_desktop_slot(tmp_path):
    import subprocess
    import sys
    from concurrent.futures import ThreadPoolExecutor

    script = """
import sys
from pathlib import Path
from jiuwenswarm.genesis_workbench.history_store import claim_execution
with claim_execution("wb_child", base_dir=Path(sys.argv[1])):
    print("ready", flush=True)
    input()
"""
    with ThreadPoolExecutor(max_workers=1) as reader, subprocess.Popen(
        [sys.executable, "-B", "-c", script, str(tmp_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as process:
        try:
            assert reader.submit(process.stdout.readline).result(timeout=40).strip() == "ready"
            with pytest.raises(WorkbenchError) as busy, history_store.claim_execution("wb_other", base_dir=tmp_path):
                pytest.fail("second process must not enter")
            assert busy.value.code == "WORKBENCH_DESKTOP_BUSY"
        finally:
            process.kill()
            process.wait(timeout=15)
    with history_store.claim_execution("wb_other", base_dir=tmp_path):
        assert not (tmp_path / "wb_child").exists()


def test_full_workspace_withholds_screenshots_but_preserves_failure_message(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import storage_manager

    monkeypatch.setattr(storage_manager, "_WORKSPACE_LIMIT", 1)
    root = tmp_path / "workbench_sessions"
    saved = history_store.save_session_snapshot(
        wb_session_id="wb_quota", app_id="demo", app_name="Example", owner_key="me", base_dir=root,
        messages=[{"role": "assistant", "content": "stopped", "screenshots": [{"dataUrl": "data:image/png;base64,AAAA"}]}],
    )
    assert saved["messages"][0]["content"] == "stopped"
    assert saved["messages"][0]["screenshots"] == []
    assert not list((root / "wb_quota/screenshots").glob("*.png"))
