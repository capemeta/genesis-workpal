"""Executable conformance examples for the local WorkPal v2 authoring contract."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from jiuwenswarm.genesis_workbench import flow_contract as flow


ASSETS = Path(".agents/agent-docs/designs/active/D-20261220-0810-workbench-web-workflows/assets")
CASES = json.loads((ASSETS / "definition-v2.cases.json").read_text("utf-8"))
BODIES = CASES["definitions"]
FROZEN = deepcopy(CASES["frozen"])
FROZEN["definition"] = BODIES[FROZEN.pop("base")]


def compile_example(body):
    return flow.compile_body(
        body, ports={"proof_application_count_v1": ("by_issuer", "by_status")},
        templates={BODIES["report"]["steps"][-1]["template_ref"]:
                   {"departments": "by_issuer", "statuses": "by_status"}},
        targets={"products.keyword", "products.search", "catalog.pager"},
    )


def test_w14_contract_and_lock():
    assert flow.SCHEMA == json.loads((ASSETS / "definition-v2.schema.json").read_text("utf-8"))
    for body in BODIES.values():
        assert compile_example(body).checks.issuperset(body["require"]["checks"])
    flow.verify_revision(FROZEN, FROZEN["flow_ref"], FROZEN["lock"])
    for lock in ([], FROZEN["lock"][::-1], FROZEN["lock"] * 2, FROZEN["lock"][1:]):
        with pytest.raises(flow.FlowError):
            flow.verify_revision({**FROZEN, "lock": lock}, FROZEN["flow_ref"], FROZEN["lock"])


@pytest.mark.parametrize("case", CASES["mutations"], ids=lambda c: c["reason"])
def test_w14_mutation_rejected_at_correct_boundary(case):
    frozen = case["base"] == "frozen"
    value = deepcopy(FROZEN if frozen else BODIES[case["base"]])
    patch = case["patch"]
    parent = value
    for token in patch["path"].split("/")[1:-1]:
        parent = parent[int(token) if isinstance(parent, list) else token]
    key = patch["path"].split("/")[-1]
    if isinstance(parent, list):
        key = int(key)
    if patch["op"] == "remove":
        del parent[key]
    else:
        parent[key] = patch["value"]
    with pytest.raises(flow.FlowError) as caught:
        flow.validate(value, frozen=frozen)
        if frozen:
            flow.verify_revision(value, FROZEN["flow_ref"], FROZEN["lock"])
        else:
            compile_example(value)
    assert caught.value.stage == case["reject_at"]
    if case["schema"] == "accept":
        assert caught.value.reason == case["reason"]


@pytest.mark.parametrize("raw", [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":1.0}', b'{"a":9007199254740992}',
                                b'{"a":"\\ud800"}', b'{"a":Infinity}', b'\xff'])
def test_no_lossy_json(raw):
    with pytest.raises(ValueError):
        flow.parse_json(raw)


def test_no_weakened_checks_or_unreachable_actions():
    body = deepcopy(BODIES["report"])
    body["require"]["checks"] = ["keys"]
    assert {"coverage", "consistency", "artifact", "dictionary"} <= compile_example(body).checks
    body["steps"].append({**body["steps"][0], "id": "unrelated"})
    with pytest.raises(flow.FlowError):
        compile_example(body)
