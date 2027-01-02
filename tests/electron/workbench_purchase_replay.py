"""Replay an isolated purchase batch through Workbench HTTP and the real Electron bridge."""

import asyncio
import base64
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.request import ProxyHandler, Request, build_opener

import httpx
from fastapi import FastAPI

from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench import runtime_bridge
from jiuwenswarm.genesis_workbench.automation_flow import _seal_automation_revision
from jiuwenswarm.genesis_workbench.automation_runner import ElectronAutomationBridgeClient, UnifiedAutomationRunner
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore
from jiuwenswarm.genesis_workbench.task_planning import digest

data = json.load(sys.stdin)
root = Path(data["root"])
origin = data["origin"]
ctx = dict(app_id="purchase", agent_id="default-general", mode="guided_auto")
access = {"design": True}
policy = {"origins": [origin]}
agent = SimpleNamespace(
    agent_id=ctx["agent_id"], enabled=True, bound_app_ids=["purchase"], kind="default",
    default_exec_mode="read_only", tool_allowlist=[], skills=[], knowledge_bases=[], mcps=[],
    system_prompt="", dynamic_app_skills=False,
)
runtime_bridge._active_owner_key = lambda: "test"
runtime_bridge.resolve_workbench_agent = lambda _: agent
runtime_bridge._resolve_read_targets = lambda app, *args, **kwargs: {app: policy["origins"]}
execution = runtime_bridge.get_workbench_runtime_bridge().execution
execution.task_access = lambda _: access
scope = execution.draft_binding(**ctx, strict_catalog=True)
store = DraftStore(root, scope)
task = "task_" + digest("purchase")[:48]
steps = [
    {"id": "step_" + ref, "op": "browser.fill", "target_ref": "t_" + ref,
     "value_binding": {"source": "row_field", "ref": ref}}
    for ref in ("number", "amount")
]
steps.append({"id": "submit", "op": "browser.click", "target_ref": "t_submit", "mutating": True})
body = {
    "schema_version": 2, "recording_contract": 2, "app_ref": "local_app", "purpose": "automation",
    "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"}, "inputs": {},
    "policy": {"enable_execution_mask": False},
    "steps": [{"id": "rows", "op": "dataset.for_each", "body": steps, "dataset_ref": "runtime_upload",
               "key_column_ref": "number", "max_rows": 100, "on_row_error": "abort"}],
}
catalog = {
    "app_id": "purchase", "entry_page": {"path_prefix": "/entry"},
    "targets": {
        "t_" + ref: {"label": ref, "cardinality": "one", "frame_chain": [],
                     "strategies": [{"by": "css_safe", "selector": "#" + name}]}
        for ref, name in zip(("number", "amount", "submit"), ("order", "amount", "submitOrder"))
    },
    "columns": {}, "dataset_columns": {"number": {"header": "order"}, "amount": {"header": "amount"}},
    "input_meta": {}, "step_labels": {}, "review_items": [],
}
doc = {"name": "Purchase", "revision": {"definition": body}, "catalog": catalog}
_seal_automation_revision(doc, namespace=store.namespace, task_id=task, next_revision=1)
restart = "--restart" in sys.argv
if restart:
    key = (root / "draft-id").read_text(encoding="utf-8")
else:
    with store.writing(task):
        key = store._store(doc)
        store.commit_head(task, {"current": key, "active": None, "activation_id": None, "changes": [], "pending": None})
    (root / "draft-id").write_text(key, encoding="utf-8")

opener = build_opener(ProxyHandler({}))


def fetch(path):
    request = Request(data["query"] + path, headers={"Authorization": data["secret"]})
    with opener.open(request, timeout=3) as response:
        return response.read()


binding_path = root / "purchase-binding.json"
token_path = root / "purchase-token"
os.environ["WORKPAL_PURCHASE_BINDING_FILE"] = str(binding_path)
os.environ["WORKPAL_PURCHASE_TOKEN_FILE"] = str(token_path)
token_path.write_text(data["secret"], encoding="utf-8")


