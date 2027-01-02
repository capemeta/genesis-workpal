"""Independent Task D acceptance tests: controlled download lifecycle, fail-closed states, publish & 4A query binding (G2-20..21)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Event
import time
from types import SimpleNamespace
from typing import Any
from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_flow import _build_lock, fingerprint
from jiuwenswarm.genesis_workbench.automation_runner import (
    UnifiedAutomationRunner,
    collect_all_controlled_export_step_ids,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.table_ingest import (
    DownloadBinding,
    DownloadReceiptRegistry,
    bind_and_verify_export,
    publish_unique_download,
)
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore


def _make_export_doc(
    namespace: str,
    *,
    download_timeout_ms: int | None = None,
    query_digest: str | None = None,
    query_generation: int | None = None,
    require_verified_query_scope: bool = False,
    expected_total_rows: int | None = None,
) -> dict[str, Any]:
    step: dict[str, Any] = {
        "id": "dl_orders",
        "op": "browser.download",
        "target_ref": "t_export_btn",
        "controlled_export": True,
        "required_full": expected_total_rows is not None,
        "export_scope": "all",
        "dataset_name": "orders_export",
    }
    if download_timeout_ms is not None:
        step["download_timeout_ms"] = download_timeout_ms
    if query_digest is not None:
        step["query_digest"] = query_digest
    if query_generation is not None:
        step["query_generation"] = query_generation
    if require_verified_query_scope:
        step["require_verified_query_scope"] = True
    if expected_total_rows is not None:
        step["expected_total_rows"] = expected_total_rows
    definition = {
        "schema_version": 2,
        "kind": "workbench_automation_flow",
        "purpose": "automation",
        "recording_contract": 2,
        "app_ref": "app_erp",
        "inputs": {},
        "policy": {"risk_tier": "readonly", "max_pages": 1, "max_rows": 100},
        "steps": [step],
    }
    catalog = {
        "app_id": "app_erp",
        "entry_page": {"path_prefix": "/orders"},
        "input_meta": {},
        "step_labels": {"dl_orders": "导出采购订单"},
        "columns": {},
        "targets": {
            "t_export_btn": {
                "label": "导出按钮",
                "cardinality": "one",
                "frame_chain": [],
                "strategies": [{"by": "id", "value": "btn-export-orders"}],
            },
        },
        "review_items": [],
    }
    lock = _build_lock(definition, catalog)
    return {
        "revision": {
            "flow_ref": {
                "namespace": namespace,
                "task_id": "task_dl_d1",
                "revision": 1,
                "definition_digest": fingerprint(definition, lock),
            },
            "definition": definition,
            "lock": lock,
        },
        "catalog": catalog,
        "name": "受控订单导出",
    }


class _ScriptedDownloadDriver:
    """Deterministic driver simulating Electron begin/exec/consume/close controlled download flows."""

    def __init__(
        self,
        export_dir: Path,
        *,
        pending_count: int = 0,
        terminal_state: str = "completed",
        terminal_error: str | None = None,
        duplicate_count: int = 0,
        csv_body: str = "order_no,amount\nPO001,100\nPO002,200\n",
        filename: str = "orders.csv",
        tamper_query_generation: int | None = None,
        tamper_total_bytes: int | None = None,
        delete_before_consume: bool = False,
        cancel_on_poll: Event | None = None,
    ) -> None:
        self.export_dir = export_dir
        self.pending_count = pending_count
        self.terminal_state = terminal_state
        self.terminal_error = terminal_error
        self.duplicate_count = duplicate_count
        self.csv_body = csv_body
        self.filename = filename
        self.tamper_query_generation = tamper_query_generation
        self.tamper_total_bytes = tamper_total_bytes
        self.delete_before_consume = delete_before_consume
        self.cancel_on_poll = cancel_on_poll

        self.begin_calls: list[dict[str, Any]] = []
        self.exec_calls: list[dict[str, Any]] = []
        self.consume_calls: int = 0
        self.close_calls: list[dict[str, Any]] = []
        self._active: dict[str, Any] | None = None
        self._staged_path: Path | None = None

    def begin(self, tab_id: str, run_id: str, expected_origin: str) -> dict[str, Any]:
        return {"ok": True, "tabId": tab_id, "runId": run_id, "origin": expected_origin}

    def end(self, tab_id: str) -> dict[str, Any]:
        return {"ok": True, "tabId": tab_id}

    def set_mask(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    def begin_controlled_download(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.begin_calls.append(payload)
        self._active = dict(payload)
        return {"ok": True, "bindingId": payload["bindingId"]}

    def exec_step(self, tab_id: str, req: dict[str, Any]) -> dict[str, Any]:
        self.exec_calls.append(req)
        if req.get("op") == "browser.download" and not req.get("dryRun") and self._active is not None:
            staging = self.export_dir / ".staging"
            staging.mkdir(parents=True, exist_ok=True)
            staged = staging / f"{self._active['bindingId']}_{self.filename}"
            staged.write_text(self.csv_body, encoding="utf-8")
            future_ts = (int(self._active["startedAtMs"]) + 200) / 1000.0
            os.utime(staged, (future_ts, future_ts))
            self._staged_path = staged
        return {"ok": True, "observed": {"dispatch": "dispatched", "downloadTriggered": True}}

    def consume_controlled_download(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.consume_calls += 1
        if self.cancel_on_poll is not None and self.consume_calls >= 1:
            self.cancel_on_poll.set()
            return {"ok": False, "error": "EXPORT_PENDING", "phase": "downloading"}
        if self.consume_calls <= self.pending_count:
            return {"ok": False, "error": "EXPORT_PENDING", "phase": "downloading"}
        assert self._active is not None and self._staged_path is not None
        if self.delete_before_consume and self._staged_path.exists():
            self._staged_path.unlink()
        actual_size = self._staged_path.stat().st_size if self._staged_path.exists() else 0
        receipt: dict[str, Any] = {
            "binding_id": self._active["bindingId"],
            "download_id": f"dl_{self._active['bindingId']}",
            "tab_id": tab_id,
            "origin": self._active["origin"],
            "state": self.terminal_state,
            "file_path": str(self._staged_path),
            "filename": self.filename,
            "total_bytes": self.tamper_total_bytes if self.tamper_total_bytes is not None else actual_size,
            "received_bytes": actual_size,
            "mtime_ms": int(time.time() * 1000) + 10,
            "export_scope": self._active["exportScope"],
        }
        if self._active.get("queryDigest"):
            receipt["query_digest"] = self._active["queryDigest"]
        if self.tamper_query_generation is not None:
            receipt["query_generation"] = self.tamper_query_generation
        elif self._active.get("queryGeneration") is not None:
            receipt["query_generation"] = self._active["queryGeneration"]
        if self.terminal_error:
            receipt["error"] = self.terminal_error
        if self._active.get("expectedTotalRows") is not None:
            receipt["expected_total_rows"] = self._active["expectedTotalRows"]
        return {"ok": True, "receipt": receipt, "duplicateCount": self.duplicate_count}

    def close_controlled_download(self, tab_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.close_calls.append(payload)
        return {"ok": True}


# ---------------------------------------------------------------------------
# G2-20: Default wait vs explicit 0, cancel, interrupted, failed, rejected, unknown state
# ---------------------------------------------------------------------------

def test_g2_20_default_wait_vs_explicit_zero_and_terminal_states(tmp_path: Path):
    ns = "ns_task_d_g220"

    # 1. Production default guard: authorized_export_steps defaults to empty set -> rejected with 0 clicks
    runner_default = UnifiedAutomationRunner(
        driver=_ScriptedDownloadDriver(tmp_path / "unauth"),
        run_store=RunStateStore(tmp_path / "runs_unauth"),
    )
    assert runner_default.authorized_export_steps == set()
    with pytest.raises(WorkbenchError) as exc_unauth:
        runner_default.execute(
            document=_make_export_doc(ns),
            namespace=ns,
            tab_id="tab_1",
            expected_origin="https://erp.example.local",
            inputs={},
            execution_mode="execute",
        )
    assert exc_unauth.value.code == "EXPORT_NOT_AUTHORIZED"
    assert len(runner_default.driver.exec_calls) == 0

    # 2. Omitted download_timeout_ms uses 10s default wait (polls across pending_count=2, 1 click only!)
    dir_def = tmp_path / "exp_default"
    dir_def.mkdir()
    drv_def = _ScriptedDownloadDriver(dir_def, pending_count=2)
    run_def = UnifiedAutomationRunner(driver=drv_def, run_store=RunStateStore(tmp_path / "runs_def"))
    run_def.export_session_dir = dir_def
    run_def.authorized_export_steps = {"dl_orders"}
    res_def = run_def.execute(
        document=_make_export_doc(ns, download_timeout_ms=None),
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_def["status"] == "completed"
    assert len(drv_def.exec_calls) == 1
    assert drv_def.consume_calls == 3
    assert res_def["exports"]["dl_orders"]["coverage_status"] == "unknown"

    truncated = run_def.execute(
        document=_make_export_doc(ns, expected_total_rows=100),
        namespace=ns, tab_id="tab_1", expected_origin="https://erp.example.local",
        inputs={}, execution_mode="execute",
    )
    assert truncated["status"] != "completed"
    assert truncated["stop_reason"] == "EXPORT_TRUNCATED"
    assert truncated["exports"]["dl_orders"]["coverage_status"] == "partial"

    # 3. Explicit download_timeout_ms=0 polls EXACTLY ONCE, returns EXPORT_PENDING, closes attempt, 0 re-clicks!
    dir_zero = tmp_path / "exp_zero"
    dir_zero.mkdir()
    drv_zero = _ScriptedDownloadDriver(dir_zero, pending_count=1)
    run_zero = UnifiedAutomationRunner(driver=drv_zero, run_store=RunStateStore(tmp_path / "runs_zero"))
    run_zero.export_session_dir = dir_zero
    run_zero.authorized_export_steps = {"dl_orders"}
    res_zero = run_zero.execute(
        document=_make_export_doc(ns, download_timeout_ms=0),
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_zero["status"] != "completed"
    assert res_zero["stop_reason"] == "EXPORT_PENDING"
    assert len(drv_zero.exec_calls) == 1
    assert drv_zero.consume_calls == 1
    assert len(drv_zero.close_calls) == 1 and drv_zero.close_calls[0]["reason"] == "timeout"

    # 4. Cancel during polling -> EXPORT_CANCELLED + closes attempt + 0 re-clicks
    dir_cancel = tmp_path / "exp_cancel"
    dir_cancel.mkdir()
    cancel_ev = Event()
    drv_cancel = _ScriptedDownloadDriver(dir_cancel, pending_count=5, cancel_on_poll=cancel_ev)
    run_cancel = UnifiedAutomationRunner(driver=drv_cancel, run_store=RunStateStore(tmp_path / "runs_cancel"))
    run_cancel.export_session_dir = dir_cancel
    run_cancel.authorized_export_steps = {"dl_orders"}
    run_cancel.cancel_event = cancel_ev
    res_cancel = run_cancel.execute(
        document=_make_export_doc(ns, download_timeout_ms=2000),
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_cancel["status"] != "completed"
    assert res_cancel["stop_reason"] == "EXPORT_CANCELLED"
    assert len(drv_cancel.exec_calls) == 1
    assert len(drv_cancel.close_calls) == 1 and drv_cancel.close_calls[0]["reason"] == "cancelled"

    # 5. Distinct terminal states: cancelled, interrupted, failed, rejected (FORBIDDEN_FILE_TYPE), unknown state
    cases = [
        ("cancelled", None, "EXPORT_CANCELLED"),
        ("interrupted", None, "EXPORT_INTERRUPTED"),
        ("failed", None, "EXPORT_FAILED"),
        ("rejected", "FORBIDDEN_FILE_TYPE", "FORBIDDEN_FILE_TYPE"),
        ("mystery_state", None, "EXPORT_STATE_UNVERIFIED"),
    ]
    for state, term_err, expected_code in cases:
        d_dir = tmp_path / f"exp_{state}"
        d_dir.mkdir()
        drv = _ScriptedDownloadDriver(d_dir, terminal_state=state, terminal_error=term_err)
        runner = UnifiedAutomationRunner(driver=drv, run_store=RunStateStore(tmp_path / f"runs_{state}"))
        runner.export_session_dir = d_dir
        runner.authorized_export_steps = {"dl_orders"}
        res = runner.execute(
            document=_make_export_doc(ns),
            namespace=ns,
            tab_id="tab_1",
            expected_origin="https://erp.example.local",
            inputs={},
            execution_mode="execute",
        )
        assert res["status"] != "completed", (state, res)
        assert res["stop_reason"] == expected_code, (state, res)
        assert len(drv.exec_calls) == 1
        assert len(drv.close_calls) == 1


# ---------------------------------------------------------------------------
# G2-21: Non-overwriting publish (link + fallback), durable restart dedupe, 4A query scope & non-full coverage
# ---------------------------------------------------------------------------

def test_g2_21_publish_unique_download_never_overwrites_with_link_and_fallback(tmp_path: Path, monkeypatch):
    dest = tmp_path / "exports"
    dest.mkdir()
    existing = dest / "orders.csv"
    existing.write_text("original_must_survive\n", encoding="utf-8")

    # 1. Default os.link path preserves existing orders.csv -> orders (1).csv
    tmp1 = tmp_path / "staged_1.csv"
    tmp1.write_text("new_batch_1\n", encoding="utf-8")
    p1 = publish_unique_download(tmp1, dest, "orders.csv")
    assert p1.name == "orders (1).csv"
    assert existing.read_text(encoding="utf-8") == "original_must_survive\n"
    assert p1.read_text(encoding="utf-8") == "new_batch_1\n"
    assert not tmp1.exists()

    # 2. Simulate cross-device / SMB / NFS where os.link raises OSError -> O_CREAT|O_EXCL fallback preserves existing!
    def _fail_link(_src, _dst):
        raise OSError("EXDEV simulated")

    monkeypatch.setattr(os, "link", _fail_link)
    tmp2 = tmp_path / "staged_2.csv"
    tmp2.write_text("new_batch_2\n", encoding="utf-8")
    p2 = publish_unique_download(tmp2, dest, "orders.csv")
    assert p2.name == "orders (2).csv"
    assert existing.read_text(encoding="utf-8") == "original_must_survive\n"
    assert p1.read_text(encoding="utf-8") == "new_batch_1\n"
    assert p2.read_text(encoding="utf-8") == "new_batch_2\n"
    assert not tmp2.exists()


def test_g2_21_cross_restart_durable_registry_query_scope_and_non_full_coverage(tmp_path: Path):
    ns = "ns_task_d_g221"
    session = tmp_path / "sess"
    session.mkdir()
    reg_path = session / "controlled_download_receipts.json"

    # 1. Durable registry survives restart (blocks duplicate binding_id & download_id on fresh instance!)
    pub_dir = session / "exports"
    pub_dir.mkdir()
    (pub_dir / "orders.csv").write_text("prior_export\n", encoding="utf-8")

    staging = session / ".staging"
    staging.mkdir()
    staged_file = staging / "dlb_r1_orders.csv"
    staged_file.write_text("order_no,amount\nPO001,100\nPO002,200\n", encoding="utf-8")
    now_ms = int(time.time() * 1000)
    os.utime(staged_file, ((now_ms + 200) / 1000.0, (now_ms + 200) / 1000.0))

    binding = DownloadBinding(
        binding_id="dlb_r1",
        app_id="erp",
        tab_id="tab_1",
        origin="https://erp.example.local",
        query_digest="sha256_real_4a_scope",
        query_generation=7,
        require_verified_query_scope=True,
        started_at_ms=now_ms,
        export_authorized=True,
        required_full=True,
        allowed_roots=(session.resolve(),),
        publish_dir=pub_dir,
        run_id="run_r1",
        step_id="dl_orders",
    )
    reg1 = DownloadReceiptRegistry(storage_path=reg_path)
    out = bind_and_verify_export(
        session,
        binding,
        {
            "binding_id": "dlb_r1",
            "download_id": "dl_r1_001",
            "tab_id": "tab_1",
            "origin": "https://erp.example.local",
            "query_digest": "sha256_real_4a_scope",
            "query_generation": 7,
            "state": "completed",
            "file_path": str(staged_file),
            "filename": "orders.csv",
            "total_bytes": staged_file.stat().st_size,
            "received_bytes": staged_file.stat().st_size,
            "export_scope": "all",
            "expected_total_rows": 2,
        },
        registry=reg1,
        cancel=Event(),
    )
    # Non-overwriting publish preserved prior_export and created orders (1).csv!
    assert (pub_dir / "orders.csv").read_text(encoding="utf-8") == "prior_export\n"
    assert Path(out["receipt"]["published_path"]).name == "orders (1).csv"
    # Even when row_count == expected_total_rows, file export NEVER claims "complete" full-scope certification!
    assert out["receipt"]["coverage_status"] == "unknown"
    assert out["receipt"]["coverage_reason"] == "FILE_SCOPE_ONLY"
    assert reg_path.is_file()

    # Simulate process restart: fresh DownloadReceiptRegistry reads reg_path and rejects replay!
    reg_after_restart = DownloadReceiptRegistry(storage_path=reg_path)
    assert reg_after_restart.is_consumed("dlb_r1")
    assert reg_after_restart.is_consumed("other_binding", "dl_r1_001")
    with pytest.raises(WorkbenchError) as exc_dup:
        bind_and_verify_export(
            session,
            binding,
            {
                "binding_id": "dlb_r1",
                "download_id": "dl_r1_001",
                "tab_id": "tab_1",
                "origin": "https://erp.example.local",
                "query_digest": "sha256_real_4a_scope",
                "query_generation": 7,
                "state": "completed",
                "file_path": out["receipt"]["published_path"],
                "export_scope": "all",
            },
            registry=reg_after_restart,
            cancel=Event(),
        )
    assert exc_dup.value.code == "EXPORT_DUPLICATE_ARRIVAL"

    # 2. Corrupted durable registry file fails closed (EXPORT_RECEIPT_CORRUPTED)
    bad_reg_path = session / "corrupted_reg.json"
    bad_reg_path.write_text("{broken json", encoding="utf-8")
    with pytest.raises(WorkbenchError) as exc_corrupt:
        DownloadReceiptRegistry(storage_path=bad_reg_path)
    assert exc_corrupt.value.code == "EXPORT_RECEIPT_CORRUPTED"

    # 3. 4A query scope enforcement: require_verified_query_scope without real query_digest -> 0 clicks!
    dir_q = tmp_path / "exp_query"
    dir_q.mkdir()
    drv_q = _ScriptedDownloadDriver(dir_q)
    run_q = UnifiedAutomationRunner(driver=drv_q, run_store=RunStateStore(tmp_path / "runs_q"))
    run_q.export_session_dir = dir_q
    run_q.authorized_export_steps = {"dl_orders"}
    res_no_q = run_q.execute(
        document=_make_export_doc(ns, query_digest=None, require_verified_query_scope=True),
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_no_q["status"] != "completed"
    assert res_no_q["stop_reason"] == "EXPORT_QUERY_UNVERIFIED"
    assert len(drv_q.exec_calls) == 0  # Zero clicks before verified query digest!

    # 4. Query generation drift between trigger (7) and receipt (8) -> EXPORT_QUERY_MISMATCH
    drv_qdrift = _ScriptedDownloadDriver(dir_q, tamper_query_generation=8)
    run_qdrift = UnifiedAutomationRunner(driver=drv_qdrift, run_store=RunStateStore(tmp_path / "runs_qdrift"))
    run_qdrift.export_session_dir = dir_q
    run_qdrift.authorized_export_steps = {"dl_orders"}
    res_qdrift = run_qdrift.execute(
        document=_make_export_doc(ns, query_digest="real_digest_v7", query_generation=7, require_verified_query_scope=True),
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_qdrift["status"] != "completed"
    assert res_qdrift["stop_reason"] == "EXPORT_QUERY_MISMATCH"

    # 5. File disappeared mid-wait & byte-size mismatch
    drv_gone = _ScriptedDownloadDriver(dir_q, delete_before_consume=True)
    run_gone = UnifiedAutomationRunner(driver=drv_gone, run_store=RunStateStore(tmp_path / "runs_gone"))
    run_gone.export_session_dir = dir_q
    run_gone.authorized_export_steps = {"dl_orders"}
    res_gone = run_gone.execute(
        document=_make_export_doc(ns),
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_gone["status"] != "completed"
    assert res_gone["stop_reason"] in {"FILE_NOT_FOUND", "EXPORT_FILE_MISSING", "TABLE_FILE_NOT_FOUND"}

    # 6. Corrupted file fails ingest BEFORE publishing into exports/ (zero pollution!)
    dir_bad = tmp_path / "exp_corrupt_csv"
    dir_bad.mkdir()
    drv_bad = _ScriptedDownloadDriver(dir_bad, csv_body="", filename="empty.csv")
    run_bad = UnifiedAutomationRunner(driver=drv_bad, run_store=RunStateStore(tmp_path / "runs_bad"))
    run_bad.export_session_dir = dir_bad
    run_bad.authorized_export_steps = {"dl_orders"}
    res_bad = run_bad.execute(
        document=_make_export_doc(ns),
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_bad["status"] != "completed"
    assert not (dir_bad / "exports" / "empty.csv").exists()

    drv_inc = _ScriptedDownloadDriver(dir_q, tamper_total_bytes=99999)
    run_inc = UnifiedAutomationRunner(driver=drv_inc, run_store=RunStateStore(tmp_path / "runs_inc"))
    run_inc.export_session_dir = dir_q
    run_inc.authorized_export_steps = {"dl_orders"}
    res_inc = run_inc.execute(
        document=_make_export_doc(ns),
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_inc["status"] != "completed"
    assert res_inc["stop_reason"] == "EXPORT_FILE_INCOMPLETE"

    # 7. Real run_id is persisted in controlled_download_receipts.json after successful execute()
    dir_rid = tmp_path / "exp_rid"
    dir_rid.mkdir()
    drv_rid = _ScriptedDownloadDriver(dir_rid)
    run_rid = UnifiedAutomationRunner(driver=drv_rid, run_store=RunStateStore(tmp_path / "runs_rid"))
    run_rid.export_session_dir = dir_rid
    run_rid.authorized_export_steps = {"dl_orders"}
    res_rid = run_rid.execute(
        document=_make_export_doc(ns),
        namespace=ns,
        tab_id="tab_1",
        expected_origin="https://erp.example.local",
        inputs={},
        execution_mode="execute",
    )
    assert res_rid["status"] == "completed"
    persisted = DownloadReceiptRegistry(storage_path=dir_rid / "controlled_download_receipts.json")
    assert persisted.consumed_count == 1
    first_rec = next(iter(persisted._consumed_bindings.values()))
    assert first_rec["run_id"] == res_rid["run_id"] and first_rec["run_id"] != ""


# ---------------------------------------------------------------------------
# Plan A: HTTP /task-drafts/automation/{draft_id}/run user-owned guided_auto auto-authorization
# ---------------------------------------------------------------------------

def _store_custom_automation_draft(
    tmp_path: Path,
    scope: dict[str, str],
    doc: dict[str, Any],
) -> tuple[DraftStore, str]:
    store = DraftStore(tmp_path, scope)
    draft_id = "dft_" + "a" * 24
    # Patch namespace to match store.namespace and persist directly into drafts dir
    doc = json.loads(json.dumps(doc))
    doc["revision"]["flow_ref"]["namespace"] = store.namespace
    doc["draft_id"] = draft_id
    doc["draft_kind"] = "automation_flow"
    doc["app_id"] = scope["app_id"]
    doc["agent_id"] = scope["agent_id"]
    doc["mode"] = scope["mode"]
    doc["edit_version"] = 1
    drafts_root = tmp_path / "task_drafts" / store.namespace
    drafts_root.mkdir(parents=True, exist_ok=True)
    # Persist using DraftStore's actual internal layout by overriding load_automation_document in test or writing file
    return store, draft_id


@pytest.mark.asyncio
async def test_plan_a_http_run_auto_authorizes_user_guided_auto_controlled_export_and_preserves_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Plan A: guided_auto user-owned draft auto-authorizes controlled export while read_only, wrong origin,
    mixed write flows, single_step_id, and Task D download safety gates stay strictly enforced."""
    owner = "u-alice"
    app_id = "app_erp"
    agent_id = "default-general"
    allowed_origin = "https://erp.example.local"

    def _make_scope(a_id: str, ag_id: str, mode: str) -> dict[str, str]:
        return {
            "owner": owner,
            "app_id": a_id,
            "agent_id": ag_id,
            "mode": mode,
            "policy_digest": "f" * 64,
        }

    scope_guided = _make_scope(app_id, agent_id, "guided_auto")
    store_guided = DraftStore(tmp_path, scope_guided)
    export_doc = _make_export_doc(store_guided.namespace, download_timeout_ms=500)

    # Also build a mixed flow (browser.click + controlled_export) to verify write admission is NEVER bypassed!
    mixed_doc = json.loads(json.dumps(export_doc))
    mixed_doc["revision"]["definition"]["steps"].insert(0, {
        "id": "click_submit",
        "op": "browser.click",
        "target_ref": "t_export_btn",
    })
    mixed_doc["revision"]["lock"] = _build_lock(mixed_doc["revision"]["definition"], mixed_doc["catalog"])
    mixed_doc["revision"]["flow_ref"]["definition_digest"] = fingerprint(
        mixed_doc["revision"]["definition"], mixed_doc["revision"]["lock"],
    )

    # Also build a current_filter flow missing real query_digest to prove Task D 4A guard still fires under Plan A!
    unverified_filter_doc = _make_export_doc(
        store_guided.namespace,
        download_timeout_ms=500,
        query_digest=None,
        require_verified_query_scope=True,
    )

    docs_by_id = {
        "dft_export_only": export_doc,
        "dft_mixed_write": mixed_doc,
        "dft_filter_no_q": unverified_filter_doc,
    }

    def _fake_load_doc(self_store: DraftStore, did: str):
        base = json.loads(json.dumps(docs_by_id[did]))
        base["revision"]["flow_ref"]["namespace"] = self_store.namespace
        return base, base["revision"]["flow_ref"], {}

    monkeypatch.setattr(DraftStore, "load_automation_document", _fake_load_doc)
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)

    run_store = RunStateStore(tmp_path / "runs_plan_a")
    export_dir_expected = (tmp_path / "automation_exports" / store_guided.namespace).resolve()
    driver_holder: dict[str, Any] = {}

    def _runner_factory() -> UnifiedAutomationRunner:
        drv = _ScriptedDownloadDriver(export_dir_expected, pending_count=1)
        driver_holder["latest"] = drv
        return UnifiedAutomationRunner(driver=drv, run_store=run_store, sleep_fn=lambda _: None)

    monkeypatch.setattr(runtime_bridge, "UnifiedAutomationRunner", _runner_factory)
    monkeypatch.setattr(
        runtime_bridge,
        "_resolve_read_targets",
        lambda a_id, _refs, _agent, *_args, **_kw: {a_id: [allowed_origin]},
    )

    fake_execution = SimpleNamespace(
        owner=lambda: owner,
        draft_binding=lambda a_id, ag_id, mode, allow_cached_catalog=False: _make_scope(a_id, ag_id, mode),
        task_access=lambda _owner: {"design": True, "favorite": True},
        origins_for=lambda _a_id, _agent: [allowed_origin],
        agent_for=lambda _ag_id: SimpleNamespace(skills=[], tool_allowlist=[], allowed_origins=[allowed_origin]),
        automation_write_contracts={},
        automation_field_rules={},
        flow_entries={},
        skills_dir=tmp_path / "skills",
    )
    fake_bridge = SimpleNamespace(execution=fake_execution, _resolve_skills_dir=lambda: tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)

    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)

    headers = {"Origin": "http://127.0.0.1:18789", "Host": "127.0.0.1:18789"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18789") as client:
        # 1. Pure controlled-export flow in guided_auto with valid expected_origin -> SUCCEEDS out-of-the-box!
        r_ok = await client.post(
            "/api/v1/genesis/workbench/task-drafts/automation/dft_export_only/run",
            headers=headers,
            json={
                "app_id": app_id,
                "agent_id": agent_id,
                "mode": "guided_auto",
                "tab_id": "tab_erp_1",
                "expected_origin": allowed_origin,
                "execution_mode": "execute",
                "confirm_write_batch": False,
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        body_ok = r_ok.json()
        assert body_ok["status"] == "completed", body_ok
        assert body_ok["counters"]["controlled_exports"] == 1
        assert len(driver_holder["latest"].exec_calls) == 1
        assert (export_dir_expected / "controlled_download_receipts.json").is_file()
        assert (export_dir_expected / "exports" / "orders.csv").is_file()

        # 2. Same draft in read_only mode -> 403 READ_ONLY_POLICY_BLOCKED, ZERO clicks!
        driver_holder.clear()
        r_ro = await client.post(
            "/api/v1/genesis/workbench/task-drafts/automation/dft_export_only/run",
            headers=headers,
            json={
                "app_id": app_id,
                "agent_id": agent_id,
                "mode": "read_only",
                "tab_id": "tab_erp_1",
                "expected_origin": allowed_origin,
                "execution_mode": "execute",
            },
        )
        assert r_ro.status_code == 403, r_ro.text
        assert r_ro.json()["error"]["code"] == "READ_ONLY_POLICY_BLOCKED"
        assert "latest" not in driver_holder

        # 3. Cross-origin or missing expected_origin in guided_auto -> 403 WORKBENCH_ORIGIN_MISMATCH, ZERO clicks!
        r_bad_origin = await client.post(
            "/api/v1/genesis/workbench/task-drafts/automation/dft_export_only/run",
            headers=headers,
            json={
                "app_id": app_id,
                "agent_id": agent_id,
                "mode": "guided_auto",
                "tab_id": "tab_erp_1",
                "expected_origin": "https://evil.example.org",
                "execution_mode": "execute",
            },
        )
        assert r_bad_origin.status_code == 403, r_bad_origin.text
        assert r_bad_origin.json()["error"]["code"] == "WORKBENCH_ORIGIN_MISMATCH"
        assert "latest" not in driver_holder

        # 4. Mixed flow (browser.click + controlled_export) STILL demands confirm_write_batch!
        r_mixed = await client.post(
            "/api/v1/genesis/workbench/task-drafts/automation/dft_mixed_write/run",
            headers=headers,
            json={
                "app_id": app_id,
                "agent_id": agent_id,
                "mode": "guided_auto",
                "tab_id": "tab_erp_1",
                "expected_origin": allowed_origin,
                "execution_mode": "execute",
                "confirm_write_batch": False,
            },
        )
        assert r_mixed.status_code == 403, r_mixed.text
        assert r_mixed.json()["error"]["code"] == "WORKBENCH_WRITE_CONFIRMATION_REQUIRED"
        assert "latest" not in driver_holder

        # 5. Single-step inspection NEVER triggers browser.download!
        r_single = await client.post(
            "/api/v1/genesis/workbench/task-drafts/automation/dft_export_only/run",
            headers=headers,
            json={
                "app_id": app_id,
                "agent_id": agent_id,
                "mode": "guided_auto",
                "tab_id": "tab_erp_1",
                "expected_origin": allowed_origin,
                "single_step_id": "dl_orders",
            },
        )
        # Single-step inspection is a read-only dry run: it may never bind or trigger a controlled download.
        assert r_single.status_code == 200, r_single.text
        single_body = r_single.json()
        assert single_body["execution_mode"] == "dry_run"
        assert single_body["status"] != "completed"
        assert driver_holder["latest"].begin_calls == []
        assert not any(
            call.get("op") == "browser.download" and not call.get("dryRun")
            for call in driver_holder["latest"].exec_calls
        )

        # 6. Task D 4A query-scope guard STILL blocks inside Plan A guided_auto run with ZERO clicks!
        driver_holder.clear()
        r_noq = await client.post(
            "/api/v1/genesis/workbench/task-drafts/automation/dft_filter_no_q/run",
            headers=headers,
            json={
                "app_id": app_id,
                "agent_id": agent_id,
                "mode": "guided_auto",
                "tab_id": "tab_erp_1",
                "expected_origin": allowed_origin,
                "execution_mode": "execute",
            },
        )
        assert r_noq.status_code == 200, r_noq.text
        assert r_noq.json()["stop_reason"] == "EXPORT_QUERY_UNVERIFIED"
        assert len(driver_holder["latest"].exec_calls) == 0

        # Mixed flow with write confirmation but no valid token still never receives export authority.
        driver_holder.clear()
        r_mixed_confirmed = await client.post(
            "/api/v1/genesis/workbench/task-drafts/automation/dft_mixed_write/run",
            headers=headers,
            json={
                "app_id": app_id,
                "agent_id": agent_id,
                "mode": "guided_auto",
                "tab_id": "tab_erp_1",
                "expected_origin": allowed_origin,
                "execution_mode": "execute",
                "confirm_write_batch": True,
            },
        )
        assert r_mixed_confirmed.status_code in {403, 409}, r_mixed_confirmed.text
        if "latest" in driver_holder:
            assert not any(
                c.get("op") == "browser.download" and not c.get("dryRun")
                for c in driver_holder["latest"].exec_calls
            )

    # 7. Helper collects controlled exports nested inside flow.if and loops too
    nested = [
        {"id": "if1", "op": "flow.if", "then": [{"id": "dl_a", "op": "browser.download", "controlled_export": True}], "else": []},
        {"id": "lp1", "op": "flow.loop_table", "steps": [{"id": "dl_b", "op": "browser.download", "controlled_export": True}]},
    ]
    assert collect_all_controlled_export_step_ids(nested) == ["dl_a", "dl_b"]

