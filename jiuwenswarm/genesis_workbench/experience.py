"""Local, user-selected reuse of a verified text extraction."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import uuid4

from pydantic import Field

from .errors import WorkbenchError
from .task_planning import digest
from .verification import StrictModel

RUN = r"^run_[a-f0-9]{12}$"
PRIVATE = re.compile(r"pass|secret|auth|token|session|cookie|user|name|email|phone|address|account|credential|key", re.I)


class ExperienceRequest(StrictModel):
    app_id: str
    agent_id: str
    mode: str
    expected_edit_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    regression_run_id: str | None = Field(default=None, pattern=RUN)
    reviewed: bool = Field(default=False, strict=True)
    match_field: str | None = Field(default=None, pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,62}$")


def require(ok: Any) -> None:
    if not ok:
        raise WorkbenchError(409, "WORKBENCH_EXPERIENCE_CHANGED", "Review the current version and run a new check")


def safe_path(path: Any) -> bool:
    return isinstance(path, str) and len(path) <= 96 and not PRIVATE.search(path) and bool(
        re.fullmatch(r"/(?:[a-zA-Z_-]{1,24}/){0,3}[a-zA-Z_-]{0,24}", path)
    )


def selectors(document: dict) -> dict[str, str]:
    """Accept only a single atomic extraction with independent, mandatory text fields."""
    body = document["revision"]["definition"]
    steps = body["steps"]
    if len(steps) != 1 or steps[0]["op"] != "data.extract_fields":
        return {}
    step = steps[0]
    fields = step.get("fields") or []
    if not 1 <= len(fields) <= 8 or step.get("target_ref") or step.get("when") or (
        step.get("required_aliases") != [field["alias"] for field in fields]
    ):
        return {}
    if body.get("inputs") and not projection(document):
        return {}
    result = {}
    for field in fields:
        target = document["catalog"]["targets"][field["target_ref"]]
        strategies = target["strategies"]
        if (field.get("extract") != "text" or target.get("within_ref")
                or target.get("cardinality") != "one" or len(strategies) != 1):
            return {}
        strategy = strategies[0]
        value = strategy.get("selector")
        if (strategy.get("by") != "css_safe" or not isinstance(value, str)
                or not re.fullmatch(r"[.#][a-zA-Z][a-zA-Z_-]{1,31}", value)
                or PRIVATE.search(value) or value in result.values()):
            return {}
        result[field["alias"]] = value
    return result


def _valid_shape(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {"tag", "parent"} and (
        value["tag"] in ("SPAN", "OUTPUT", "P", "STRONG", "H1", "H2", "H3", "DIV")
        and value["parent"] in ("BODY", "DIV", "SECTION", "MAIN", "ARTICLE", "HEADER", "ASIDE", "FOOTER")
    )


def valid_observation(value: Any, aliases: set[str]) -> bool:
    if not isinstance(value, dict) or set(value) != {"path", "fields"} or not safe_path(value["path"]):
        return False
    fields = value["fields"]
    if not isinstance(fields, dict) or not aliases or set(fields) != aliases:
        return False
    nodes = set()
    for field in fields.values():
        if not isinstance(field, dict) or not _valid_shape({k: v for k, v in field.items() if k != "node"}):
            return False
        node = field.get("node")
        if not isinstance(node, str) or not re.fullmatch(r"[a-f0-9-]{36}", node) or node in nodes:
            return False
        nodes.add(node)
    return True


def matches(experience: dict, observation: dict) -> bool:
    return experience["path"] == observation["path"] and all(
        {k: item[k] for k in ("tag", "parent")} == experience["fields"][alias]
        for alias, item in observation["fields"].items()
    )


def validate_inputs(experience: dict, inputs: dict) -> None:
    if not experience["match_field"]:
        require(not inputs)
        return
    value = inputs.get("match_text")
    require(set(inputs) == {"match_text"} and isinstance(value, str) and 0 < len(value) <= 120
            and value == value.strip() and value.isprintable())


def user_inputs(experience: dict, raw: Any, prompt: str) -> dict:
    """Keep AI-provided match values anchored to the current user's explicit text."""
    require(raw is None or isinstance(raw, dict))
    inputs = raw or {}
    validate_inputs(experience, inputs)
    if experience["match_field"]:
        text = inputs["match_text"]
        quoted = re.findall(r'「([^「」]+)」|“([^“”]+)”|"([^"]+)"', prompt)
        require(prompt.strip() == text or (len(quoted) == 1 and text in quoted[0]))
    return inputs