def register(version="v1", **changes):
    binding = {
        "owner": scope["owner"], "app_id": ctx["app_id"], "agent_id": ctx["agent_id"],
        "draft_id": key, "origin": origin, "organization": "HQ", "rule_version": version, "path": "/entry",
        "endpoint": data["query"] + "/v1/purchase/verify", "principal": "buyer", "grant": "grant1",
        "order_prefix": "P", **changes,
    }
    binding_path.write_text(json.dumps(binding), encoding="utf-8")


register()
driver = ElectronAutomationBridgeClient(root / "endpoint.json")
runs = RunStateStore(root / "runs")
runtime_bridge.get_workspace_root_dir = lambda: root
runtime_bridge.UnifiedAutomationRunner = lambda: UnifiedAutomationRunner(driver=driver, run_store=runs)
app = FastAPI()
runtime_bridge.register_workbench_http_routes(app)
base = "/api/v1/genesis/workbench/task-drafts/automation/"

async def payload(client, rows):
    response = await client.post(base + "datasets/upload", json={
        **ctx, "filename": "po.csv", "content_base64": base64.b64encode(b"order,amount\n" + rows).decode("ascii"),
    })
    assert response.status_code == 200, response.text
    meta = response.json()
    return {
        **ctx, "tab_id": data["tabId"], "expected_origin": origin, "dataset_id": meta["dataset_id"],
        "dataset_binding": {"draft_id": key, "dataset_id": meta["dataset_id"],
                            "columns_digest": meta["columns_digest"],
                            "column_indices": {"number": 1, "amount": 2}, "key_column_index": 1},
        "sample_limit": 1, "execution_mode": "execute",
    }


