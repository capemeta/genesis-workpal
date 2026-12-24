"""Regression checks for WorkPal desktop dataset boundaries."""

import hashlib
import json

import pytest
from openpyxl import load_workbook

from jiuwenswarm.genesis_automation.excel_exporter import export_records_to_excel
from jiuwenswarm.genesis_workbench.datasets import load_dataset, save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.reconciliation import reconcile_datasets


def _save(root, rows, proof=None):
    return save_dataset(
        root, json.dumps(rows), name="test", source_app_id="test", source_url="https://example.test",
        pages_fetched=1, source_kind="api_capture", collection=proof, coverage={"status": "complete"},
    )[0]


def test_large_single_page_evidence(tmp_path):
    keys = list(range(2200))
    proof = dict(
        protocol="snapshot_v1", scope_digest="a" * 64, snapshot_digest="b" * 64,
        key_digest=hashlib.sha256(json.dumps(keys, separators=(",", ":")).encode()).hexdigest(),
        grain="order", scope_fields=[], page_rows=[len(keys)], received_rows=len(keys), terminated=True, key_path="id",
    )
    assert _save(tmp_path, [{"id": i} for i in keys], proof)["coverage"]["status"] == "complete"


def test_disjoint_keys_over_inline_limit(tmp_path):
    left, right = [_save(tmp_path, [{"id": i} for i in range(k, k + 5001)])["dataset_id"] for k in (0, 5001)]
    meta, metrics = reconcile_datasets(tmp_path, left, right, "id", "id", "test", "one_to_one")
    rows = load_dataset(tmp_path, meta["dataset_id"])[1]
    assert len(rows) == 10002
    assert sum(1 for _ in rows) == len(rows)
    from jiuwenswarm.genesis_workbench.reconciliation import generate_report

    report = generate_report(tmp_path, meta["dataset_id"], "xlsx")
    assert report.is_file()


@pytest.mark.parametrize("field", ["shippingRegion", "col40", "late"])
def test_verified_export_keeps_full_schema(tmp_path, field):
    records = [{f"col{i}": i for i in range(41)} | {"shippingRegion": "north", "pin": "private"}] * 200
    records += [{"late": "last"}]
    out = export_records_to_excel(records, literal_text=True, runs_base_dir=tmp_path)
    wb = load_workbook(out["file_path"], read_only=True)
    try:
        head, *data = wb["明细数据"].values
        assert "pin" not in head
        assert field in head
        assert data[-1 if field == "late" else 0][head.index(field)] == records[-1 if field == "late" else 0][field]
    finally:
        wb.close()


def _import(root, path):
    from threading import Event
    from jiuwenswarm.genesis_workbench.table_ingest import import_table

    return import_table(root, "source", str(path), "table", None, Event())


