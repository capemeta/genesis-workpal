"""Compile verified workbench read plans into inert, account-scoped task drafts."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
from typing import Iterator, Literal
from urllib.parse import urlsplit
from uuid import uuid4

import portalocker
from pydantic import Field, model_validator

from jiuwenswarm.genesis_automation.compiler import compile_read_checks
from .automation_flow import (
    AutomationRevisionRequest,
    apply_automation_revision,
    compile_teaching_note as _compile_teaching_automation,
    describe_automation_draft,
    preview_automation_revision,
    validate_automation_document,
)
from .batch_store import atomic
from .datasets import verified_scope_pairs
from .errors import WorkbenchError
from .history_store import claim_session_activity
from .read_sources import SnapshotAdapter
from .skills_recorder import SaveTeaching, Teaching
from .task_planning import McpRead, TaskIntent, digest
from .flow_contract import FlowError, fingerprint, parse_json
from .read_workflow import freeze, link
from .read_plan import Operation, Parameter, Reader, ReadPlan, _locate, _portable, _type
from .verification import Metric, StrictModel, TaskContract, TurnEvidence


class SaveDraft(StrictModel):
    wb_session_id: str
    session_instance_id: str
    context_tab_id: str
    agent_id: str
    app_id: str
    mode: str
    request_id: str
    run_id: str = Field(pattern=r"^run_req_[a-f0-9]{32}$")
    original: str = Field(max_length=16000)
    intent: dict
    contract: dict
    name: str = Field(max_length=60)
    fixed: list[str] = Field(max_length=80)
    relative_dates: dict[str, Literal["previous_month", "previous_day"]] = Field(default_factory=dict, max_length=16)
    time_zone: str | None = Field(default=None, min_length=1, max_length=128)


class TaskSettings(StrictModel):
    """A bounded edit command, never a second executable workflow format."""

    timeout_ms: int | None = Field(default=None, ge=1000, le=45000)
    groups: dict[str, str | None] = Field(default_factory=dict, max_length=16)
    append: Literal["count", "docx", "xlsx"] | None = None
    remove: str | None = Field(default=None, pattern=r"^g[1-9][0-9]?$")
    fixed: dict[str, str | bool | int | None] = Field(default_factory=dict, max_length=80)

    def apply(self, current: ReadPlan) -> ReadPlan:
        data = current.model_dump()
        if "timeout_ms" in self.model_fields_set:
            data["timeout_ms"] = self.timeout_ms
        slots = {p.target: p for p in current.parameters if not p.period and not p.choices}
        if self.fixed.keys() - slots.keys():
            _reject()
        for item in data["parameters"]:
            if item["target"] in self.fixed:
                value = self.fixed[item["target"]]
                item.update(mode="ask" if value is None else "fixed", value=value)
        metrics = {f"g{i}": g["metric"] for i, g in enumerate(data["goals"], 1) if g["metric"]}
        for key, group in self.groups.items():
            if (key not in metrics or metrics[key]["field_paths"] or group is not None and (
                    group.strip() != group or "." in group or not _portable(group) or len(group) > 80)):
                _reject()
            metrics[key]["group_column"] = group
        if self.remove:
            # Preserve every surviving step id. Consumers and date bindings must be removed first.
            last = current.goals[-1]
            if (self.append or self.remove != f"g{len(current.goals)}"
                    or last.kind not in {"metric", "docx", "xlsx"}
                    or last.metric and any(g.kind in {"chart", "docx", "xlsx"} for g in current.goals)
                    or any(p.target.startswith(self.remove + ".") for p in current.parameters)):
                _reject()
            data["goals"].pop()
        if self.append:
            extra = Operation(kind="metric", metric=Metric(metric="count")) if self.append == "count" else Operation(kind=self.append)
            if extra.model_dump() in data["goals"]:
                _reject()
            data["goals"].append(extra.model_dump())
        data["checks"] = compile_read_checks([g["kind"] for g in data["goals"]], len(current.sources))
        return ReadPlan.model_validate(data)


class RevisionRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    draft_id: str = Field(pattern=r"^wbd_[0-9a-f]{64}$")
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    action: Literal["edit", "freeze", "discard", "manual", "skill", "configure"]
    settings: TaskSettings | None = None
    definition: dict | None = None


class Trial(StrictModel):
    flow_ref: dict
    entry_key: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    entry_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,62}$")
    activation_id: str | None = Field(default=None, pattern=r'^[0-9a-f]{32}$')
    draft_id: str = Field(pattern=r"^wbd_[a-f0-9]{64}$")
    values: dict[str, str | int | bool] = Field(max_length=80)


class TeachingNote(StrictModel):
    version: Literal[3]
    name: str = Field(max_length=60)
    teaching: Teaching

    @model_validator(mode="after")
    def check_note(self) -> "TeachingNote":
        if not _portable(self.name) or self.name != self.name.strip() or any(s.target for s in self.teaching.steps):
            raise ValueError("Invalid teaching note")
        return self


MAX_READPLAN_DOC_BYTES = 65536
MAX_AUTOMATION_DOC_BYTES = 262144


def _reject() -> None:
    raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Draft requires review")


def _compile(
    request: SaveDraft, intent: TaskIntent, contract: TaskContract, readers: dict[tuple[str, str], SnapshotAdapter],
    datasets: dict[str, dict],
) -> ReadPlan:
    if (intent.route != "data" or not intent.full_scope or len(contract.sources) != len(intent.sources)
            or request.name.strip() != request.name or len(set(request.fixed)) != len(request.fixed)):
        _reject()
    sources = []
    parameters = []
    operations = []
    omitted = set()

    def bind(target: str, value: str | int | bool, kind: str) -> None:
        fixed = target in request.fixed
        period = request.relative_dates.get(target.partition(".")[0])
        if period:
            if fixed or kind != "date":
                _reject()
            parameters.append(Parameter(target=target, type=kind, mode="relative_date", period=period))
        else:
            parameters.append(Parameter(target=target, type=kind, mode="fixed" if fixed else "ask",
                                        value=value if fixed else None))
        if not fixed and isinstance(value, str) and value:
            omitted.add(value)

    for number, (source, proof) in enumerate(zip(intent.sources, contract.sources), 1):
        if isinstance(source, McpRead):
            adapter = readers.get((source.server, source.tool))
            if not adapter or adapter.contract(intent, request.context_tab_id) != contract:
                _reject()
            fields = source.arguments
            reader = Reader(kind="mcp", app_id=proof.app_id, key_path=proof.key_path, grain=proof.grain,
                            items_path="items", server=source.server, tool=source.tool, dependency=adapter.revision)
        else:
            candidates = [m for m in datasets.values() if m["source_kind"] == "api_capture"
                          and TurnEvidence._binding(m) == proof.model_dump()]
            if len(candidates) != 1:
                _reject()
            items_path = candidates[0]["collection"]["items_path"]
            if (source.kind != "api" or not source.all_pages or source.observed_page_ids or source.retry_dataset_id
                    or source.tab_id != proof.tab_id or not items_path or urlsplit(proof.url).query
                    or source.items_path and source.items_path != items_path
                    or source.scope_filters is not None and source.scope_filters != proof.scope_values):
                _reject()
            fields = proof.scope_values
            reader = Reader(kind="api", app_id=proof.app_id, key_path=proof.key_path, grain=proof.grain,
                            items_path=items_path, page_param=source.page_param, dependency=digest(proof.url))
        sources.append(reader)
        for key, value in sorted(fields.items()):
            bind(f"s{number}.{key}", value, _type(value))

    metrics = iter(contract.metrics)
    checks = compile_read_checks([g.kind for g in intent.goals], len(sources))
    for index, goal in enumerate(intent.goals, 1):
        metric = None
        if goal.metric:
            metric = next(metrics)
            if metric.model_dump(exclude_none=True, exclude={"input_unit", "measure_unit", "field_paths"}) != (
                goal.metric.model_dump(exclude_none=True)
            ):
                _reject()
            for field in ("from_date", "until_date"):
                value = getattr(metric, field)
                if value is not None:
                    bind(f"g{index}.{field}", value, "date")
            metric = metric.model_copy(update={"from_date": None, "until_date": None})
        operations.append(Operation(kind=goal.kind, metric=metric,
                                    comparisons=contract.comparisons if goal.kind == "compare" else []))
    if set(request.fixed) - {p.target for p in parameters} or next(metrics, None) is not None:
        _reject()
    for text in [request.name, *intent.context, *intent.exclusions]:
        if any(value in text for value in omitted):
            _reject()
    if (bool(request.relative_dates) != bool(request.time_zone)
            or set(request.relative_dates) != {p.target.partition(".")[0] for p in parameters if p.period}):
        _reject()
    definition = ReadPlan(name=request.name, time_zone=request.time_zone or "UTC",
                            sources=sources, parameters=parameters, goals=operations,
                            context=intent.context, exclusions=intent.exclusions, checks=checks,
                            detail_schema=contract.detail_schema)
    return definition


class DraftStore:
    """Immutable personal drafts. No approved state, script or runtime reference is loadable here."""

    def __init__(self, workspace: Path, binding: dict[str, str]):

        self.workspace = workspace
        self.owner = binding["owner"]
        self.namespace = digest([binding[k] for k in ("owner", "app_id", "agent_id", "mode", "policy_digest")])
        self.root = workspace.resolve() / "workbench_skills" / "task_drafts" / self.namespace[:32]
        if self.root.resolve() != self.root:
            _reject()

    @contextmanager
    def writing(self, task: str) -> Iterator[None]:
        if not re.fullmatch(r"task_[a-f0-9]{48}", task):
            _reject()
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / (task + ".lock")
            if path.resolve() != path:
                _reject()
            with portalocker.Lock(str(path), mode="a", timeout=2):
                yield
        except (portalocker.exceptions.LockException, OSError) as exc:
            raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Revision unavailable") from exc

    def _read_file(self, name: str, *, max_bytes: int = MAX_READPLAN_DOC_BYTES) -> dict:
        path = self.root / name
        if path.resolve() != path or path.stat().st_size > max_bytes:
            _reject()
        return parse_json(path.read_bytes())

    def _write_file(self, name: str, value: dict, *, max_bytes: int = MAX_READPLAN_DOC_BYTES) -> None:
        path = self.root / name
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        if len(raw) > max_bytes or path.resolve() != path or parse_json(raw) != value:
            _reject()
        atomic(path, raw)

    def head(self, task: str) -> dict:
        try:
            if not re.fullmatch(r"task_[a-f0-9]{48}", task):
                _reject()
            data = self._read_file(task + ".head")
            head = data["head"]
            if (set(head) != {"current", "active", "activation_id", "pending", "generation", "changes", "freeze_request"}
                    or head["freeze_request"] is not None and not re.fullmatch(r"[a-f0-9]{64}", head["freeze_request"])
                    or not re.fullmatch(r"wbd_[a-f0-9]{64}", head["current"])
                    or (head["active"] is None) != (head["activation_id"] is None)
                    or head["active"] is not None and not re.fullmatch(r"wbd_[a-f0-9]{64}", head["active"])
                    or head["activation_id"] is not None and not re.fullmatch(r"[0-9a-f]{32}", head["activation_id"])
                    or not isinstance(head["changes"], list) or len(head["changes"]) > 16
                    or data["version"] != digest([self.namespace, task, head])):
                _reject()
            return head
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Revision unavailable") from exc

    def commit_head(self, task: str, head: dict, *, freeze_request: str | None = None) -> None:
        head = {**head, "generation": uuid4().hex, "freeze_request": freeze_request}
        self._write_file(task + ".head", {"head": head, "version": digest([self.namespace, task, head])})

    def document(self, key: str, *, note: bool = False) -> dict:
        if not re.fullmatch(r"wbd_[a-f0-9]{64}", key):
            _reject()
        try:
            filename = key + (".note" if note else ".json")
            doc = self._read_file(filename, max_bytes=MAX_AUTOMATION_DOC_BYTES)
            is_automation = not note and (doc.get("revision") or {}).get("definition", {}).get("purpose") == "automation"
            if not note and not is_automation and (self.root / filename).stat().st_size > MAX_READPLAN_DOC_BYTES:
                _reject()
            if "wbd_" + digest([self.namespace, doc]) != key:
                _reject()
            return doc
        except (OSError, ValueError, TypeError) as exc:
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Draft unavailable") from exc

    def _resolve(self, key: str, doc: dict) -> tuple[ReadPlan, dict, dict]:
        try:
            ref = doc["revision"]["flow_ref"]
            head = self.head(ref["task_id"])
            if key not in (head["current"], head["active"]):
                _reject()
            return link(doc, self.namespace), ref, head
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Draft unavailable") from exc

    def resolve(self, key: str) -> tuple[ReadPlan, dict, dict]:
        return self._resolve(key, self.document(key))

    def load(self, key: str) -> ReadPlan:
        return self.resolve(key)[0]

    def _note(self, key: str) -> dict:
        doc = self.document(key, note=True)
        if set(doc) != {"note"}:
            _reject()
        note = TeachingNote.model_validate(doc["note"])
        return {"draft_id": key, "runnable": False, "status": "needs_review",
                "summary": note.model_dump(exclude_none=True)}

    def _describe(self, key: str) -> tuple[dict, ReadPlan | None, dict]:
        doc = self.document(key)
        if (doc.get("revision") or {}).get("definition", {}).get("purpose") == "automation":
            ref = doc["revision"]["flow_ref"]
            head = self.head(ref["task_id"])
            if key not in (head["current"], head["active"]):
                _reject()
            return describe_automation_draft(key, doc, head, self.namespace), None, head
        plan, ref, head = self._resolve(key, doc)
        pending = head["pending"] if key == head["current"] else None
        view = {"draft_id": key, "runnable": False, "status": "draft", "prompt": plan.prompt(), "flow_ref": ref,
                "definition": doc["revision"]["definition"], "summary": plan.model_dump(exclude_none=True),
                "edit_version": digest(head), "editable": key == head["current"],
                "pending": pending["revision"]["definition"] if pending else None,
                "pending_summary": link(pending, self.namespace).model_dump(exclude_none=True) if pending else None}
        return view, plan, head

    def catalog(self) -> Iterator[tuple[dict, ReadPlan | None, dict]]:
        """Visit only published pointers. Neither orphans nor revision history are discoverable."""
        for path in sorted(self.root.glob("task_*.head")):
            try:
                head = self.head(path.stem)
            except WorkbenchError:
                continue
            for key in dict.fromkeys([head["current"], head["active"]]):
                if not key:
                    continue
                try:
                    view, plan, current = self._describe(key)
                    if current == head and view["flow_ref"]["task_id"] == path.stem:
                        yield view, plan, current
                except (WorkbenchError, FlowError):
                    continue
        for path in sorted(self.root.glob("wbd_*.note")):
            try:
                yield self._note(path.stem), None, {}
            except (WorkbenchError, ValueError):
                continue

    def _store(self, doc: dict) -> str:
        key = "wbd_" + digest([self.namespace, doc])
        note = "note" in doc
        is_automation = not note and (doc.get("revision") or {}).get("definition", {}).get("purpose") == "automation"
        max_bytes = MAX_AUTOMATION_DOC_BYTES if (note or is_automation) else MAX_READPLAN_DOC_BYTES
        name = key + (".note" if note else ".json")
        if not (self.root / name).exists():
            self._write_file(name, doc, max_bytes=max_bytes)
        if self.document(key, note=note) != doc:
            _reject()
        return key

    def revise(self, request: RevisionRequest) -> dict:
        key = request.draft_id
        doc = self.document(key)
        try:
            task = doc["revision"]["flow_ref"]["task_id"]
            if not isinstance(task, str):
                _reject()
        except (KeyError, TypeError) as exc:
            raise WorkbenchError(409, "WORKBENCH_DRAFT_INVALID", "Invalid revision") from exc
        fingerprint = digest(request.model_dump()) if request.action == "freeze" else None
        with self.writing(task):
            # A lost freeze response can be retried only while this is still the exact committed head.
            if fingerprint:
                latest = self.head(task)
                if latest["freeze_request"] == fingerprint:
                    return self._describe(latest["current"])[0]
            _, ref, head = self._resolve(key, doc)
            if head["current"] != key or digest(head) != request.version:
                raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Reload before editing")
            if (request.settings is not None) != (request.action == "configure"):
                _reject()
            if request.action in {"manual", "skill"}:
                if not request.definition or head["pending"]:
                    _reject()
                candidate = self._candidate(doc, request.definition, derive=True)
                return self._persist(link(candidate, self.namespace), request.action + ":" + key)
            if request.action == "edit":
                if not request.definition:
                    _reject()
                candidate = self._candidate(head["pending"] or doc, request.definition)
                head["pending"] = freeze(link(candidate, self.namespace), self.namespace, task, ref["revision"] + 1)
            elif request.action == "configure":
                if request.definition is not None:
                    _reject()
                base = link(head["pending"] or doc, self.namespace)
                updated = request.settings.apply(base)
                pending = freeze(updated, self.namespace, task, ref["revision"] + 1)
                link(pending, self.namespace)
                if digest(updated.model_dump()) == digest(base.model_dump()):
                    raise FlowError("unchanged")
                head["pending"] = pending
            else:
                if request.definition is not None or not head["pending"]:
                    _reject()
                if request.action == "freeze":
                    pending = head["pending"]
                    plan = link(pending, self.namespace)
                    if (digest(pending) != digest(freeze(plan, self.namespace, task, ref["revision"] + 1))
                            or pending["revision"]["flow_ref"]["definition_digest"] == ref["definition_digest"]):
                        _reject()
                    head["current"] = self._store(pending)
                head["pending"] = None
            self.commit_head(task, head, freeze_request=fingerprint)
            return self._describe(head["current"])[0]

    def _candidate(self, doc: dict, body: dict, *, derive: bool = False) -> dict:
        revision = doc["revision"]
        ref = revision["flow_ref"]
        if not derive and digest(body) == digest(revision["definition"]):
            raise FlowError("unchanged")
        new_ref = {**ref, "revision": ref["revision"] + 1, "definition_digest": fingerprint(body, revision["lock"])}
        candidate = {**doc, "revision": {**revision, "definition": body, "flow_ref": new_ref}}
        # Only bodies which round-trip losslessly through the current resources can be frozen.
        link(candidate, self.namespace)
        return candidate

    def save(self, execution, session, request: SaveDraft) -> dict:
        if request.request_id != session.session_id:
            _reject()
        with claim_session_activity(session.session_id), session.store.claim_workbench_execution(request.run_id):
            state, datasets = execution.verified_input(session, request.run_id)
            manifest = state["requirements"]
            intent = TaskIntent.parse(request.original, request.intent)
            contract = TaskContract.parse(request.contract)
            if (not contract or digest([request.original, intent.model_dump(exclude_none=True)]) != manifest["intent_digest"]
                    or digest(contract.model_dump(exclude_none=True)) != manifest["contract_digest"]
                    or manifest["goals"] != [digest([i, g.model_dump(exclude_none=True)]) for i, g in enumerate(intent.goals)]):
                _reject()
            readers = execution.readers_for(request.app_id, execution.agent_for(request.agent_id))
            definition = _compile(request, intent, contract, readers, datasets)
            execution.match_context(request.model_dump())
            result = self._persist(definition, request.run_id)
            execution.match_context(request.model_dump())
            return result

    def _persist(self, definition: ReadPlan | TeachingNote, origin: str) -> dict:
        task = "task_" + digest([self.namespace, origin, definition.model_dump(exclude_none=True)])[:48]
        if isinstance(definition, TeachingNote):
            with self.writing(task):
                return self._note(self._store({"note": definition.model_dump(exclude_none=True)}))
        doc = freeze(definition, self.namespace, task, 1)
        if link(doc, self.namespace) != definition:
            _reject()
        with self.writing(task):
            key = self._store(doc)
            if not (self.root / (task + ".head")).exists():
                self.commit_head(task, {"current": key, "active": None, "activation_id": None, "pending": None, "changes": []})
            return self._describe(key)[0]

    def save_teaching(self, request: SaveTeaching) -> dict:
        if request.scope != self.namespace or request.read_only != bool(request.base_id):
            _reject()
        teaching = Teaching(
            version=request.version,
            steps=request.steps,
            gaps=request.gaps,
            page_path=request.page_path,
            controls=request.controls,
        )
        if not request.base_id:
            return self._persist(TeachingNote(version=request.version, name=request.name, teaching=teaching), "note")
        base = self.load(request.base_id)
        if (base.teaching or not _portable(request.name) or request.name != request.name.strip()
                or base.sources[0].app_id != request.app_id):
            _reject()
        # Keep the verified objective, exclusions, output and checks unchanged.
        definition = ReadPlan.model_validate({
            **base.model_dump(), "name": request.name, "teaching": teaching,
        })
        return self._persist(definition, request.base_id)

    def delete_teaching_note(self, draft_id: str) -> dict:
        if not re.fullmatch(r"wbd_[a-f0-9]{64}", draft_id):
            _reject()
        path = self.root / (draft_id + ".note")
        if path.resolve() != path:
            _reject()
        task_lock = "task_" + digest([self.namespace, "delete_note", draft_id])[:48]
        with self.writing(task_lock):
            if not path.is_file():
                raise WorkbenchError(404, "WORKBENCH_DRAFT_NOT_FOUND", "未找到对应的示教说明")
            # Validate ownership / integrity before deletion
            self.document(draft_id, note=True)
            path.unlink()
        return {"deleted": True, "draft_id": draft_id}

    def compile_teaching_note(
        self,
        draft_id: str,
        *,
        app_id: str,
        name: str | None = None,
        compile_mode: Literal["direct", "ai"] = "direct",
    ) -> dict:
        if not re.fullmatch(r"wbd_[a-f0-9]{64}", draft_id):
            _reject()
        doc = self.document(draft_id, note=True)
        if set(doc) != {"note"}:
            _reject()
        note = TeachingNote.model_validate(doc["note"])
        target_name = (name or note.name).strip()
        if not _portable(target_name):
            _reject()
        task_id, automation_doc = _compile_teaching_automation(
            name=target_name,
            teaching=note.teaching,
            source_draft_id=draft_id,
            namespace=self.namespace,
            app_id=app_id,
            compile_mode=compile_mode,
        )
        validate_automation_document(automation_doc, self.namespace)
        with self.writing(task_id):
            head_path = self.root / (task_id + ".head")
            if head_path.exists():
                head = self.head(task_id)
                current_id = head["current"]
                current_doc = self.document(current_id)
                current_ref = (current_doc.get("revision") or {}).get("flow_ref") or {}
                current_cat = current_doc.get("catalog") or {}
                new_ref = automation_doc["revision"]["flow_ref"]
                new_cat = automation_doc["catalog"]
                is_identical_initial = (
                    current_ref.get("revision") == 1
                    and current_ref.get("definition_digest") == new_ref.get("definition_digest")
                    and current_doc.get("name") == automation_doc.get("name")
                    and current_cat.get("source_teaching_id") == new_cat.get("source_teaching_id")
                    and current_cat.get("compile_mode") == new_cat.get("compile_mode")
                    and current_cat.get("targets") == new_cat.get("targets")
                    and current_cat.get("columns") == new_cat.get("columns")
                    and current_cat.get("step_labels") == new_cat.get("step_labels")
                    and current_cat.get("input_meta") == new_cat.get("input_meta")
                    and current_cat.get("entry_page") == new_cat.get("entry_page")
                )
                if is_identical_initial:
                    return self._describe(current_id)[0]
                raise WorkbenchError(
                    409,
                    "WORKBENCH_COMPILE_NAME_CONFLICT",
                    "当前已存在同名且已修改的流程草稿，请保留当前流程或使用新名称另建。",
                    {
                        "task_id": task_id,
                        "existing_draft_id": current_id,
                        "existing_revision": current_ref.get("revision"),
                        "name": target_name,
                    },
                )
            key = self._store(automation_doc)
            self.commit_head(task_id, {"current": key, "active": None, "activation_id": None, "pending": None, "changes": []})
            return self._describe(key)[0]

    def load_automation_document(self, draft_id: str) -> tuple[dict, dict, dict]:
        if not re.fullmatch(r"wbd_[a-f0-9]{64}", draft_id):
            _reject()
        doc = self.document(draft_id)
        if (doc.get("revision") or {}).get("definition", {}).get("purpose") != "automation":
            _reject()
        validate_automation_document(doc, self.namespace)
        ref = doc["revision"]["flow_ref"]
        head = self.head(ref["task_id"])
        if draft_id not in (head["current"], head["active"]):
            _reject()
        return doc, ref, head

    def list_automation_history(
        self,
        draft_id: str,
        *,
        cursor: str | None = None,
        limit: int = 20,
    ) -> dict:
        """Return paginated verified parent-chain history strictly read-only (§8.5)."""
        from .automation_history import paginate_history_chain, walk_verified_parent_chain

        chain, chain_complete = walk_verified_parent_chain(self, draft_id)
        return paginate_history_chain(
            chain,
            namespace=self.namespace,
            current_draft_id=draft_id,
            chain_complete=chain_complete,
            cursor=cursor,
            limit=limit,
        )

    def load_historical_automation_revision(self, current_draft_id: str, target_draft_id: str) -> dict:
        """Load a historical revision strictly read-only if on current_draft_id's verified parent chain (§8.5)."""
        from .automation_history import resolve_verified_historical_revision

        return resolve_verified_historical_revision(
            self,
            current_draft_id=current_draft_id,
            target_draft_id=target_draft_id,
        )

    def revise_automation_draft(self, draft_id: str, request: AutomationRevisionRequest) -> dict:
        if not re.fullmatch(r"wbd_[a-f0-9]{64}", draft_id):
            _reject()
        doc = self.document(draft_id)
        if (doc.get("revision") or {}).get("definition", {}).get("purpose") != "automation":
            _reject()
        task_id = doc["revision"]["flow_ref"]["task_id"]

        if request.action == "restore_revision":
            if doc["revision"]["definition"]["policy"].get("experience"):
                _reject()
            from .automation_dataset import AutomationDatasetStore
            from .automation_history import build_restore_revision_document, walk_verified_parent_chain

            source_draft_id = str((request.payload or {}).get("source_draft_id") or "").strip()
            if not re.fullmatch(r"wbd_[a-f0-9]{64}", source_draft_id):
                raise WorkbenchError(400, "WORKBENCH_DRAFT_INVALID", "恢复来源版本标识格式无效")
            ds_store = AutomationDatasetStore(self.workspace, self.namespace)

            def _build_restored(cur_doc: dict) -> dict:
                chain, _ = walk_verified_parent_chain(self, draft_id)
                match = next((e for e in chain if e["draft_id"] == source_draft_id), None)
                if match is None:
                    raise WorkbenchError(404, "WORKBENCH_REVISION_UNVERIFIED", "恢复来源版本不在当前流程的可验证历史链中")
                return build_restore_revision_document(
                    cur_doc,
                    match["doc"],
                    current_draft_id=draft_id,
                    source_draft_id=source_draft_id,
                    namespace=self.namespace,
                    dataset_store=ds_store,
                )

            if request.preview_only:
                head = self.head(task_id)
                if head["current"] != draft_id or digest(head) != request.expected_edit_version:
                    raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Reload before editing")
                restored = _build_restored(doc)
                cur_steps = doc["revision"]["definition"]["steps"]
                new_steps = restored["revision"]["definition"]["steps"]
                return {
                    "preview_only": True,
                    "draft_id": draft_id,
                    "source_draft_id": source_draft_id,
                    "expected_edit_version": request.expected_edit_version,
                    "action": "restore_revision",
                    "target_revision": restored["revision"]["flow_ref"]["revision"],
                    "current_step_ids": [str(s.get("id") or "") for s in cur_steps if isinstance(s, dict)],
                    "restored_step_ids": [str(s.get("id") or "") for s in new_steps if isinstance(s, dict)],
                    "step_labels": dict((restored.get("catalog") or {}).get("step_labels") or {}),
                    "formal_write_eligible": False,
                    "warnings": ["RESTORE_CREATES_NEW_REVISION_NO_EXTERNAL_UNDO"],
                }

            with self.writing(task_id):
                head = self.head(task_id)
                if head["current"] != draft_id or digest(head) != request.expected_edit_version:
                    raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Reload before editing")
                cur_doc = self.document(draft_id)
                restored = _build_restored(cur_doc)
                new_key = self._store(restored)
                head["current"] = new_key
                self.commit_head(task_id, head)
                return self._describe(new_key)[0]

        if request.preview_only:
            head = self.head(task_id)
            if head["current"] != draft_id or digest(head) != request.expected_edit_version:
                raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Reload before editing")
            revised, impact = preview_automation_revision(doc, request, self.namespace)
            rev_steps = revised["revision"]["definition"]["steps"]
            loop_step_ids: list[str] = []
            outside_step_ids: list[str] = []
            for step in rev_steps:
                if step.get("op") in {"table.for_each_row", "dataset.for_each"}:
                    loop_step_ids.extend(
                        str(child.get("id") or "")
                        for child in (step.get("body") or [])
                        if isinstance(child, dict) and child.get("id")
                    )
                else:
                    outside_step_ids.append(str(step.get("id") or ""))
            formal_write_eligible = (
                len(rev_steps) == 1
                and rev_steps[0].get("op") in {"table.for_each_row", "dataset.for_each"}
                and not impact["blocking_reasons"]
            )
            return {
                "preview_only": True,
                "draft_id": draft_id,
                "expected_edit_version": request.expected_edit_version,
                "action": request.action,
                "loop_step_ids": loop_step_ids,
                "outside_step_ids": outside_step_ids,
                "formal_write_eligible": formal_write_eligible,
                "still_required_inputs": impact["still_required_inputs"],
                "effective_inputs": impact["effective_inputs"],
                "moved_to_row_fields": impact["moved_to_row_fields"],
                "removed_inputs": impact["removed_inputs"],
                "preserved_unused_inputs": impact["preserved_unused_inputs"],
                "blocking_reasons": impact["blocking_reasons"],
                "warnings": impact["warnings"],
                "formal_write_reason": (
                    None
                    if formal_write_eligible
                    else "PARTIAL_LOOP_OUTSIDE_STEPS_NOT_ELIGIBLE_FOR_FORMAL_WRITE"
                ),
                "step_labels": dict((revised.get("catalog") or {}).get("step_labels") or {}),
            }
        with self.writing(task_id):
            head = self.head(task_id)
            if head["current"] != draft_id or digest(head) != request.expected_edit_version:
                raise WorkbenchError(409, "WORKBENCH_ACTIVATION_CHANGED", "Reload before editing")
            revised = apply_automation_revision(doc, request, self.namespace)
            revised["edit_meta"] = {
                "parent_draft_id": draft_id,
                "action": request.action,
            }
            new_key = self._store(revised)
            head["current"] = new_key
            if revised["revision"]["definition"]["policy"].get("experience"):
                head.update(active=None, activation_id=None)
            self.commit_head(task_id, head)
            return self._describe(new_key)[0]

    def delete_automation_draft(self, draft_id: str) -> dict:
        if not re.fullmatch(r"wbd_[a-f0-9]{64}", draft_id):
            _reject()
        doc_path = self.root / (draft_id + ".json")
        if doc_path.resolve() != doc_path:
            _reject()
        if not doc_path.is_file():
            raise WorkbenchError(404, "WORKBENCH_DRAFT_NOT_FOUND", "未找到对应的自动化流程草稿")
        doc = self.document(draft_id)
        if (doc.get("revision") or {}).get("definition", {}).get("purpose") != "automation":
            _reject()
        task_id = doc["revision"]["flow_ref"]["task_id"]
        with self.writing(task_id):
            if not doc_path.is_file():
                raise WorkbenchError(404, "WORKBENCH_DRAFT_NOT_FOUND", "未找到对应的自动化流程草稿")
            head_path = self.root / (task_id + ".head")
            if head_path.is_file():
                head = self.head(task_id)
                if head["current"] != draft_id and head["active"] != draft_id:
                    _reject()
                head_path.unlink()
            doc_path.unlink()
            state_path = self.root / (draft_id[4:] + ".state")
            if state_path.resolve() == state_path and state_path.is_file():
                state_path.unlink()
        return {"deleted": True, "draft_id": draft_id}


