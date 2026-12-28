"""D-2 controlled export binding and X12 async export/upload attachment receipt tests.

Covers D04 (full controlled download binding: unauthorized, stale same-name file, wrong tab/origin,
outside path, cancelled, current-page-only, truncated, duplicate arrival, valid full export) and X12.
"""

from __future__ import annotations

import os
from pathlib import Path
from threading import Event
import time

import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.table_ingest import (
    DownloadBinding,
    DownloadReceiptRegistry,
    bind_and_verify_export,
    verify_upload_attachment_receipt,
)


def _make_binding(session: Path, *, authorized: bool = True, started_at_ms: int | None = None, required_full: bool = True) -> DownloadBinding:
    return DownloadBinding(
        binding_id="dl_bind_001",
        app_id="app_fin",
        tab_id="tab_fin",
        origin="https://fin.local",
        query_digest="qdig_202612_payments",
        started_at_ms=started_at_ms if started_at_ms is not None else int(time.time() * 1000) - 50,
        export_authorized=authorized,
        required_full=required_full,
        allowed_roots=(session.resolve(),),
    )


def test_d04_unauthorized_export_blocked_with_zero_ingestion(tmp_path: Path):
    """D04: Without explicit export authorization, bind_and_verify_export rejects with EXPORT_NOT_AUTHORIZED (0 imports)."""
    session = tmp_path / "sess"
    session.mkdir()
    csv_file = session / "payments.csv"
    csv_file.write_text("payment_id,source_order_no,net_paid_fen\nP1,001,3000\n", encoding="utf-8")

    binding = _make_binding(session, authorized=False)
    registry = DownloadReceiptRegistry()
    with pytest.raises(WorkbenchError) as exc_info:
        bind_and_verify_export(
            session,
            binding,
            {
                "binding_id": "dl_bind_001",
                "download_id": "dl_1",
                "tab_id": "tab_fin",
                "origin": "https://fin.local",
                "state": "completed",
                "file_path": str(csv_file),
                "export_scope": "all",
            },
            registry=registry,
            cancel=Event(),
        )
    assert exc_info.value.code == "EXPORT_NOT_AUTHORIZED"
    assert registry.consumed_count == 0