def projection(document: dict) -> dict | None:
    return document["revision"]["definition"]["policy"].get("experience")


def validate_projection(document: dict) -> None:
    from .flow_contract import FlowError

    experience = projection(document)
    if experience is None:
        return
    body = document["revision"]["definition"]
    required = {"source", "origin", "path", "fields", "match_field", "source_draft", "source_version"}
    locators = selectors(document)
    aliases = ["text"] if len(locators) == 1 else [f"field_{i}" for i in range(1, len(locators) + 1)]
    multi = len(locators) > 1
    if (not isinstance(experience, dict) or set(experience) != required
            or not re.fullmatch(RUN, str(experience["source"])) or not safe_path(experience["path"])
            or not re.fullmatch(r"wbd_[a-f0-9]{64}", str(experience["source_draft"]))
            or not re.fullmatch(r"[a-f0-9]{64}", str(experience["source_version"]))
            or not locators or list(locators) != aliases
            or not isinstance(experience["fields"], dict) or set(experience["fields"]) != set(aliases)
            or not all(_valid_shape(field) for field in experience["fields"].values())
            or (experience["match_field"] not in aliases if multi else experience["match_field"] is not None)
            or body.get("inputs") != ({"match_text": {"type": "string"}} if multi else {})
            or body["policy"].get("ai_callable") is not False
            or document["catalog"].get("entry_page") != {"path_prefix": experience["path"]}):
        raise FlowError("invalid_experience", "policy.experience", "schema")


def verify_source(store, experience: dict) -> None:
    source, _, head = store.load_automation_document(experience["source_draft"])
    require(not projection(source) and head["current"] == experience["source_draft"]
            and digest(head) == experience["source_version"])


def checked(runs, store, run_id: str, draft_id: str, mode: str, scope: dict) -> dict:
    state = runs.get_state(run_id)
    doc, ref, head = store.load_automation_document(draft_id)
    require(state.get("run_kind") == "workbench_automation"
            and state.get("run_id") == run_id and state.get("namespace") == store.namespace
            and state.get("draft_id") == head["current"] == draft_id
            and state.get("definition_digest") == ref["definition_digest"] and state.get("revision") == ref["revision"]
            and state.get("status") == "completed" and state.get("execution_mode") == mode
            and state.get("admission_category") == "strict_readonly" and not state.get("params")
            and state.get("experience_binding") == digest(scope)
            and valid_observation(state.get("observation"), set(selectors(doc)))
            and not state.get("active_heal") and not state.get("stop_reason") and not state.get("llm_calls"))
    if not projection(doc):
        require(state.get("inputs_digest") == digest({}))
    age = datetime.now(timezone.utc) - datetime.fromisoformat(state["created_at"])
    lifetime = timedelta(hours=24) if mode == "execute" else timedelta(minutes=10)
    require(timedelta(0) <= age <= lifetime)
    return state