def test_checkpoint_resume_multiline_and_tamper(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench.analysis import analyze_dataset
    from jiuwenswarm.genesis_workbench.batch_store import BatchWriter

    path = tmp_path / "table.csv"
    path.write_text('id,amount,currency,note\n' + ''.join(
        f'{i},0.01,CNY,"a\nb"\n' for i in range(10001)
    ), encoding="utf-8-sig", newline="")
    original = BatchWriter.add

    def interrupt(self, row, offset=0):
        if self.count == 1200:
            raise OSError
        original(self, row, offset)

    with monkeypatch.context() as patch:
        patch.setattr(BatchWriter, "add", interrupt)
        with pytest.raises(OSError):
            _import(tmp_path, path)
    assert not list((tmp_path / "work/datasets").glob("ds_*"))
    meta, info, sample = _import(tmp_path, path)
    assert info["resumed_rows"] == 1000 and sample[0]["note"] == "a\nb"
    assert meta["coverage"]["status"] == "unknown"
    result = analyze_dataset(tmp_path, meta["dataset_id"], "amount", metric="sum", value_column="amount", unit_column="currency")
    assert str(result["summary"]["total"]) == "100.01" and result["derivation"]["status"] != "verified"
    assert [int(r["id"]) for r in load_dataset(tmp_path, meta["dataset_id"])[1]] == list(range(10001))
    (tmp_path / "work/datasets" / meta["dataset_id"] / "1.json").write_bytes(b"[]")
    with pytest.raises(WorkbenchError, match=".*"):
        load_dataset(tmp_path, meta["dataset_id"])


def test_desktop_budget_refuses_overflow(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import batch_store

    monkeypatch.setenv("WORKPAL_DATA_PROFILE", "invented")
    assert batch_store.budget().rows == 50_000
    monkeypatch.setattr(batch_store, "budget", lambda: batch_store.Budget(3, 4096, 10240))
    path = tmp_path / "table.tsv"
    path.write_text("id\n1\n2\n3\n4\n")
    with pytest.raises(WorkbenchError) as exc:
        _import(tmp_path, path)
    assert exc.value.code == "DATASET_BUDGET_EXCEEDED"
    assert not list((tmp_path / "work/datasets").glob("ds_*"))


def test_xlsx_ignores_stale_dimensions_but_refuses_formulas(tmp_path):
    from openpyxl import Workbook

    path = tmp_path / "table.xlsx"
    book = Workbook(write_only=True)
    sheet = book.create_sheet()
    sheet.append(["id"])
    sheet.append(["=1+1"])
    book.save(path)
    with pytest.raises(WorkbenchError) as exc:
        _import(tmp_path, path)
    assert exc.value.code == "WORKBOOK_FORMULA"


def test_bulk_excel_uses_literal_strings_and_exact_values(tmp_path):
    path = tmp_path / "ledger.csv"
    path.write_text("id,text\n" + "".join(f"{i},=1+1\n" for i in range(10001)))
    meta, _, _ = _import(tmp_path, path)
    rows = load_dataset(tmp_path, meta["dataset_id"])[1]
    out = export_records_to_excel(rows, literal_text=True, runs_base_dir=tmp_path)
    book = load_workbook(out["file_path"], read_only=True)
    try:
        values = book["明细数据"].rows
        next(values)
        assert next(values)[1].data_type == "s"
        assert sum(1 for _ in values) == 10000
    finally:
        book.close()


@pytest.mark.parametrize("fault", ["stable", "changed", "missing", "revoked", "duplicate", "wrong_tab", "reordered"])
async def test_bulk_registered_pages_fail_closed(tmp_path, fault):
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    tab = "tab_" + "a" * 32
    calls = []

    async def read(tool, args):
        seq = len(calls)
        calls.append(tool)
        if seq == 1 and fault == "revoked":
            collector.runtime_permissions = frozenset(["read_api_data"])
        data = {"ok": True, "sequence": seq, "done": seq == 4}
        if seq == 4:
            data.update(pages_fetched=2, second_pages=2, count=2, scope_digest="f" * 64, source_url="https://fixture.test/api")
        else:
            key = [1, 2, 2, 1][seq]
            if seq == 1 and fault == "duplicate":
                key = 1
            if seq == 2 and fault == "reordered":
                data["sequence"] = 1
            row = {"id": key, "qty": 5 if seq == 3 and fault == "changed" else 3}
            data.update(records=[] if seq == 2 and fault == "missing" else [row], continuation=f"next{seq}")
            data["pass"] = 1 if seq < 2 else 2
        return True, json.dumps(data)

    async def check():
        pass

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto", context_tab_id=tab,
        check_runtime_access=check, runtime_permissions=frozenset(["read_api_data", "fetch_paginated"]),
        read_target_tabs={tab: "orders"}, read_targets={"orders": ["https://fixture.test"]}, browser_snapshot_available=True,
        allowed_origins=["https://fixture.test"], read_registered_browser=read,
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    result = json.loads(await tools["workbench_capture_api_dataset"].invoke({
        "req_id": "r1", "dataset_name": "Orders", "fetch_all_pages": True, "max_records": 12000,
        "scope_filters": {}, "record_key": "id", "tab_id": "tab_" + "b" * 32 if fault == "wrong_tab" else tab,
    }))
    assert collector.full_scope_unverified
    if fault == "stable":
        assert result["ok"] and result["coverage"]["consistency"] == "matched", result
        assert result["coverage"]["status"] == "unknown"
    else:
        assert result["ok"] is False
        assert not list((tmp_path / "work/datasets").glob("ds_*"))
        if fault == "wrong_tab":
            assert not calls
        if fault == "revoked":
            assert len(calls) == 2


def test_stream_snapshot_cannot_bypass_key_proof(tmp_path):
    from jiuwenswarm.genesis_workbench.batch_store import BatchWriter

    proof = dict(
        protocol="snapshot_v1", scope_digest="a" * 64, snapshot_digest="b" * 64,
        key_digest=hashlib.sha256(b"[1,1]").hexdigest(), grain="item", scope_fields=[], page_rows=[2],
        received_rows=2, terminated=True, key_path="id",
    )
    with BatchWriter(tmp_path) as writer:
        writer.add({"id": 1})
        writer.add({"id": 1})
        with pytest.raises(WorkbenchError):
            writer.finish("bad", "api_capture", provenance={
                "coverage": {"status": "complete", "channel": "api_capture"}, "collection": proof,
            })
    assert not list((tmp_path / "work/datasets").glob("ds_*"))


async def test_permission_loss_before_file_publish(tmp_path):
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    path = tmp_path / "ledger.csv"
    path.write_text("id\n1\n2\n")
    checks = []

    async def check():
        if checks:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "revoked")
        checks.append(1)

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto", check_runtime_access=check,
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    result = json.loads(await tools["workbench_import_downloaded_file"].invoke({
        "file_path": str(path), "dataset_name": "ledger",
    }))
    assert result["ok"] is False and result["code"] == "WORKBENCH_PERMISSION_CHANGED"
    assert not list((tmp_path / "work/datasets").glob("ds_*"))


def test_byte_budget_preview_wide_inputs(tmp_path):
    from jiuwenswarm.genesis_workbench.datasets import inspect_dataset

    path = tmp_path / "wide.csv"
    path.write_text("id,text\n" + "".join(f"{i}," + "n" * 90000 + "\n" for i in range(100)))
    meta, _, sample = _import(tmp_path, path)
    assert not sample
    view = inspect_dataset(tmp_path, meta["dataset_id"], limit=5)
    assert 0 < view["catalog_sample_rows"] < 100
    assert len(view["records"]) == 5 and view["has_more"]


def test_profile_boundaries_and_disk_reserve(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from jiuwenswarm.genesis_workbench import batch_store

    for profile, rows, mib in (("compact", 50000, 32), ("standard", 200000, 128), ("large", 1000000, 512)):
        monkeypatch.setenv("WORKPAL_DATA_PROFILE", profile)
        size = mib * 1024 ** 2
        batch_store.check_size(rows, size)
        for n, amount in ((rows + 1, size), (rows, size + 1)):
            with pytest.raises(WorkbenchError) as exc:
                batch_store.check_size(n, amount)
            assert exc.value.code == "DATASET_BUDGET_EXCEEDED"
    monkeypatch.setattr(batch_store.shutil, "disk_usage", lambda path: SimpleNamespace(free=512 * 1024 ** 2 - 1))
    with pytest.raises(WorkbenchError) as exc:
        _save(tmp_path, [{"id": 1}])
    assert exc.value.code == "DATASET_DISK_LOW"


def test_checkpoint_cannot_move_between_files(tmp_path):
    from jiuwenswarm.genesis_workbench.batch_store import BatchWriter

    with pytest.raises(OSError):
        with BatchWriter(tmp_path, "first") as first:
            first.add({"id": "a"}, 10)
            first.flush()
            raise OSError
    replacement = BatchWriter(tmp_path, "second")
    first.stage.rename(replacement.stage)
    with pytest.raises(WorkbenchError) as exc:
        with replacement:
            replacement.restore()
    assert exc.value.code == "CHECKPOINT_INVALID"


async def test_cancel_at_verification_does_not_commit(tmp_path, monkeypatch):
    import asyncio
    from threading import Event
    from jiuwenswarm.genesis_workbench.batch_store import DatasetRows, publication_guard
    from jiuwenswarm.genesis_workbench.table_ingest import import_table

    started, release = Event(), Event()
    original = DatasetRows.verify

    def pause(scan):
        original(scan)
        started.set()
        assert release.wait(10)

    monkeypatch.setattr(DatasetRows, "verify", pause)
    path = tmp_path / "export.csv"
    path.write_text("id\n10\n11\n")
    with publication_guard(None) as cancel:
        task = asyncio.create_task(asyncio.to_thread(import_table, tmp_path, "orders", str(path), "table", None, cancel))
        assert await asyncio.to_thread(started.wait, 10)
        cancel.set()
        release.set()
        with pytest.raises(WorkbenchError) as exc:
            await task
    assert exc.value.code == "COLLECTION_INTERRUPTED"
    assert not list((tmp_path / "work/datasets").glob("ds_*"))


def test_large_profile_recompute_from_file(tmp_path, monkeypatch):
    """Set WORKPAL_SCALE_TEST_ROWS=1000000 to repeat the full desktop capacity probe."""
    import os
    from jiuwenswarm.genesis_workbench.analysis import analyze_dataset, read_calculation

    count = int(os.environ.get("WORKPAL_SCALE_TEST_ROWS", "10001"))
    assert 1 <= count <= 1000000
    monkeypatch.setenv("WORKPAL_DATA_PROFILE", "large")
    path = tmp_path / "ledger.csv"
    with path.open("w", encoding="utf8") as stream:
        stream.write("id,group,amount,unit\n")
        for i in range(count):
            stream.write(f"{i},{i % 10},0.01,CNY\n")
    meta, _, _ = _import(tmp_path, path)
    result = analyze_dataset(
        tmp_path, meta["dataset_id"], "total", metric="sum", group_column="group", value_column="amount", unit_column="unit",
    )
    evidence = read_calculation(tmp_path, *load_dataset(tmp_path, result["dataset_id"]))
    assert evidence["total"] == count / 100 and evidence["included_rows"] == count
    assert evidence["status"] == "unverified"
    from jiuwenswarm.genesis_workbench.word_report import generate_word_report

    report = generate_word_report(tmp_path, title="Ledger", sections=[{"dataset_id": result["dataset_id"]}])
    assert report["verification"] == "unverified" and report["sections_count"] == 1
    from docx import Document

    doc = Document(report["file_path"])
    assert len(doc.tables) == 1
    assert len(doc.inline_shapes) == 1


@pytest.mark.parametrize("duplicates", [0, 1])
def test_proof_and_conflicting_key_counts_cannot_both_pass(tmp_path, duplicates):
    proof = dict(
        protocol="snapshot_v1", scope_digest="a" * 64, snapshot_digest="b" * 64,
        key_digest=hashlib.sha256(b"[1,2]").hexdigest(), grain="item", scope_fields=[], page_rows=[2],
        received_rows=2, terminated=True, key_path="id",
    )
    meta = save_dataset(
        tmp_path, '[{"id":1},{"id":2}]', name="test", source_app_id="test", source_url="https://example.test",
        pages_fetched=1, source_kind="api_capture", collection=proof,
        coverage={"status": "complete", "distinct_keys": 1, "missing_keys": 0, "duplicate_keys": duplicates},
    )[0]
    assert meta["coverage"]["status"] != "complete"


async def test_revocation_before_word_publish(tmp_path):
    from jiuwenswarm.genesis_workbench.analysis import analyze_dataset
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    source = _save(tmp_path, [{"id": 1}])
    result = analyze_dataset(tmp_path, source["dataset_id"], "report", group_column="id")

    async def revoke():
        raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "revoked")

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto", check_runtime_access=revoke,
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    response = json.loads(await tools["workbench_generate_word_report"].invoke({
        "title": "Review", "sections": [{"dataset_id": result["dataset_id"], "chart_type": "none"}],
    }))
    assert response["code"] == "WORKBENCH_PERMISSION_CHANGED"
    assert not list(tmp_path.rglob("*.docx"))
