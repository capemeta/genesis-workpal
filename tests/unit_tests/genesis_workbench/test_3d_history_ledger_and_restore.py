"""Round 3D verification: full-ledger querying, expected_seq concurrency, leaf failure localization & restore_revision.

Covers G2-22..25, G2-28..29, G5-12..13, G5-16 and end-to-end scenarios 10, 12, 13, 14.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from jiuwenswarm.genesis_auth import dev_server
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_dataset import AutomationDatasetStore
from jiuwenswarm.genesis_workbench.automation_flow import AutomationRevisionRequest
from jiuwenswarm.genesis_workbench.automation_runner import (
    RowLedger,
    UnifiedAutomationRunner,
    build_readonly_write_contract,
)
from jiuwenswarm.genesis_workbench.automation_safety import ConfirmationTokenStore, TrialEvidenceStore
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.skills_recorder import RecordedControlHint, TeachingStep
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore, SaveTeaching
from jiuwenswarm.genesis_workbench.task_planning import digest


def _make_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    run_store: RunStateStore,
    *,
    owner_state: dict[str, str],
    write_contracts: dict[tuple[str, str, str, str], Any] | None = None,
) -> FastAPI:
    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    fake_execution = SimpleNamespace(
        owner=lambda: owner_state["owner"],
        draft_binding=lambda app_id, agent_id, mode, allow_cached_catalog=False: {
            "owner": owner_state["owner"],
            "app_id": app_id,
            "agent_id": agent_id,
            "mode": mode,
            "policy_digest": "e" * 64,
        },
        task_access=lambda _owner: {"design": True, "favorite": True},
        origins_for=lambda _app_id, _agent: ["https://erp.local"],
        agent_for=lambda _agent_id: SimpleNamespace(skills=[], tool_allowlist=[]),
        automation_write_contracts=write_contracts or {},
        automation_field_rules={},
        flow_entries={},
        skills_dir=tmp_path / "skills",
    )
    fake_bridge = SimpleNamespace(execution=fake_execution, _resolve_skills_dir=lambda: tmp_path / "skills")
    monkeypatch.setattr(runtime_bridge, "get_workbench_runtime_bridge", lambda: fake_bridge)
    monkeypatch.setattr(
        runtime_bridge,
        "UnifiedAutomationRunner",
        lambda: UnifiedAutomationRunner(run_store=run_store, sleep_fn=lambda _: None),
    )
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    return app


def _seed_draft_chain_r1_to_r8(tmp_path: Path, scope: dict[str, str]) -> list[dict[str, Any]]:
    store = DraftStore(tmp_path, scope)
    note = store.save_teaching(SaveTeaching(
        app_id=scope["app_id"],
        agent_id=scope["agent_id"],
        mode=scope["mode"],
        scope=store.namespace,
        name="订单审批流程",
        read_only=False,
        version=3,
        page_path="/orders/approve",
        controls={
            "c_1_1": RecordedControlHint(tag="button", role="button", accessibleName="通过", testId="btn-ok-v1"),
            "c_1_2": RecordedControlHint(tag="button", role="button", accessibleName="确认", testId="btn-confirm-v1"),
        },
        steps=[
            TeachingStep(kind="click", frame=1, frame_origin="main", control=1, control_ref="c_1_1"),
            TeachingStep(kind="click", frame=1, frame_origin="main", control=2, control_ref="c_1_2"),
        ],
        gaps=[],
    ))
    revs: list[dict[str, Any]] = []
    cur = store.compile_teaching_note(note["draft_id"], app_id=scope["app_id"], compile_mode="direct")
    revs.append(cur)
    target_id = next(iter(cur["catalog"]["targets"].keys()))
    for rev_idx in range(2, 9):
        cur = store.revise_automation_draft(
            cur["draft_id"],
            AutomationRevisionRequest(
                app_id=scope["app_id"],
                agent_id=scope["agent_id"],
                mode=scope["mode"],
                expected_edit_version=cur["edit_version"],
                action="update_target",
                payload={
                    "target_id": target_id,
                    "strategies": [{"by": "test_id", "value": f"btn-ok-v{rev_idx}"}],
                },
            ),
        )
        revs.append(cur)
    return revs


async def test_3d_full_ledger_101_rows_folding_cursors_busy_and_unverified_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    """G2-22, G2-23, G2-25, G2-29: Row #1 failed out of 101 never hidden by last-100 preview; folding & cursors."""
    owner_state = {"owner": "op-3d"}
    run_store = RunStateStore(tmp_path / "runs_3d")
    app = _make_app(tmp_path, monkeypatch, run_store, owner_state=owner_state)
    ctx = {"app_id": "app_erp", "agent_id": "agent_1", "mode": "guided_auto"}
    scope = {**ctx, "owner": "op-3d", "policy_digest": "e" * 64}
    ns = DraftStore(tmp_path, scope).namespace

    # Seed 101 terminal rows: row #1 failed, rows #2..#101 succeeded
    run_id = "run_101_rows"
    run_dir = run_store._resolve_run_dir(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    ledger = RowLedger(run_dir / "ledger.jsonl")
    approved_keys: list[str] = []
    for i in range(1, 102):
        rk = f"hmac:{i:032x}"
        approved_keys.append(rk)
        if i == 1:
            ledger.append({
                "step_id": "loop_1",
                "failed_step_id": "step_fill_amount",
                "step_path": ["loop_1", "if_cond", "step_fill_amount"],
                "stage": "field_readback",
                "error_category": "locator_or_field",
                "dispatch": "dispatched",
                "recovery": "verify_first",
                "page_index": 1,
                "row_key_hash": rk,
                "display_label": "订单 #001",
                "phase": "final",
                "filter_result": "true",
                "outcome": "failed",
                "mutated": False,
                "error_code": "FIELD_UNVERIFIED",
                "source_row_number": 2,
            })
        else:
            ledger.append({
                "step_id": "loop_1",
                "page_index": (i - 1) // 20 + 1,
                "row_key_hash": rk,
                "display_label": f"订单 #{i:03d}",
                "phase": "final",
                "filter_result": "true",
                "outcome": "succeeded",
                "mutated": True,
                "proof": f"proof_{i}",
            })
    run_store.save_state(run_id, {
        "run_id": run_id,
        "run_kind": "workbench_automation",
        "namespace": ns,
        "status": "failed",
        "execution_mode": "execute",
        "revision": 6,
        "draft_id": "wbd_" + "6" * 64,
        "definition_digest": "d" * 64,
        "ledger_seq": ledger.seq,
        "write_manifest": {
            "step_id": "loop_1",
            "approved": approved_keys,
            "prior": [],
            "keys": {k: {"object": k, "value": "v"} for k in approved_keys},
            "action": "approve",
            "identity": digest(["op-3d", "app_erp"]),
            "origin": "https://erp.local",
            "app_id": "app_erp",
            "definition": "d" * 64,
        },
    })

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173") as client:
        # 1. Detail preview only holds last 100 (so row #1 is NOT in ledger_preview), but /ledger?view=issues finds it!
        detail = (await client.get(f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}", params=ctx)).json()
        assert len(detail["ledger_preview"]) == 100
        assert all(r["row_key_hash"] != approved_keys[0] for r in detail["ledger_preview"])

        issues_resp = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/ledger",
            params={**ctx, "view": "issues"},
        )
        assert issues_resp.status_code == 200, issues_resp.text
        assert issues_resp.headers.get("cache-control") == "no-store"
        ij = issues_resp.json()
        assert ij["counting_unit"] == "row"
        assert ij["total"] == 1
        assert ij["counts"]["issues"] == 1
        assert ij["counts"]["all"] == 101
        assert ij["items"][0]["row_key_hash"] == approved_keys[0]
        assert ij["items"][0]["failed_step_id"] == "step_fill_amount"
        assert ij["items"][0]["step_path"] == ["loop_1", "if_cond", "step_fill_amount"]
        assert ij["items"][0]["source_row_number"] == 2
        assert ij["next_cursor"] is None

        # 2. Full pagination across view=all retrieves all 101 rows cleanly
        all_items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            p = {**ctx, "view": "all", "limit": 40, **({"cursor": cursor} if cursor else {})}
            resp = await client.get(f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/ledger", params=p)
            assert resp.status_code == 200
            body = resp.json()
            all_items.extend(body["items"])
            cursor = body["next_cursor"]
            if cursor is None:
                break
        assert len(all_items) == 101
        assert all_items[0]["row_key_hash"] == approved_keys[0]

        # 3. G2-29: Switching view with cursor from another view is rejected (409)
        p1 = (await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/ledger",
            params={**ctx, "view": "all", "limit": 10},
        )).json()
        assert p1["next_cursor"] is not None
        stale_view = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/ledger",
            params={**ctx, "view": "issues", "cursor": p1["next_cursor"]},
        )
        assert stale_view.status_code == 409

        # 4. G2-23 / G2-29: Appending a new event invalidates old cursor; folding resolves row #1 out of issues
        ledger.append({
            "step_id": "loop_1",
            "page_index": 1,
            "row_key_hash": approved_keys[0],
            "display_label": "订单 #001",
            "phase": "final",
            "filter_result": "true",
            "outcome": "succeeded",
            "mutated": True,
            "proof": "proof_retry_ok",
        })
        st = run_store.get_state(run_id)
        st["ledger_seq"] = ledger.seq
        run_store.save_state(run_id, st)

        stale_snap = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/ledger",
            params={**ctx, "view": "all", "cursor": p1["next_cursor"]},
        )
        assert stale_snap.status_code == 409

        after_fold = (await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/ledger",
            params={**ctx, "view": "issues"},
        )).json()
        assert after_fold["total"] == 0
        assert after_fold["counts"]["all"] == 102  # full history kept!

        # 5. G2-25: Cross-tenant rejected 403; state leading ledger rejected 409 (never reports 0 issues!)
        owner_state["owner"] = "intruder"
        cross_resp = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/ledger",
            params={**ctx, "view": "issues"},
        )
        assert cross_resp.status_code == 403
        owner_state["owner"] = "op-3d"

        st_lead = run_store.get_state(run_id)
        st_lead["ledger_seq"] = ledger.seq + 5
        run_store.save_state(run_id, st_lead)
        lead_resp = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/ledger",
            params={**ctx, "view": "issues"},
        )
        assert lead_resp.status_code == 409
        assert lead_resp.json()["error"]["code"] == "WORKBENCH_LEDGER_INCOMPLETE"

        # 6. G2-29: Run without write_manifest does NOT fold rows and sets can_resolve=False
        run_nom = "run_no_manifest"
        nom_dir = run_store._resolve_run_dir(run_nom)
        nom_dir.mkdir(parents=True, exist_ok=True)
        nom_ledger = RowLedger(nom_dir / "ledger.jsonl")
        nom_ledger.append({"step_id": "s1", "row_key_hash": approved_keys[0], "display_label": "A", "phase": "final", "outcome": "unknown_outcome"})
        nom_ledger.append({"step_id": "s1", "row_key_hash": approved_keys[0], "display_label": "A", "phase": "final", "outcome": "succeeded"})
        run_store.save_state(run_nom, {
            "run_id": run_nom,
            "run_kind": "workbench_automation",
            "namespace": ns,
            "status": "paused",
            "ledger_seq": nom_ledger.seq,
        })
        nom_q = (await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_nom}/ledger",
            params={**ctx, "view": "issues"},
        )).json()
        assert nom_q["counting_unit"] == "event"
        assert nom_q["total"] == 1
        assert nom_q["items"][0]["can_resolve"] is False
        assert nom_q["items"][0].get("failed_step_id") is None
        assert "source_row_number" not in nom_q["items"][0]

        # 7. G2-29: Busy lock returns 409 WORKBENCH_RUN_BUSY
        st_busy = run_store.get_state(run_nom)
        st_busy["status"] = "running"
        run_store.save_state(run_nom, st_busy)
        busy_resp = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_nom}/ledger",
            params={**ctx, "view": "issues"},
        )
        assert busy_resp.status_code == 409
        assert busy_resp.json()["error"]["code"] == "WORKBENCH_RUN_BUSY"