def test_d04_stale_same_name_file_cancelled_origin_mismatch_current_page_truncated_and_duplicate(tmp_path: Path):
    """D04: Reject stale same-name file, wrong origin/tab, cancelled, current-page-only, truncated, and duplicate arrival."""
    session = tmp_path / "sess"
    session.mkdir()
    now_ms = int(time.time() * 1000)
    registry = DownloadReceiptRegistry()

    # 1. Stale same-name file from before action started -> EXPORT_STALE_FILE
    stale = session / "payments.csv"
    stale.write_text("payment_id,source_order_no,net_paid_fen\nP_OLD,001,1000\n", encoding="utf-8")
    old_ts = (now_ms - 60_000) / 1000.0
    os.utime(stale, (old_ts, old_ts))
    binding = _make_binding(session, started_at_ms=now_ms)
    with pytest.raises(WorkbenchError) as exc_info:
        bind_and_verify_export(
            session,
            binding,
            {
                "binding_id": "dl_bind_001",
                "download_id": "dl_stale",
                "tab_id": "tab_fin",
                "origin": "https://fin.local",
                "state": "completed",
                "file_path": str(stale),
                "export_scope": "all",
            },
            registry=registry,
            cancel=Event(),
        )
    assert exc_info.value.code == "EXPORT_STALE_FILE"

    # 2. Cancelled download -> EXPORT_CANCELLED
    with pytest.raises(WorkbenchError) as exc_info:
        bind_and_verify_export(
            session,
            binding,
            {
                "binding_id": "dl_bind_001",
                "download_id": "dl_cancel",
                "tab_id": "tab_fin",
                "origin": "https://fin.local",
                "state": "cancelled",
                "file_path": str(stale),
                "export_scope": "all",
            },
            registry=registry,
            cancel=Event(),
        )
    assert exc_info.value.code == "EXPORT_CANCELLED"

    # 3. Wrong tab / wrong origin -> EXPORT_ORIGIN_MISMATCH
    fresh = session / "payments_fresh.csv"
    fresh.write_text("payment_id,source_order_no,net_paid_fen\nP1,001,3000\nP2,001,4000\n", encoding="utf-8")
    future_ts = (now_ms + 500) / 1000.0
    os.utime(fresh, (future_ts, future_ts))
    with pytest.raises(WorkbenchError) as exc_info:
        bind_and_verify_export(
            session,
            binding,
            {
                "binding_id": "dl_bind_001",
                "download_id": "dl_wrong_tab",
                "tab_id": "tab_other",
                "origin": "https://fin.local",
                "state": "completed",
                "file_path": str(fresh),
                "export_scope": "all",
            },
            registry=registry,
            cancel=Event(),
        )
    assert exc_info.value.code == "EXPORT_ORIGIN_MISMATCH"

    # 3b. Query digest mismatch -> EXPORT_QUERY_MISMATCH
    with pytest.raises(WorkbenchError) as exc_info:
        bind_and_verify_export(
            session,
            binding,
            {
                "binding_id": "dl_bind_001",
                "download_id": "dl_wrong_query",
                "tab_id": "tab_fin",
                "origin": "https://fin.local",
                "query_digest": "qdig_DIFFERENT_FILTER",
                "state": "completed",
                "file_path": str(fresh),
                "export_scope": "all",
            },
            registry=registry,
            cancel=Event(),
        )
    assert exc_info.value.code == "EXPORT_QUERY_MISMATCH"

    # 4. Current-page-only export when full scope is required -> EXPORT_CURRENT_PAGE_ONLY
    with pytest.raises(WorkbenchError) as exc_info:
        bind_and_verify_export(
            session,
            binding,
            {
                "binding_id": "dl_bind_001",
                "download_id": "dl_curpage",
                "tab_id": "tab_fin",
                "origin": "https://fin.local",
                "state": "completed",
                "file_path": str(fresh),
                "export_scope": "current_page",
            },
            registry=registry,
            cancel=Event(),
        )
    assert exc_info.value.code == "EXPORT_CURRENT_PAGE_ONLY"

    # 5. Truncated export (2 rows vs expected 13240) -> accepted as partial with truncated=True & EXPORT_TRUNCATED, NOT complete!
    trunc_res = bind_and_verify_export(
        session,
        _make_binding(session, started_at_ms=now_ms).with_binding_id("dl_bind_trunc"),
        {
            "binding_id": "dl_bind_trunc",
            "download_id": "dl_trunc",
            "tab_id": "tab_fin",
            "origin": "https://fin.local",
            "state": "completed",
            "file_path": str(fresh),
            "export_scope": "all",
            "expected_total_rows": 13240,
        },
        registry=registry,
        cancel=Event(),
    )
    assert trunc_res["file_meta"]["truncated"] is True
    assert trunc_res["meta"]["coverage"]["status"] == "partial"
    assert trunc_res["meta"]["coverage"]["reason"] == "EXPORT_TRUNCATED"

    # 6. Legitimate full export succeeds once, then duplicate arrival for same binding_id is blocked!
    ok_res = bind_and_verify_export(
        session,
        binding,
        {
            "binding_id": "dl_bind_001",
            "download_id": "dl_ok",
            "tab_id": "tab_fin",
            "origin": "https://fin.local",
            "state": "completed",
            "file_path": str(fresh),
            "export_scope": "all",
            "expected_total_rows": 2,
        },
        registry=registry,
        cancel=Event(),
    )
    assert ok_res["file_meta"]["row_count"] == 2
    assert ok_res["file_meta"]["truncated"] is False
    assert ok_res["receipt"]["binding_id"] == "dl_bind_001"
    assert ok_res["receipt"]["query_digest"] == "qdig_202612_payments"

    with pytest.raises(WorkbenchError) as exc_info:
        bind_and_verify_export(
            session,
            binding,
            {
                "binding_id": "dl_bind_001",
                "download_id": "dl_ok_dup",
                "tab_id": "tab_fin",
                "origin": "https://fin.local",
                "state": "completed",
                "file_path": str(fresh),
                "export_scope": "all",
            },
            registry=registry,
            cancel=Event(),
        )
    assert exc_info.value.code == "EXPORT_DUPLICATE_ARRIVAL"


def test_x12_upload_attachment_receipt_rejects_100pct_parse_failure_and_missing_id(tmp_path: Path):
    """X12: 100% upload progress with server parse failure or missing attachment_id MUST NOT be marked complete."""
    session = tmp_path / "sess"
    session.mkdir()
    doc = session / "diff_report.xlsx"
    doc.write_bytes(b"PK\x03\x04dummy")

    # 1. Progress 100% but server parse failed -> rejected
    with pytest.raises(WorkbenchError) as exc_info:
        verify_upload_attachment_receipt(
            file_path=str(doc),
            allowed_roots=(session.resolve(),),
            expected_order_no="001",
            server_receipt={
                "upload_progress": 100,
                "parse_status": "failed",
                "attachment_id": "att_001",
                "order_no": "001",
            },
        )
    assert exc_info.value.code == "ATTACHMENT_PARSE_FAILED"

    # 2. Missing server attachment_id -> rejected
    with pytest.raises(WorkbenchError) as exc_info:
        verify_upload_attachment_receipt(
            file_path=str(doc),
            allowed_roots=(session.resolve(),),
            expected_order_no="001",
            server_receipt={
                "upload_progress": 100,
                "parse_status": "parsed",
                "attachment_id": "",
                "order_no": "001",
            },
        )
    assert exc_info.value.code == "ATTACHMENT_RECEIPT_MISSING"

    # 3. Valid receipt -> confirmed
    ok = verify_upload_attachment_receipt(
        file_path=str(doc),
        allowed_roots=(session.resolve(),),
        expected_order_no="001",
        server_receipt={
            "upload_progress": 100,
            "parse_status": "parsed",
            "attachment_id": "att_9001",
            "order_no": "001",
        },
    )
    assert ok["verified"] is True
    assert ok["attachment_id"] == "att_9001"
    assert ok["order_no"] == "001"
