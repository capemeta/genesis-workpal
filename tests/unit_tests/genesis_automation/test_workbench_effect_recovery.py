"""Side-effect recovery with a local business-system fixture."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
from threading import Event, Thread
from urllib.request import Request, urlopen

import pytest

from jiuwenswarm.genesis_automation.compiler import compile_automation_skill
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_automation.runner import AutomationSkillRunner
from jiuwenswarm.genesis_workbench.errors import WorkbenchError


def test_capture_without_records_cannot_complete_workbench_run(tmp_path):
    skills = tmp_path / "skills"
    bundle = compile_automation_skill({
        "name": "Inventory", "app_id": "inventory", "steps": [{"op": "capture_api", "url_pattern": "/items"}],
    }, skills_dir=skills)
    runner = AutomationSkillRunner(
        run_store=RunStateStore(base_dir=tmp_path / "runs"), skills_dir=skills,
        step_executor=lambda *_: {"ok": True}, protect_workbench_effects=True,
    )
    state = runner.run_skill(bundle["slug"])
    assert state["status"] == "failed"
    assert state["error"] == "CAPTURE_RECORDS_REQUIRED"
    assert runner.run_store.get_state(state["run_id"])["current_step_index"] == 0


def test_incomplete_recording_cannot_silently_drop_excess_steps(tmp_path):
    with pytest.raises(WorkbenchError) as error:
        compile_automation_skill({
            "name": "Inventory", "app_id": "inventory",
            "steps": [{"op": "wait_for", "ms": 300}] * 81,
        }, skills_dir=tmp_path / "skills")
    assert error.value.code == "SKILL_STEP_LIMIT"

def test_business_verification_after_a_lost_response_does_not_resubmit(tmp_path):
    submissions = []
    committed = {}

    class BusinessFixture(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            operation_id, row = request["operation_id"], request["row"]
            submissions.append(row["id"])
            committed.setdefault(operation_id, row)
            if len(submissions) == 1:
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            self.reply({"ok": True})

        def do_GET(self):
            operation_id = self.path.rsplit("/", 1)[-1]
            self.reply({"outcome": "applied" if operation_id in committed else "unknown"})

        def reply(self, data):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode("utf-8"))

        def log_message(self, *_args):
            pass

    skills = tmp_path / "skills"
    bundle = compile_automation_skill({
        "name": "本地报送测试",
        "app_id": "fixture",
        "steps": [{"step_id": "send", "op": "foreach_row", "label": "写入测试记录", "high_risk": True}],
    }, skills_dir=skills)
    slug = bundle["slug"]
    runs = tmp_path / "runs"
    with ThreadingHTTPServer(("127.0.0.1", 0), BusinessFixture) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        endpoint = f"http://127.0.0.1:{server.server_port}"

        def execute(step, _locator, _manifest):
            data = json.dumps({"operation_id": step["operation_id"], "row": step["row"]}).encode("utf-8")
            with urlopen(Request(endpoint + "/submit", data=data), timeout=2) as response:
                return json.load(response)

        def verify(effect):
            assert effect["target_app_id"] == "fixture"
            with urlopen(endpoint + "/operations/" + effect["operation_id"], timeout=2) as response:
                return json.load(response)["outcome"]

        try:
            runner = AutomationSkillRunner(
                run_store=RunStateStore(runs), skills_dir=skills, step_executor=execute, protect_workbench_effects=True,
            )
            params = {"rows": [{"id": "A", "value": 1}, {"id": "B", "value": 2}]}
            approved = runner.run_skill(slug, params=params, request_id="fixture-request-001")
            run_id = approved["run_id"]
            assert approved["pending_checkpoint"]["kind"] == "high_risk_confirm" and not submissions
            checkpoint_id = approved["pending_checkpoint"]["checkpoint_id"]
            unknown = runner.run_skill(slug, run_id=run_id, approved_checkpoint=True, checkpoint_id=checkpoint_id)
            assert unknown["pending_checkpoint"]["kind"] == "unknown_outcome"
            operation_id = unknown["pending_checkpoint"]["operation_id"]
            assert committed[operation_id] == {"id": "A", "value": 1} and submissions == ["A"]
            assert runner.run_skill(slug, params=params, request_id="fixture-request-001") == unknown
            with pytest.raises(WorkbenchError) as mismatch:
                runner.run_skill(slug, params={"rows": [{"id": "A", "value": 3}]}, request_id="fixture-request-001")
            assert mismatch.value.code == "WORKBENCH_REQUEST_CONFLICT"

            restored = AutomationSkillRunner(
                run_store=RunStateStore(runs), skills_dir=skills, step_executor=execute, protect_workbench_effects=True,
            )
            assert restored.run_skill(slug, run_id=run_id, approved_checkpoint=True, checkpoint_id=checkpoint_id) == unknown
            assert submissions == ["A"]
            with pytest.raises(WorkbenchError) as stale:
                restored.verify_workbench_outcome(run_id, "other-operation", verify)
            assert stale.value.code == "WORKBENCH_OUTCOME_CHANGED"

            verified = restored.verify_workbench_outcome(run_id, operation_id, verify)
            assert verified["status"] == "paused" and submissions == ["A"]
            assert restored.verify_workbench_outcome(run_id, operation_id, verify) == verified
            pending = restored.run_skill(slug, run_id=run_id)
            next_checkpoint = pending["pending_checkpoint"]["checkpoint_id"]
            assert next_checkpoint != checkpoint_id
            with pytest.raises(WorkbenchError) as expired:
                restored.run_skill(slug, run_id=run_id, approved_checkpoint=True, checkpoint_id=checkpoint_id)
            assert expired.value.code == "WORKBENCH_APPROVAL_STALE"
            done = restored.run_skill(slug, run_id=run_id, approved_checkpoint=True, checkpoint_id=next_checkpoint)
            assert done["status"] == "completed" and submissions == ["A", "B"]
            assert restored.run_skill(slug, run_id=run_id, approved_checkpoint=True, checkpoint_id=next_checkpoint) == done
            assert submissions == ["A", "B"] and len(committed) == 2
        finally:
            server.shutdown()
            worker.join(timeout=2)


def test_workbench_dispatch_is_exclusive_and_a_stopped_worker_leaves_unknown_state(tmp_path):
    class WorkerStopped(BaseException):
        pass

    skills = tmp_path / "skills"
    bundle = compile_automation_skill({
        "name": "工作台写入检查",
        "steps": [{"step_id": "write", "op": "click", "label": "提交测试表单", "high_risk": True}],
    }, skills_dir=skills)
    slug = bundle["slug"]
    runs = tmp_path / "runs"
    calls = []
    entered = Event()
    release = Event()

    def execute(step, _locator, _manifest):
        calls.append(step["operation_id"])
        entered.set()
        assert release.wait(timeout=3)
        raise WorkerStopped()

    runner = AutomationSkillRunner(
        run_store=RunStateStore(runs), skills_dir=skills, step_executor=execute, protect_workbench_effects=True,
    )
    pending = runner.run_skill(slug)
    run_options = {
        "run_id": pending["run_id"], "approved_checkpoint": True,
        "checkpoint_id": pending["pending_checkpoint"]["checkpoint_id"],
    }
    with ThreadPoolExecutor(max_workers=1) as executor:
        active = executor.submit(runner.run_skill, slug, **run_options)
        try:
            assert entered.wait(timeout=2)
            with pytest.raises(WorkbenchError) as busy:
                runner.run_skill(slug, **run_options)
            assert busy.value.code == "WORKBENCH_RUN_BUSY" and len(calls) == 1
        finally:
            release.set()
        with pytest.raises(WorkerStopped):
            active.result(timeout=2)

    restored = AutomationSkillRunner(
        run_store=RunStateStore(runs), skills_dir=skills, step_executor=execute, protect_workbench_effects=True,
    )
    pending = restored.run_skill(slug, **run_options)
    assert pending["pending_checkpoint"]["operation_id"] == calls[0] and len(calls) == 1
    still_unknown = restored.verify_workbench_outcome(run_options["run_id"], calls[0], lambda _effect: "unknown")
    assert still_unknown["pending_checkpoint"]["kind"] == "unknown_outcome"
    cleared = restored.verify_workbench_outcome(run_options["run_id"], calls[0], lambda _effect: "not_applied")
    assert cleared["status"] == "paused" and len(calls) == 1