async def main():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173",
        headers={"Origin": "http://127.0.0.1:5173"},
    ) as client:
        async def post(args, path="run", blocked=False):
            response = await client.post(base + (key + "/" if path in ("run", "preflight") else "") + path, json=args)
            assert (response.status_code in (400, 403, 409) if blocked else response.status_code == 200), (
                path, response.status_code, response.text[:420],
            )
            return response.json()

        async def confirm(args, name):
            plan = await post(args, "preflight")
            return {**args, "confirmation_token": plan["confirmation_token"],
                    "confirm_write_batch": True, "request_id": "req_pilot_" + name}

        async def ui(*, lose_receipt=False, **command):
            for _ in range(12):
                request = Request(data["query"] + "/ui", data=json.dumps(command).encode(),
                                  headers={"Authorization": data["secret"]})
                with opener.open(request, timeout=10) as response:
                    event = json.load(response)
                if "path" not in event:
                    return event
                path = event["path"]
                method = "POST" if event.get("body") else "GET"
                result = await client.request(method, "/api/v1/genesis/workbench/" + path, content=event.get("body"))
                if restart and result.status_code == 409 and (path.endswith("/preflight") or "/ledger?" in path):
                    assert result.json()["error"]["code"] in {"WORKBENCH_RUN_BUSY", "WORKBENCH_RESUME_MISMATCH"}
                    command = {"reply": result.json(), "status": 409}
                    continue
                assert result.status_code == 200, (path, result.status_code, result.text[:200])
                command = {"lost": True} if lose_receipt and path.endswith("/resolve-row") else {"reply": result.json()}
            raise AssertionError("Unexpected UI request loop")

        if os.environ.get("WP_PURCHASE_LOAD") == "1":
            rows = b"".join(f"P{i},1.00\n".encode() for i in range(100, 200))
            args = await payload(client, rows)
            await post(await payload(client, rows + b"P200,1.00\n"), "preflight", blocked=True)
            assert (await post({**args, "execution_mode": "dry_run"}))["status"] == "completed"
            start = time.monotonic()
            approved = await confirm(args, "capacity")
            checked = time.monotonic()
            result = await post(approved)
            assert result["status"] == "completed" and result["counters"]["succeeded"] == 100, result
            assert (await post(approved))["run_id"] == result["run_id"]
            audit = json.loads(fetch("/audit"))
            assert [r["id"] for r in audit] == [f"P{i}" for i in range(100, 200)]
            assert len({r["op"] for r in audit}) == 100
            print(f"Purchase verified: 100 rows, preflight {checked - start:.2f}s, "
                  f"execution and replay {time.monotonic() - checked:.2f}s", flush=True)
            return

        if restart:
            approved = json.loads((root / "crash-args").read_text(encoding="utf-8"))
            args = {k: v for k, v in approved.items()
                    if k not in ("request_id", "confirmation_token", "confirm_write_batch")}
            run = next(p.parent.name for p in runs.base_dir.glob("run_*/state.json")
                       if runs.get_state(p.parent.name)["status"] == "running")
            resume = {**args, "resume_run_id": run}
            await ui(init={"taskId": task, "key": key, "tabId": data["tabId"], "origin": origin})
            await ui(action="history")
            await ui(action="open", run=run)
            await ui(action="resume")
            state = runs.get_state(run)
            assert state["status"] == "paused"
            replay = await post(approved)
            assert replay["replayed"] and replay["run_id"] == run and replay["status"] == "paused"
            row = UnifiedAutomationRunner(run_store=runs, driver=driver).snapshot_result(
                run, store.namespace,
            )["ledger_preview"][-1]
            assert row["error_code"] == "CRASH_DURING_DISPATCH"
            ledger = await client.get(base + "runs/" + run + "/ledger", params=ctx)
            assert ledger.status_code == 200 and ledger.json()["items"][0]["can_resolve"], ledger.text
            audit = json.loads(fetch("/audit"))
            assert len(audit) == 4
            await ui(action="resolve", evidence="receipt-" + audit[-1]["op"], lose_receipt=True)
            assert runs.get_state(run)["counters"]["unknown_outcome"] == 0
            assert len(json.loads(fetch("/audit"))) == 4
            from jiuwenswarm.genesis_workbench.automation_dataset import AutomationDatasetStore
            upload = AutomationDatasetStore(root, store.namespace)._rows_path(args["dataset_id"])
            payload_bytes = upload.read_bytes()
            upload.unlink()
            missing = await client.post(base + key + "/preflight", json=resume)
            assert missing.status_code == 404 and missing.json()["error"]["code"] == "WORKBENCH_DATASET_NOT_FOUND"
            upload.write_bytes(payload_bytes)
            await post({**resume, "tab_id": "closed"}, "preflight", blocked=True)
            # The dead worker's host lease expires independently of the durable writer lock.
            async with asyncio.timeout(65):
                while True:
                    response = await client.post(base + key + "/preflight", json=resume)
                    if response.status_code == 200:
                        break
                    assert response.json()["error"]["code"] == "WORKBENCH_RUN_BUSY", response.text
                    await asyncio.sleep(1)
            await ui(action="resume")
            await ui(action="confirm")
            result = (await client.get(base + "runs/" + run, params=ctx)).json()
            assert result["status"] == "completed", str(result)[:650]
            assert [r["id"] for r in json.loads(fetch("/audit"))] == [f"P00{i}" for i in range(1, 6)]
            print("Purchase verified: process restart, dangling ledger, independent proof, remaining rows", flush=True)
            args = await payload(client, b"P006,1.00\nP007,2.00\n")
            assert (await post({**args, "execution_mode": "dry_run"}))["status"] == "completed"
            approved = await confirm(args, "revoke")
            fetch("/revoke")
            stopped = await post(approved)
            assert stopped["status"] == "paused" and stopped["counters"]["succeeded"] == 1, stopped
            assert stopped["counters"]["not_started"] == 1 and len(json.loads(fetch("/audit"))) == 6
            resume = {**args, "resume_run_id": stopped["run_id"]}
            await post(resume, "preflight", blocked=True)
            fetch("/allow")
            original = driver.exec_step

            def revoke_after_edit(tab, step):
                response = original(tab, step)
                if step.get("fieldId") == "step_amount" and not step.get("dryRun"):
                    fetch("/deny")
                return response

            driver.exec_step = revoke_after_edit
            stopped = await post(await confirm(resume, "before_click"))
            driver.exec_step = original
            assert stopped["status"] == "paused" and stopped["stop_reason"] == "WORKBENCH_PURCHASE_NOT_SUBMITTED", stopped
            assert stopped["counters"]["unknown_outcome"] == 0 and len(json.loads(fetch("/audit"))) == 6
            fetch("/allow")

            def remove_binding(tab, step):
                response = original(tab, step)
                if step.get("fieldId") == "step_amount" and not step.get("dryRun"):
                    binding_path.unlink()
                return response

            driver.exec_step = remove_binding
            removed = await confirm(resume, "remove_binding")
            await post(removed, blocked=True)
            driver.exec_step = original
            register()
            stopped = await post(removed)
            assert stopped["replayed"] and stopped["status"] == "paused", stopped
            assert stopped["stop_reason"] == "WORKBENCH_PURCHASE_NOT_SUBMITTED"
            assert stopped["counters"]["unknown_outcome"] == 0 and len(json.loads(fetch("/audit"))) == 6
            fetch("/reject")
            stopped = await post(await confirm(resume, "reject"))
            assert stopped["status"] == "paused" and stopped["counters"]["unknown_outcome"] == 1, stopped
            row = stopped["ledger_preview"][-1]
            fetch("/show")
            audit = json.loads(fetch("/audit"))
            assert len(audit) == 7
            decision = {**ctx, "row_key_hash": row["row_key_hash"], "expected_seq": row["seq"],
                        "resolution": "retry_once", "evidence_ref": "rejection-" + audit[-1]["op"]}
            path = "runs/" + stopped["run_id"] + "/resolve-row"
            await post({**decision, "resolution": "mark_succeeded"}, path, blocked=True)
            await post(decision, path)
            await post(decision, path, blocked=True)
            result = await post(await confirm(resume, "restored"))
            assert result["status"] == "completed" and len(json.loads(fetch("/audit"))) == 8, result
            assert sorted(r["id"] for r in json.loads(fetch("/orders")) if r["org"] == "HQ") == [
                f"P00{i}" for i in range(8)
            ]
            args = await payload(client, b"P008,1.00\nP009,2.00\n")
            assert (await post({**args, "execution_mode": "dry_run"}))["status"] == "completed"
            approved = await confirm(args, "competitor")
            fetch("/race")
            stopped = await post(approved)
            assert stopped["status"] == "paused" and stopped["counters"]["unknown_outcome"] == 1, stopped
            assert stopped["counters"]["not_started"] == 1 and len(json.loads(fetch("/audit"))) == 9
            await post({**args, "resume_run_id": stopped["run_id"]}, "preflight", blocked=True)
            orders = [r for r in json.loads(fetch("/orders")) if r["id"] in ("P008", "P009")]
            assert len(orders) == 1 and orders[0]["op"] == "external"
            assert len({r["op"] for r in json.loads(fetch("/audit"))}) == 9
            manual_key = (root / "manual-id").read_text(encoding="utf-8")
            manual_args = {**ctx, "tab_id": data["tabId"], "expected_origin": origin, "execution_mode": "execute"}
            manual_path = base + manual_key + "/run"
            paused = (await client.post(manual_path, json=manual_args)).json()
            assert paused["status"] == "waiting_human"
            assert (await ui(closeTab=True))["closed"]
            response = await client.post(manual_path, json={
                **manual_args, "resume_run_id": paused["run_id"], "checkpoint_id": paused["checkpoint_id"],
            })
            assert response.status_code == 409
            assert runs.get_state(paused["run_id"])["status"] == "waiting_human"
            print("Purchase verified: revocation, retry once, competitor and closed original tab", flush=True)
            return

        args = await payload(client, b"P001,10.05\nP002,20.00\nP003,30.00\n")
        dry = await post({**args, "execution_mode": "dry_run"})
        assert dry["status"] == "completed", str(dry)[:500]
        binding_path.unlink()
        await post(args, "preflight", blocked=True)
        for mismatch in ({"owner": "other"}, {"agent_id": "other"}, {"draft_id": "another"},
                         {"origin": "https://example.invalid"}, {"order_prefix": "X"}):
            register(**mismatch)
            await post(args, "preflight", blocked=True)
        register()
        token_path.write_text("wrong", encoding="utf-8")
        await post(args, "preflight", blocked=True)
        token_path.write_text(data["secret"], encoding="utf-8")
        for rows in (b"P001,1\nP001,2\n", b"P000,2.00\n", b"P005,0.001\n", b"X001,10.00\n"):
            await post(await payload(client, rows), "preflight", blocked=True)
        wrong = {**args["dataset_binding"], "column_indices": {"number": 1, "amount": 1}}
        await post({**args, "dataset_binding": wrong}, "preflight", blocked=True)
        original = driver.exec_step

        def drift(tab, step):
            if step.get("purchase"):
                step = {**step, "purchase": {**step["purchase"], "organization": "BR"}}
            return original(tab, step)

        driver.exec_step = drift
        await post(args, "preflight", blocked=True)
        driver.exec_step = original
        fetch("/slow")
        await post(args, "preflight", blocked=True)
        fetch("/fast")
        fetch("/autosave")
        await post(args, "preflight", blocked=True)
        fetch("/local")
        fetch("/deny")
        await post(args, "preflight", blocked=True)
        fetch("/allow")
        sample = await confirm({**args, "execution_mode": "sample_trial"}, "sample")
        await post({**sample, "request_id": "req_pilot_wrong", "sample_limit": 2}, blocked=True)
        assert not json.loads(fetch("/audit"))
        copies = await asyncio.gather(*(client.post(base + key + "/run", json=sample) for _ in range(2)))
        assert all(c.status_code in (200, 409) for c in copies)
        receipts = [c.json() for c in copies if c.status_code == 200]
        assert receipts and len({x["run_id"] for x in receipts}) == 1
        assert all(c.json()["error"]["code"] in ("WORKBENCH_DESKTOP_BUSY", "WORKBENCH_RUN_BUSY")
                   for c in copies if c.status_code == 409)
        result = receipts[0]
        assert result["status"] == "completed", str(result)[:650]
        binding_path.unlink()
        await post(sample, blocked=True)
        register()
        assert (await post(sample))["run_id"] == result["run_id"]
        assert len(json.loads(fetch("/audit"))) == 1
        full = await confirm(args, "full")
        register(order_prefix="P0")
        await post(full, blocked=True)
        register()
        await post({**sample, "request_id": "req_pilot_duplicate"}, blocked=True)

        def interrupt(tab, step):
            response = original(tab, step)
            if step.get("purchase", {}).get("operation"):
                fetch("/hide")
            return response

        driver.exec_step = interrupt
        result = await post(full)
        driver.exec_step = original
        assert result["status"] == "paused", str(result)[:650]
        row = result["ledger_preview"][-1]
        assert row["outcome"] == "unknown_outcome", row
        audit = json.loads(fetch("/audit"))
        assert len(audit) == 2, audit
        fetch("/show")
        run = result["run_id"]
        path = "runs/" + run + "/resolve-row"
        resolution = {**ctx, "row_key_hash": row["row_key_hash"], "expected_seq": row["seq"],
                      "resolution": "mark_succeeded", "evidence_ref": "receipt-" + audit[-1]["op"]}
        await post({**resolution, "expected_seq": row["seq"] + 1}, path, blocked=True)
        await post({**resolution, "evidence_ref": "fake"}, path, blocked=True)
        await post({**resolution, "resolution": "retry_once"}, path, blocked=True)
        history = (await client.get(base + key + "/history", params=ctx)).json()
        assert history["batch_runs"][0]["run_id"] == run
        assert all(set(item) == {"run_id", "execution_mode", "status", "updated_at"} for item in history["batch_runs"])
        resume = {**ctx, "resume_run_id": run, "tab_id": data["tabId"], "expected_origin": origin,
                  "execution_mode": "execute", "sample_limit": 1}
        await post(resume, "preflight", blocked=True)
        await ui(init={"taskId": task, "key": key, "tabId": data["tabId"], "origin": origin})
        await ui(action="history")
        await ui(action="open", run=run)
        await ui(action="resolve", evidence=resolution["evidence_ref"])
        await post(resolution, path, blocked=True)
        assert len(json.loads(fetch("/audit"))) == 2
        approved = await confirm(resume, "resume")
        access["design"] = False
        await post(approved, blocked=True)
        access["design"] = True
        policy["origins"] = []
        await post(approved, blocked=True)
        policy["origins"] = [origin]
        register("v2")
        await post(resume, "preflight", blocked=True)
        register()
        await ui(action="resume")
        assert len(json.loads(fetch("/audit"))) == 2
        await ui(action="confirm")
        result = (await client.get(base + "runs/" + run, params=ctx)).json()
        assert result["status"] == "completed", str(result)[:650]
        audit = json.loads(fetch("/audit"))
        assert [(r["id"], r["amount"]) for r in audit] == [
            ("P001", "10.05"), ("P002", "20.00"), ("P003", "30.00"),
        ], audit
        print("Purchase verified: history, unknown, resolution, permission, version, resume", flush=True)
        assert (await ui(action="choices"))["picks"] == [
            {"token": "nav", "option_id": "one"}, {"token": "tab", "option_id": "one"},
        ]
        bridge = runtime_bridge.get_workbench_runtime_bridge()
        bridge._sessions["s"] = SimpleNamespace(owner_key="test", exec_mode="guided_auto",
                                                active_turn_id="t", collector=None, active_cancel_event=None)
        events = []
        waiting = asyncio.create_task(bridge.wait_for_approval(
            wb_session_id="s", turn_id="t", action_type="open_external_tab", label="External", reason="Review",
            emit=lambda _, payload: events.append(payload), kind="external_open", timeout_s=10,
        ))
        await asyncio.sleep(0)
        await ui(action="approval", approval=events[0]["approval_id"])
        assert await waiting == "approve_once"
        del bridge._sessions["s"]
        print("Approval and choices verified", flush=True)
        args = await payload(client, b"P004,1.0\nP005,2.00\n")
        assert (await post({**args, "execution_mode": "dry_run"}))["status"] == "completed"
        approved = await confirm(args, "crash")
        manual_task = "task_" + digest("manual")[:48]
        manual = {
            "name": "Manual", "catalog": {**catalog, "targets": {}, "dataset_columns": {}},
            "revision": {"definition": {**body, "steps": [
                {"id": step, "op": "human.pause", "reason_code": "manual_verification", "instruction": step}
                for step in ("check_first", "check_next")
            ]}},
        }
        _seal_automation_revision(manual, namespace=store.namespace, task_id=manual_task, next_revision=1)
        with store.writing(manual_task):
            manual_key = store._store(manual)
            store.commit_head(manual_task, {"current": manual_key, "active": None, "activation_id": None,
                                           "changes": [], "pending": None})
        (root / "manual-id").write_text(manual_key, encoding="utf-8")
        manual_args = {**ctx, "tab_id": data["tabId"], "expected_origin": origin, "execution_mode": "execute"}
        manual_path = base + manual_key + "/run"
        first = (await client.post(manual_path, json=manual_args)).json()
        assert first["status"] == "waiting_human" and first["checkpoint_id"] == "check_first", first
        run_id = first["run_id"]
        await ui(init={"taskId": manual_task, "key": manual_key, "tabId": data["tabId"], "origin": origin})
        await ui(action="history")
        await ui(action="open", run=run_id)
        await ui(action="checkpoint")
        assert runs.get_state(run_id)["pending_pause_step_id"] == "check_next"
        stale = await client.post(manual_path, json={**manual_args, "resume_run_id": run_id,
                                                     "checkpoint_id": "check_first"})
        assert stale.status_code == 409
        current = {**manual_args, "resume_run_id": run_id, "checkpoint_id": "check_next"}
        assert (await client.post(manual_path, json={**current, "tab_id": "closed"})).status_code == 409
        await ui(organization="BR")
        assert (await client.post(manual_path, json=current)).status_code == 409
        assert runs.get_state(run_id)["pending_pause_step_id"] == "check_next"
        await ui(organization="HQ")
        # The old identity cannot become valid again after a switch.
        assert (await client.post(manual_path, json=current)).status_code == 409
        first = (await client.post(manual_path, json=manual_args)).json()
        run_id = first["run_id"]
        await ui(action="history")
        await ui(action="open", run=run_id)
        await ui(action="checkpoint")
        await ui(action="checkpoint")
        assert runs.get_state(run_id)["status"] == "completed"
        print("Manual checkpoints verified: history, stale decision, completion", flush=True)
        (root / "crash-args").write_text(json.dumps(approved), encoding="utf-8")

        def crash(tab, step):
            response = original(tab, step)
            if step.get("purchase", {}).get("operation"):
                assert response["ok"]
                os._exit(37)
            return response

        driver.exec_step = crash
        await post(approved)
        raise AssertionError("Expected isolated process exit")


asyncio.run(main())