async def test_3d_expected_seq_blocks_stale_card_a_from_resolving_unknown_b(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    """G2-28 & G2-23: Row unknown A (seq=1) -> retry_once -> unknown B (seq=3). Old card A or missing seq rejected!"""
    owner_state = {"owner": "op-seq"}
    run_store = RunStateStore(tmp_path / "runs_seq")
    ctx = {"app_id": "app_erp", "agent_id": "agent_1", "mode": "guided_auto"}
    scope = {**ctx, "owner": "op-seq", "policy_digest": "e" * 64}
    ns = DraftStore(tmp_path, scope).namespace
    rk = "hmac:" + "a" * 32
    def_digest = "b" * 64

    contract = build_readonly_write_contract(
        action="submit_order",
        query_record=lambda req: {
            "business_id": "ORD-1",
            "org_id": "org-1",
            "state": "rejected",
            "version": "v2",
            "proof": "ev-b-confirmed",
            "evidence_ref": "ev-b-confirmed",
        },
        ready_states=frozenset({"draft"}),
        target_states=frozenset({"submitted"}),
        rejected_states=frozenset({"rejected"}),
    )
    app = _make_app(
        tmp_path,
        monkeypatch,
        run_store,
        owner_state=owner_state,
        write_contracts={("op-seq", "app_erp", "https://erp.local", def_digest): contract},
    )
    run_id = "run_seq_ab"
    run_dir = run_store._resolve_run_dir(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    ledger = RowLedger(run_dir / "ledger.jsonl")
    # Unknown A at seq=1, resolved retry_once at seq=2, new Unknown B at seq=3!
    e_a = ledger.append({
        "step_id": "loop_1", "page_index": 1, "row_key_hash": rk, "display_label": "ORD-1",
        "phase": "final", "outcome": "unknown_outcome", "operation_id": "op_a",
    })
    ledger.append({
        "step_id": "loop_1", "page_index": 1, "row_key_hash": rk, "display_label": "ORD-1",
        "phase": "final", "outcome": "failed", "error_code": "HUMAN_RETRY_APPROVED", "retry_grant_id": "grant_a",
    })
    e_b = ledger.append({
        "step_id": "loop_1", "page_index": 1, "row_key_hash": rk, "display_label": "ORD-1",
        "phase": "final", "outcome": "unknown_outcome", "operation_id": "op_b",
    })
    run_store.save_state(run_id, {
        "run_id": run_id,
        "run_kind": "workbench_automation",
        "namespace": ns,
        "status": "paused",
        "execution_mode": "execute",
        "ledger_seq": ledger.seq,
        "write_manifest": {
            "step_id": "loop_1",
            "approved": [rk],
            "prior": [],
            "keys": {rk: {"object": "ORD-1", "value": "100"}},
            "action": "submit_order",
            "identity": digest(["op-seq", "app_erp"]),
            "origin": "https://erp.local",
            "app_id": "app_erp",
            "definition": def_digest,
        },
    })
    headers = {"Origin": "http://127.0.0.1:5173", "Host": "127.0.0.1:5173"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173") as client:
        seq_before = ledger.seq
        # 1. Missing expected_seq -> rejected 409
        no_seq = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/resolve-row",
            headers=headers,
            json={**ctx, "row_key_hash": rk, "resolution": "retry_once", "evidence_ref": "ev-b-confirmed"},
        )
        assert no_seq.status_code == 409

        # 2. Boolean expected_seq -> rejected 409
        bool_seq = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/resolve-row",
            headers=headers,
            json={**ctx, "row_key_hash": rk, "expected_seq": True, "resolution": "retry_once", "evidence_ref": "ev-b-confirmed"},
        )
        assert bool_seq.status_code == 409

        # 3. Stale card A (expected_seq=1) MUST NOT settle B (seq=3), zero append!
        stale_a = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/resolve-row",
            headers=headers,
            json={**ctx, "row_key_hash": rk, "expected_seq": e_a["seq"], "resolution": "retry_once", "evidence_ref": "ev-b-confirmed"},
        )
        assert stale_a.status_code == 409
        assert stale_a.json()["error"]["code"] == "WORKBENCH_ROW_SEQ_CONFLICT"
        assert RowLedger(run_dir / "ledger.jsonl", recover_dangling=False).seq == seq_before

        # 4. Exact expected_seq=3 resolves B cleanly, and second submit fails 409 (no duplicate grant!)
        ok_b = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/resolve-row",
            headers=headers,
            json={**ctx, "row_key_hash": rk, "expected_seq": e_b["seq"], "resolution": "retry_once", "evidence_ref": "ev-b-confirmed"},
        )
        assert ok_b.status_code == 200, ok_b.text
        assert ok_b.json()["retry_grant_id"]
        dup_b = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/runs/{run_id}/resolve-row",
            headers=headers,
            json={**ctx, "row_key_hash": rk, "expected_seq": e_b["seq"], "resolution": "retry_once", "evidence_ref": "ev-b-confirmed"},
        )
        assert dup_b.status_code == 409
        full_lgr = RowLedger(run_dir / "ledger.jsonl", recover_dangling=False)
        assert len(full_lgr.entries) == 4  # All history events preserved!


