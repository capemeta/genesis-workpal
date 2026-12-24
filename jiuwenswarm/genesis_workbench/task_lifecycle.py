"""Revision-scoped read trials and activation. No task body or input values in the index."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from pydantic import Field

from .batch_store import atomic
from .errors import WorkbenchError
from .execution_contract import RunRequirements
from .runtime_execution import ExecutionSession, WorkbenchExecution
from .task_drafts import DraftStore, Trial
from .task_entries import Entry, entries, entry_key, favorites
from .read_plan import ReadPlan
from .read_workflow import VERIFIER, goal_coverage
from .task_planning import _unique, digest
from .verification import StrictModel


class ActivationRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    draft_id: str = Field(pattern=r"^wbd_[0-9a-f]{64}$")
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    enable: bool
    flow_ref: dict
    edit_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")


class Reference(StrictModel):
    session: str
    instance: str
    run: str = Field(pattern=r"^run_req_[0-9a-f]{32}$")
    sample: str = Field(pattern=r"^[0-9a-f]{64}$")
    provider: str = Field(pattern=r"^[0-9a-f]{64}$")
    ticket_digest: str
    admitted_at: str


class Record(StrictModel):
    draft_id: str
    verifier: str
    generation: str
    trials: list[Reference] = Field(default_factory=list, max_length=2)
    latest: Reference | None = None


def rejected() -> WorkbenchError:
    return WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Review the current task revision")


class Lifecycle:
    """Keep a bounded evidence index. Only the original guarded run can establish a pass."""

    def __init__(self, store: DraftStore, execution: WorkbenchExecution):
        self.store = store
        self.execution = execution

    def _path(self, key: str):
        return self.store.root / (key[4:] + ".state")

    def _read(self, key: str) -> Record:
        path = self._path(key)
        try:
            if path.resolve() != path:
                raise rejected()
            if not path.exists():
                return Record(draft_id=key, verifier=VERIFIER, generation="initial")
            if path.stat().st_size > 8192:
                raise rejected()
            raw = json.loads(path.read_bytes(), object_pairs_hook=_unique)
            record = Record.model_validate(raw["record"])
            if (record.draft_id != key or record.verifier != VERIFIER or
                    raw["digest"] != digest([self.store.namespace, record.model_dump()])):
                raise rejected()
            return record
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            raise rejected() from exc

    def _commit(self, record: Record) -> None:
        body = record.model_dump()
        atomic(self._path(record.draft_id), json.dumps({
            "record": body, "digest": digest([self.store.namespace, body]),
        }).encode())

    def _passed(self, key: str, ref: Reference) -> bool:
        try:
            session = self.execution.authorize(ref.session, ref.instance)
            if DraftStore(self.store.workspace, session.binding).namespace != self.store.namespace:
                return False
            state, _ = self.execution.verified_input(session, ref.run)
            ticket = state["requirements"].get("trial")
            return (isinstance(ticket, dict) and ticket.get("draft_id") == key and ticket.get("sample") == ref.sample
                    and ticket.get("provider") == ref.provider and ticket.get("verifier") == VERIFIER
                    and digest(ticket) == ref.ticket_digest)
        except (WorkbenchError, OSError, ValueError, KeyError, TypeError):
            return False

    def _status(self, definition: ReadPlan, record: Record, head: dict) -> dict:
        trials = record.trials
        checks = trials + ([record.latest] if record.latest else [])
        variable = any(p.mode != "fixed" for p in definition.parameters)
        valid = (len({r.provider for r in checks}) <= 1 and
                 len({r.run for r in trials}) == len(trials) and
                 (not variable or len({r.sample for r in trials}) == len(trials)) and
                 all(self._passed(record.draft_id, r) for r in checks))
        passed = len(trials) if valid else 0
        status = "testing" if valid else "invalid"
        token = head["activation_id"] if head["active"] == record.draft_id else None
        if passed == 2:
            status = "active" if token else "ready"
        if head["pending"] and not token:
            status = "unavailable"
        return {"status": status, "passed": passed, "variable": variable, "version": digest([head, record.model_dump()]),
                "activation_id": token, "verifier": VERIFIER, "edit_version": digest(head)}

    def access(self) -> dict[str, bool]:
        grants = self.execution.task_access(self.store.owner)
        if self.execution.owner() != self.store.owner:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Owner changed")
        return {key: grants.get(key) is True for key in ("design", "favorite")}

    def require(self, permission: str) -> None:
        if not self.access()[permission]:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "Task permission required")

    def directory(self) -> dict:
        drafts = self.catalog()
        selected = favorites(self)
        available = entries(self, drafts, selected)
        access = self.access()
        return {"access": access, "entries": available, "scope": self.store.namespace,
                "unavailable": sorted(selected - {item["key"] for item in available}),
                "drafts": drafts if access["design"] else [d for d in drafts if d["status"] == "needs_review"]}

    def catalog(self) -> list[dict]:
        items = []
        for item, plan, head in self.store.catalog():
            if plan:
                try:
                    item["activation"] = self._status(plan, self._read(item["draft_id"]), head)
                except WorkbenchError:
                    item["activation"] = {"status": "unavailable", "passed": 0}
            items.append(item)
        return items

    def switch(self, request: ActivationRequest) -> dict:
        key = request.draft_id
        _, ref, _ = self.store.resolve(key)
        with self.store.writing(ref["task_id"]):
            self.require("design")
            plan, _, head = self.store.resolve(key)
            current = self._status(plan, self._read(key), head)
            scope = self.execution.draft_binding(request.app_id, request.agent_id, request.mode)
            if DraftStore(self.store.workspace, scope).namespace != self.store.namespace:
                raise rejected()
            fingerprint = digest(request.model_dump())
            for previous in head["changes"]:
                if previous["id"] == request.request_id:
                    if previous["fingerprint"] != fingerprint:
                        raise rejected()
                    return {**current, "replayed": True, "applied": previous["enable"]}
            if (digest(request.flow_ref) != digest(ref) or current["edit_version"] != request.edit_version
                    or current["version"] != request.version):
                raise rejected()
            if request.enable:
                if current["status"] != "ready" or head["current"] != key or head["pending"]:
                    raise rejected()
            elif not current["activation_id"]:
                raise rejected()
            # A retry returns current authority, never a previously issued activation token.
            change = {"id": request.request_id, "fingerprint": fingerprint, "enable": request.enable}
            head["changes"] = [*head["changes"][-15:], change]
            head.update(active=key if request.enable else None, activation_id=uuid4().hex if request.enable else None)
            self.store.commit_head(ref["task_id"], head)
            status = self._status(plan, self._read(key), self.store.head(ref["task_id"]))
            return {**status, "replayed": False, "applied": request.enable}

    def _entry(self, entry_id: str | None, ref: dict, token: str | None, values: dict | None) -> str:
        if entry_id is None:
            self.require("design")
            return digest(["personal", ref, token])
        mapping = self.execution.flow_entries.get((self.store.namespace, entry_id))
        if not token or mapping is None:
            raise rejected()
        entry = Entry.model_validate(mapping)
        if digest(entry.flow_ref) != digest(ref):
            raise rejected()
        if values is not None:
            if any(k in values and digest(values[k]) != digest(v) for k, v in entry.required_values.items()):
                raise rejected()
            values.update(entry.required_values)
        return entry_key(entry_id, entry, token)

    def preflight(self, trial: Trial) -> tuple[ReadPlan, str, dict, dict]:
        plan, ref, head = self.store.resolve(trial.draft_id)
        status = self._status(plan, self._read(trial.draft_id), head)
        if (digest(trial.flow_ref) != digest(ref) or status["activation_id"] != trial.activation_id or status["status"] == "unavailable"
                or trial.activation_id and status["status"] != "active"):
            raise rejected()
        values = dict(trial.values)
        entry = self._entry(trial.entry_id, ref, trial.activation_id, values)
        if trial.entry_key != (entry if trial.entry_id else None):
            raise rejected()
        calendar = plan.calendar()
        return plan, status["version"], values, {
            **({"calendar": calendar} if calendar else {}),
            "flow_ref": ref, "entry_id": trial.entry_id, "entry_digest": entry,
            "activation_id": trial.activation_id, "coverage": goal_coverage(plan),
        }

    def reserve(
        self, session: ExecutionSession, request_id: str, turn_id: str, requirements: RunRequirements,
        version: str, request_path: Path, preview: str,
    ) -> dict:
        """Consume the preview under the session and task locks before acquiring the run lock."""
        ticket = requirements.trial
        key = ticket["draft_id"]
        _, ref, _ = self.store.resolve(key)
        with self.store.writing(ref["task_id"]):
            definition, ref, head = self.store.resolve(key)
            record = self._read(key)
            current = self._status(definition, record, head)
            token = current["activation_id"]
            pin = ticket["pin"]
            if (version != current["version"] or current["status"] == "unavailable"
                    or not requirements.contract_digest or ticket["verifier"] != VERIFIER
                    or pin["activation_id"] != token or pin["flow_ref"] != ref
                    or pin.get("calendar") != definition.calendar()
                    or pin["coverage"] != goal_coverage(definition)
                    or requirements.definition_digest != ref["definition_digest"]
                    or pin["entry_digest"] != self._entry(pin["entry_id"], ref, token, None)
                    or token and (current["status"] != "active" or record.trials[0].provider != ticket["provider"])):
                raise rejected()
            self.execution.authorize(session.session_id, session.instance_id)
            run_id = self.execution.data_run_id(session, request_id)
            journal = json.loads(request_path.read_bytes(), object_pairs_hook=_unique)
            if journal.get("turn_id") != turn_id or "run_id" in journal or "preview_digest" in journal:
                raise rejected()
            journal.update(run_id=run_id, preview_digest=digest(preview), plan_digest=requirements.plan_digest)
            atomic(request_path, json.dumps(journal).encode())
            ref = Reference(session=session.session_id, instance=session.instance_id, run=run_id,
                            sample=ticket["sample"], provider=ticket["provider"], ticket_digest=digest(ticket),
                            admitted_at=datetime.now(timezone.utc).isoformat())
            # Until this run commits its verified receipt the new reference cannot pass.
            if token:
                updated = record.model_copy(update={"latest": ref})
            else:
                previous = [r for r in record.trials if r.provider == ref.provider and
                            (not current["variable"] or r.sample != ref.sample)] if current["passed"] else []
                updated = record.model_copy(update={"trials": [*previous[-1:], ref], "latest": None})
            self._commit(updated)
        return self.execution.admit_data(session, request_id, turn_id, requirements)