def prepare_trial(
    definition: ReadPlan, values: dict, targets: dict[str, str], origins: dict[str, list[str]],
    catalog: list[dict], readers: dict[tuple[str, str], SnapshotAdapter], tab_id: str,
    *, calendar: dict | None = None,
) -> tuple[TaskIntent, TaskContract]:
    """Resolve current capabilities and bind every parameter before issuing a new review."""
    current = definition.calendar()
    if calendar is not None and calendar != current:
        _reject()
    bound = definition.bind(values, current)

    def take(prefix: str) -> dict:
        return {k[len(prefix):]: bound.pop(k) for k in list(bound) if k.startswith(prefix)}

    sources, bindings, goals, metrics, comparisons = [], [], [], [], []
    adapter = None
    for index, reader in enumerate(definition.sources, 1):
        scope = take(f"s{index}.")
        if reader.kind == "mcp":
            adapter = readers.get((reader.server, reader.tool))
            if not adapter or adapter.revision != reader.dependency or len(definition.sources) != 1:
                _reject()
            sources.append({"kind": "mcp", "server": reader.server, "tool": reader.tool,
                            "arguments": scope, "path": ["items"]})
            continue
        pairs = verified_scope_pairs(scope)
        if pairs is None:
            _reject()
        item, origin, path = _locate(reader, scope, targets, origins, catalog)
        sources.append({"kind": "api", "tab_id": item["tab_id"], "req_id": item["reqId"], "all_pages": True,
                        "items_path": reader.items_path, "scope_filters": scope, "record_key": reader.key_path,
                        "page_param": reader.page_param})
        bindings.append({"app_id": reader.app_id, "tab_id": item["tab_id"], "url": origin + path,
                         "scope_values": scope, "scope_digest": digest([origin, path, reader.items_path, pairs]),
                         "key_path": reader.key_path, "grain": reader.grain})
    for index, op in enumerate(definition.goals, 1):
        item = {"kind": op.kind, "quote": definition.name}
        if op.metric:
            metric = {**op.metric.model_dump(exclude_none=True), **take(f"g{index}.")}
            metrics.append(metric)
            item["metric"] = {k: v for k, v in metric.items() if k not in {"input_unit", "measure_unit", "field_paths"}}
        if op.comparisons:
            comparisons = [field.model_dump(exclude_none=True) for field in op.comparisons]
            item["comparisons"] = [{k: v for k, v in field.items() if k != "field_paths"} for field in comparisons]
        goals.append(item)
    if bound:
        _reject()
    intent = TaskIntent.parse(definition.prompt(), {
        "route": "data", "full_scope": True, "sources": sources, "goals": goals,
        "context": definition.context, "exclusions": definition.exclusions,
    })
    if adapter:
        contract = adapter.contract(intent, tab_id)
        if [m.model_dump(exclude_none=True) for m in contract.metrics] != metrics:
            _reject()
    else:
        contract = TaskContract.parse({
            "version": 2, "sources": bindings, "metrics": metrics, "comparisons": comparisons,
            "formats": sorted(intent.kinds & {"docx", "xlsx", "pptx"}), "charts": "chart" in intent.kinds,
            "detail_schema": definition.detail_schema,
        })
    return intent, contract