async def test_3d_verified_history_restore_r6_to_r9_trial_isolation_and_orphan_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    """G5-12, G5-13, G5-16, G2-24: Verified parent chain, orphan rejection, r8->r6->r9 restore & trial isolation."""
    owner_state = {"owner": "op-hist"}
    run_store = RunStateStore(tmp_path / "runs_hist")
    app = _make_app(tmp_path, monkeypatch, run_store, owner_state=owner_state)
    ctx = {"app_id": "app_erp", "agent_id": "agent_1", "mode": "guided_auto"}
    scope = {**ctx, "owner": "op-hist", "policy_digest": "e" * 64}
    store = DraftStore(tmp_path, scope)
    revs = _seed_draft_chain_r1_to_r8(tmp_path, scope)
    r6 = revs[5]
    r8 = revs[7]
    assert r6["flow_ref"]["revision"] == 6
    assert r8["flow_ref"]["revision"] == 8

    # Record trial evidence strictly on r6 (simulating r6 was previously trialed)
    ev_store = TrialEvidenceStore(tmp_path, store.namespace)
    ev_store.record(
        definition_digest=r6["flow_ref"]["definition_digest"],
        execution_mode="dry_run",
        run_id="run_r6_trial",
        counters={"matched": 1},
        draft_id=r6["draft_id"],
        revision=6,
    )

    # Drop an orphan draft file into storage (simulating crash after _store before commit_head!)
    orphan_doc = json.loads((store.root / (r6["draft_id"] + ".json")).read_text(encoding="utf-8"))
    orphan_doc["edit_meta"] = {"parent_draft_id": r8["draft_id"], "action": "crashed_orphan"}
    orphan_id = store._store(orphan_doc)
    assert orphan_id != r8["draft_id"]

    headers = {"Origin": "http://127.0.0.1:5173", "Host": "127.0.0.1:5173"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173") as client:
        # 1. History paginates strictly along verified parent chain (r8..r1 = 8 items), orphan NEVER visible!
        h1 = (await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/{r8['draft_id']}/history",
            params={**ctx, "limit": 5},
        )).json()
        assert h1["total_verified"] == 8
        assert h1["chain_complete"] is True
        assert [i["revision"] for i in h1["items"]] == [8, 7, 6, 5, 4]
        assert h1["next_cursor"] is not None
        h2 = (await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/{r8['draft_id']}/history",
            params={**ctx, "limit": 5, "cursor": h1["next_cursor"]},
        )).json()
        assert [i["revision"] for i in h2["items"]] == [3, 2, 1]
        assert h2["next_cursor"] is None
        all_ids = [i["draft_id"] for i in [*h1["items"], *h2["items"]]]
        assert orphan_id not in all_ids

        # 2. Read-only revision viewer opens r6 cleanly, rejects orphan with 404, and r6 cannot execute directly!
        view_r6 = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/{r8['draft_id']}/revisions/{r6['draft_id']}",
            params=ctx,
        )
        assert view_r6.status_code == 200
        assert view_r6.json()["read_only"] is True
        assert view_r6.json()["runnable"] is False
        assert view_r6.json()["revision"] == 6

        view_orphan = await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/{r8['draft_id']}/revisions/{orphan_id}",
            params=ctx,
        )
        assert view_orphan.status_code == 404

        # 3. Preview restore r6 from r8 (no mutation) -> commit restore -> generates r9!
        prev_r = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{r8['draft_id']}/revise",
            headers=headers,
            json={
                **ctx,
                "expected_edit_version": r8["edit_version"],
                "action": "restore_revision",
                "payload": {"source_draft_id": r6["draft_id"]},
                "preview_only": True,
            },
        )
        assert prev_r.status_code == 200 and prev_r.json()["target_revision"] == 9

        # Restore from unverified orphan rejected!
        bad_restore = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{r8['draft_id']}/revise",
            headers=headers,
            json={
                **ctx,
                "expected_edit_version": r8["edit_version"],
                "action": "restore_revision",
                "payload": {"source_draft_id": orphan_id},
            },
        )
        assert bad_restore.status_code == 404

        r9_resp = await client.post(
            f"/api/v1/genesis/workbench/task-drafts/automation/{r8['draft_id']}/revise",
            headers=headers,
            json={
                **ctx,
                "expected_edit_version": r8["edit_version"],
                "action": "restore_revision",
                "payload": {"source_draft_id": r6["draft_id"]},
            },
        )
        assert r9_resp.status_code == 200, r9_resp.text
        r9 = r9_resp.json()
        assert r9["flow_ref"]["revision"] == 9
        assert r9["draft_id"] != r6["draft_id"]
        assert r9["draft_id"] != r8["draft_id"]
        # Same definition_digest as r6, yet r9 is a brand-new revision!
        assert r9["flow_ref"]["definition_digest"] == r6["flow_ref"]["definition_digest"]

        # G5-13 / G5-16: r9 MUST NOT inherit r6's trial evidence!
        assert ev_store.get(
            r9["flow_ref"]["definition_digest"],
            draft_id=r9["draft_id"],
            revision=9,
        ) is None
        # Recording trial on r9 only satisfies r9
        ev_store.record(
            definition_digest=r9["flow_ref"]["definition_digest"],
            execution_mode="dry_run",
            run_id="run_r9_trial",
            counters={"matched": 1},
            draft_id=r9["draft_id"],
            revision=9,
        )
        assert ev_store.get(
            r9["flow_ref"]["definition_digest"],
            draft_id=r9["draft_id"],
            revision=9,
        ) is not None

        # r8 is still preserved and verifiable in r9's history chain!
        h_r9 = (await client.get(
            f"/api/v1/genesis/workbench/task-drafts/automation/{r9['draft_id']}/history",
            params={**ctx, "limit": 20},
        )).json()
        assert [i["revision"] for i in h_r9["items"]] == [9, 8, 7, 6, 5, 4, 3, 2, 1]
        assert h_r9["items"][0]["restored_from_draft_id"] == r6["draft_id"]

    # G5-12: Concurrent restore_revision / edit with same expected_edit_version -> at most 1 succeeds
    def race_rev(_idx: int) -> str:
        try:
            store.revise_automation_draft(
                r9["draft_id"],
                AutomationRevisionRequest(
                    **ctx,
                    expected_edit_version=r9["edit_version"],
                    action="restore_revision",
                    payload={"source_draft_id": r8["draft_id"]},
                ),
            )
            return "ok"
        except WorkbenchError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        race_results = list(pool.map(race_rev, [0, 1]))
    assert race_results.count("ok") == 1
    assert race_results.count("WORKBENCH_ACTIVATION_CHANGED") == 1

    # Scenario 14: dev_server GET allowlist permits ledger, history, and historical revision routes
    assert dev_server._RUNTIME_ROUTES["GET"].fullmatch("task-drafts/automation/runs/run_abc123/ledger")
    assert dev_server._RUNTIME_ROUTES["GET"].fullmatch(f"task-drafts/automation/{r9['draft_id']}/history")
    assert dev_server._RUNTIME_ROUTES["GET"].fullmatch(f"task-drafts/automation/{r9['draft_id']}/revisions/{r6['draft_id']}")