def create(
    store, runs, run_id: str, scope: dict, authorize: Callable[[str], None], version: str,
    match_field: str | None = None,
) -> dict:
    from .automation_flow import _seal_automation_revision
    from .jsonl_integrity import read_extracted_jsonl_strict

    source = runs.get_state(run_id)
    require(source.get("namespace") == store.namespace and source.get("draft_id"))
    doc, ref, _ = store.load_automation_document(source["draft_id"])
    task = "task_" + digest([store.namespace, "experience", run_id])[:48]
    with store.writing(ref["task_id"]), runs.claim_workbench_execution(run_id):
        state = checked(runs, store, run_id, source["draft_id"], "execute", scope)
        require(digest(store.head(ref["task_id"])) == version)
        authorize(state["expected_origin"])
        locators = selectors(doc)
        require(locators and not projection(doc) and state["counters"]["extracted"] == 1)
        require(match_field in locators if len(locators) > 1 else match_field is None)
        path = runs._resolve_run_dir(run_id) / "extracted.jsonl"
        require(path.is_file() and path.stat().st_size <= 1024 * 1024)
        result, _, rows = read_extracted_jsonl_strict(path, require_trailing_lf=True)
        require(result.physical_lines == len(rows) == 1 and digest(rows) == state.get("experience_output"))
        observation = state["observation"]
        aliases = {name: "text" if len(locators) == 1 else f"field_{i}" for i, name in enumerate(locators, 1)}
        experience = {
            "path": observation["path"],
            "fields": {aliases[name]: {k: item[k] for k in ("tag", "parent")}
                       for name, item in observation["fields"].items()},
            "match_field": aliases.get(match_field),
        }
        experience.update(source=run_id, origin=state["expected_origin"],
                          source_draft=source["draft_id"], source_version=version)
    with store.writing(task):
        authorize(experience["origin"])
        checked(runs, store, run_id, source["draft_id"], "execute", scope)
        require(digest(store.head(ref["task_id"])) == version)
        if (store.root / (task + ".head")).exists():
            existing = store._describe(store.head(task)["current"])[0]
            require(existing["catalog"]["experience"]["match_field"] == experience["match_field"])
            return existing
        fields = [{"alias": alias, "target_ref": "t_" + alias, "extract": "text"} for alias in aliases.values()]
        body = {
            "schema_version": 2, "recording_contract": 2, "purpose": "automation", "app_ref": "local_app",
            "scope": {"filters": "explicit_only", "time_zone": "Asia/Shanghai"},
            "inputs": {"match_text": {"type": "string"}} if match_field else {},
            "policy": {"ai_callable": False, "experience": experience, "require_dry_run_preview": True},
            "steps": [{"id": "read_text", "op": "data.extract_fields",
                       "required_aliases": list(aliases.values()), "fields": fields}],
        }
        catalog = {
            "app_id": scope["app_id"], "entry_page": {"path_prefix": experience["path"]},
            "targets": {
                "t_" + aliases[name]: {"label": aliases[name], "cardinality": "one", "frame_chain": [],
                                       "strategies": [{"by": "css_safe", "selector": locator}]}
                for name, locator in locators.items()
            },
            "columns": {}, "step_labels": {"read_text": "Read text"}, "review_items": [],
            "input_meta": {"match_text": {"label": "match_text", "required": True, "origin": "user_declared"}}
            if match_field else {},
        }
        candidate = {"revision": {"definition": body}, "catalog": catalog, "name": "Read " + next(iter(locators.values()))}
        _seal_automation_revision(candidate, namespace=store.namespace, task_id=task, next_revision=1)
        key = store._store(candidate)
        store.commit_head(task, {"current": key, "active": None, "activation_id": None, "pending": None, "changes": []})
        return store._describe(key)[0]


def begin(store, draft_id: str, run_id: str, version: str) -> None:
    """Invalidate prior evidence before the first host call, including on interruption."""
    _, ref, _ = store.load_automation_document(draft_id)
    task = ref["task_id"]
    with store.writing(task):
        head = store.head(task)
        require(head["current"] == draft_id and digest(head) == version and not head["active"])
        store._write_file(task + ".regression", {"version": version, "run_id": run_id})


def switch(store, runs, draft_id: str, spec: ExperienceRequest, scope: dict, authorize: Callable[[str], None]) -> dict:
    doc, ref, _ = store.load_automation_document(draft_id)
    task = ref["task_id"]
    experience = projection(doc)
    require(experience)
    with store.writing(task):
        head = store.head(task)
        require(head["current"] == draft_id and digest(head) == spec.expected_edit_version)
        if spec.regression_run_id:
            require(spec.reviewed and not head["active"])
            verify_source(store, experience)
            require((store.root / (task + ".regression")).is_file())
            require(store._read_file(task + ".regression") == {
                "version": digest(head), "run_id": spec.regression_run_id,
            })
            state = checked(runs, store, spec.regression_run_id, draft_id, "dry_run", scope)
            require(state["expected_origin"] == experience["origin"] and state.get("regression_version") == digest(head)
                    and matches(experience, state["observation"])
                    and state["counters"]["extracted"] == 0)
            authorize(experience["origin"])
            head.update(active=draft_id, activation_id=uuid4().hex)
        else:
            require(not spec.reviewed and head["active"] == draft_id)
            head.update(active=None, activation_id=None)
        store.commit_head(task, head)
        return store._describe(draft_id)[0]
