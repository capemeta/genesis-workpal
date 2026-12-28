"""Interpreter-only fixtures. Admission and authorization are exercised via the public API in A-3."""

from uuid import uuid4


def run_interpreter(runner, **kwargs):
    run_id = kwargs.get("resume_run_id") or f"run_{uuid4().hex[:12]}"
    with runner._claim_target(kwargs["namespace"], run_id, kwargs["tab_id"], kwargs.get("expected_origin")):
        return runner._execute_locked(run_id=run_id, **kwargs)
