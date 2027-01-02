"""Adversarial orderings for host-owned collection positions and evidence."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from jiuwenswarm.genesis_workbench.collection_state import CollectionState, valid_inputs
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.verification import TurnEvidence
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector


def _meta(key, tab="B"):
    return {
        "dataset_id": key, "source_kind": "api_capture", "source_app_id": "orders", "source_tab_id": tab,
        "name": "orders", "total_records": 1, "records_sha256": "b" * 64,
        "coverage": {"channel": "api_capture", "status": "unknown", "reason": "FULL_SCOPE_UNVERIFIED",
                     "traversal": "exhausted", "captured_rows": 1},
    }


def test_reordered_or_extra_reads_cannot_fulfil_a_different_plan_position():
    state = CollectionState()
    plans = [SimpleNamespace(alias=name, tab_id=tab) for name, tab in [("first", "B"), ("second", "C")]]
    slots = [state.plan(p.tab_id, "orders", p.alias) for p in plans]
    a, b, c = _meta("a"), _meta("b"), _meta("c", "C")
    evidence = TurnEvidence(sources={"a": a, "b": b}, planned_inputs=slots)
    state.bind(slots[0], [a])
    assert state.blocked and not evidence.covers_tabs(plans)
    with pytest.raises(WorkbenchError):
        state.bind(slots[1], [b])
    state.bind(slots[1], [c])
    assert not evidence.covers_tabs(plans)
    evidence.sources["c"] = c
    assert evidence.covers_tabs(plans)
    assert not evidence.covers_tabs(plans[::-1])
    assert state.begin(slots[0]) is None


def test_same_tab_loop_requires_a_distinct_result_for_each_position():
    state = CollectionState()
    plans = [SimpleNamespace(alias=name, tab_id="B") for name in ("row_1", "row_2")]
    slots = [state.plan("B", "orders", plan.alias) for plan in plans]
    data = _meta("first")
    for slot in slots:
        state.bind(slot, [data])
    evidence = TurnEvidence(sources={"first": data, "unrelated": _meta("unrelated")}, planned_inputs=slots)
    assert not evidence.covers_tabs(plans)


def test_failed_projection_cannot_repeat_commit_and_conflicting_receipt_blocks_delivery(tmp_path):
    cards = []

    def emit(kind, payload):
        cards.append(kind)
        raise RuntimeError("closed")

    collector = WorkbenchTurnEventCollector(tmp_path, "orders", "Orders", "guided_auto", emit=emit)
    meta = _meta("first")
    attempt = collector.collections.begin()
    with pytest.raises(RuntimeError, match="closed"), attempt:
        collector.emit_collection(meta, required_full=True, attempt=attempt)
    collector.emit_collection(deepcopy(meta), required_full=True, attempt=attempt)
    assert cards == ["ui.collection"] and collector.can_deliver_observed_review
    collector.emit_collection({**meta, "records_sha256": "a" * 64}, required_full=True, attempt=attempt)
    assert cards == ["ui.collection"] and collector.inputs_blocked
    assert collector.evidence.sources["first"] == meta


def test_wrong_plan_source_fails_before_any_success_card(tmp_path):
    events = []
    collector = WorkbenchTurnEventCollector(
        tmp_path, "orders", "Orders", "guided_auto", emit=lambda name, data: events.append(name),
    )
    slot = collector.collections.plan("C", "orders")
    with pytest.raises(WorkbenchError) as failure, collector.collections.begin(slot) as attempt:
        collector.emit_collection(_meta("wrong"), attempt=attempt)
    assert failure.value.code == "PLAN_SOURCE_CHANGED"
    assert not events and not collector.evidence.sources and collector.inputs_blocked
    assert slot.settled and not slot.active


def test_history_graph_rejects_dangling_edges_cycles_and_replaced_inputs():
    def result(key, parents):
        return {"dataset_id": key, "source_kind": "sql_query", "input_dataset_ids": parents}

    sources = {"a": _meta("a")}
    graph = {
        "b": result("b", ["a"]), "c": result("c", ["a", "b"]), "d": result("d", ["c", "b"]),
    }
    assert valid_inputs(sources, graph, set(), {"d"})
    assert not valid_inputs(sources, graph, set(), {"absent"})
    assert not valid_inputs({}, graph, {"a"}, {"d"})
    for parents in ([], ["missing"], ["c"], ["d"], ["b"], [None]):
        assert not valid_inputs(sources, {**graph, "b": result("b", parents)}, set(), {"d"})
    assert not valid_inputs(sources, {**graph, "a": result("a", ["d"])}, set(), {"d"})


def test_retry_errors_are_neither_correlated_by_name_nor_by_payload():
    state = CollectionState()
    with state.begin(retry="previous") as attempt:
        attempt.fail("COLLECTION_TIMEOUT")
        raw = '{"ok":false,"code":"COLLECTION_TIMEOUT"}'
        state.remember_retry_error(attempt, raw)
    assert not state.owns_retry_error(raw.encode().decode())
    assert state.owns_retry_error(raw)
    assert not state.owns_retry_error(raw)
    assert state.blocked


@pytest.mark.parametrize("case", [
    "ordinary_batches", "wrong_origin", "wrong_app", "truncated", "empty", "missing_key", "scope_missing",
    "conflicting", "wrong_kind", "masked", "duplicate", "changed_bytes",
])
def test_recovery_checks_persisted_evidence_before_reading_the_site(tmp_path, case):
    from jiuwenswarm.genesis_workbench.datasets import load_recovery_input, save_dataset

    tab = "tab_" + "a" * 32
    rows = [{"id": 1}]
    if case == "ordinary_batches":
        rows = [{"id": i} for i in range(2001)]
    elif case == "empty":
        rows = []
    elif case == "missing_key":
        rows = [{"other": 1}]
    elif case == "duplicate":
        rows *= 2
    elif case == "masked":
        rows = [{"id": "[REDACTED]"}]
    coverage = {
        "status": "partial", "channel": "api_capture", "reason": "COLLECTION_INTERRUPTED",
        "scope_digest": "d" * 64, "issues": ["COLLECTION_INTERRUPTED"],
    }
    if case == "conflicting":
        coverage["issues"].append("COLLECTION_KEY_MISSING")
    if case == "scope_missing":
        coverage.pop("scope_digest")
    url = "https://orders.test/" + ("p" * 260 if case == "truncated" else "data")
    meta, path, _ = save_dataset(
        tmp_path, json.dumps(rows), name="orders", pages_fetched=1, source_url=url, source_tab_id=tab,
        source_app_id="orders", source_kind="visible_table" if case == "wrong_kind" else "api_capture",
        coverage=coverage,
    )
    if case == "changed_bytes":
        path.write_bytes(b'[{"id":2}]')
    args = (
        tmp_path, meta["dataset_id"], "billing" if case == "wrong_app" else "orders", tab,
        ["https://other.test" if case == "wrong_origin" else "https://orders.test"], "id",
    )
    if case == "ordinary_batches":
        assert meta["batches"]
        assert load_recovery_input(*args)[1] == rows
    else:
        with pytest.raises(WorkbenchError):
            load_recovery_input(*args)


@pytest.mark.parametrize("case", ["same_turn", "invalid_id", "history", "interrupted", "failed_event"])
def test_recovery_card_links_only_emitted_predecessor(tmp_path, case):
    frames = []

    def send(event, payload):
        assert event == "ui.collection"
        if case == "failed_event" and payload["dataset_id"] == p:
            raise RuntimeError("delivery interrupted")
        frames.append(deepcopy(payload))

    collector = WorkbenchTurnEventCollector(tmp_path, "orders", "Orders", "guided_auto", emit=send)
    p = "invalid" if case == "invalid_id" else "ds_" + "1" * 32
    q = "ds_" + "2" * 32
    original = _meta(p)
    original["coverage"].update(status="partial", traversal="interrupted", reason="COLLECTION_TIMEOUT")
    if case == "failed_event":
        with pytest.raises(RuntimeError, match="delivery interrupted"):
            collector.emit_collection(original, required_full=True)
    elif case != "history":
        collector.emit_collection(original, required_full=True)
    retry = collector.collections.begin(retry=p)
    fresh = _meta(q)
    if case == "interrupted":
        fresh["coverage"].update(original["coverage"])
    else:
        fresh["coverage"].update(consistency="matched", previous_rows="matched", passes=2,
                                 distinct_keys=1, duplicate_keys=0, missing_keys=0)
    collector.emit_collection(fresh, required_full=True, attempt=retry)
    collector.emit_collection_provenance(q, {"source_kind": "api"})
    assert [frame["dataset_id"] for frame in frames[-2:]] == [q, q]
    for frame in frames[-2:]:
        if case == "same_turn":
            assert frame["recovered_dataset_id"] == p
            assert frames[0]["coverage"]["status"] == "partial"
        else:
            assert "recovered_dataset_id" not in frame
    assert "recovered_dataset_id" not in json.dumps(collector.evidence.sources)


def _recovered_turn(tmp_path):
    async def authorized(*_):
        return None

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
        check_runtime_access=authorized, authorize_dataset_sources=authorized, turn_id="turn",
    )
    collector.evidence.turn_id = "turn"
    state = collector.collections
    task = state.plan("B", "orders", "orders")
    p, q = _meta("p"), _meta("q")
    p["coverage"].update(status="partial", traversal="interrupted", reason="COLLECTION_TIMEOUT")
    q["coverage"].update(consistency="matched", previous_rows="matched", passes=2,
                         distinct_keys=1, duplicate_keys=0, missing_keys=0)
    state.begin(task).publish(p, True)
    state.begin(task, "p").publish(q, True)
    collector.evidence.sources.update(p=p, q=q)
    return collector


def _query(key, *parents, sql="SELECT * FROM orders"):
    return {
        "dataset_id": key, "name": "query", "source_kind": "sql_query", "records_sha256": "b" * 64,
        "input_dataset_ids": list(parents),
        "derivation": {
            "version": 1, "status": "unverified", "input_digests": ["b" * 64] * len(parents),
            "definition": {"sql": sql, "tables": dict(zip(("orders", "products"), parents))},
        },
    }


@pytest.mark.parametrize("fault", [
    "ok", "wrong_sql", "wrong_alias", "digest", "old_chart", "old_embedded", "old_report",
    "ambiguity", "legacy", "synthetic_issue", "mixed", "foreign", "cycle", "conflict",
])
def test_delivery_preserves_original_graph_and_rejects_ambiguous_replacements(tmp_path, fault):
    turn = _recovered_turn(tmp_path)
    sql = "SELECT * FROM orders " + " " * 400
    old = _query("old", "p", sql=sql)
    fresh = _query("fresh", "q", sql=sql)
    turn.note_calculation(old, terminal=True, emit_card=False, calculated=True)
    turn.note_calculation(fresh, terminal=True, emit_card=False, calculated=fault != "foreign")
    evidence = turn.evidence
    if fault == "wrong_sql":
        fresh["derivation"]["definition"]["sql"] += " LIMIT 1"
    if fault == "wrong_alias":
        fresh["derivation"]["definition"]["tables"] = {"other": "q"}
    if fault == "digest":
        old["derivation"]["input_digests"][0] = "x" * 64
    if fault == "old_chart":
        evidence.charts.add("old")
    if fault == "old_embedded":
        evidence.embedded.add("old")
    if fault == "old_report":
        evidence.outputs["xlsx"] = {"old"}
    if fault == "ambiguity":
        turn.note_calculation(_query("another", "q", sql=sql), terminal=False, calculated=True, emit_card=False)
    if fault == "legacy":
        turn.authorize_dataset_sources = None
    if fault == "synthetic_issue":
        turn.calculation_issues["aggregation:p"] = "CALCULATION_UNVERIFIED"
    if fault == "mixed":
        evidence.results["mixed"] = _query("mixed", "fresh", "old")
    if fault == "cycle":
        evidence.results["broken"] = _query("broken", "broken")
    if fault == "conflict":
        turn.calculation_issues["old"] = "CALCULATION_CONFLICT"
    before = deepcopy(evidence.results)
    view = turn.selection()
    if fault in {"ok", "mixed"}:
        assert view and not view.missing and set(view.results) == {"fresh"}
        assert turn.may_publish(["fresh"])
        assert not turn.may_publish(["old"]) and not turn.may_publish(["mixed"])
        copy = view.for_verification(evidence)
        copy.checked_datasets["fresh"] = "ok"
        assert not evidence.checked_datasets
    else:
        assert not turn.may_publish(["fresh"])
    assert evidence.results == before and "p" in evidence.sources


def test_recovery_joint_sql_requires_both_positions_in_same_branch(tmp_path):
    turn = _recovered_turn(tmp_path)
    state = turn.collections
    products = state.plan("C", "orders", "products")
    meta = _meta("c", "C")
    state.bind(products, [meta])
    evidence = turn.evidence
    evidence.sources["c"] = meta
    evidence.planned_inputs = list(state.order)
    plans = [SimpleNamespace(alias=task.alias, tab_id=task.tab) for task in state.order]
    evidence.intent = SimpleNamespace(route="multi_source", tab_plans=plans, fill_target=None)
    evidence.results["b_only"] = _query("b_only", "q")
    evidence.results["c_only"] = _query("c_only", "c")
    assert not turn.can_deliver_multi_source_observed
    evidence.results["joint"] = _query("joint", "b_only", "c_only", sql="SELECT * FROM orders JOIN products")
    assert turn.can_deliver_multi_source_observed
    assert turn.may_publish(["joint"]) and not turn.may_publish(["b_only"])
    evidence.planned_inputs.reverse()
    assert turn.inputs_blocked


@pytest.mark.parametrize("wide", [False, True])
def test_recovery_deep_graph_does_not_recurse_or_expand_shared_paths(tmp_path, wide):
    turn = _recovered_turn(tmp_path)
    previous = "p"
    for index in range(1200):
        key = "sql_" + str(index)
        turn.evidence.results[key] = _query(key, previous, "q")
        if not wide:
            previous = key
    view = turn.selection()
    assert view and len(view.stale) == 1201 and not view.results


@pytest.mark.parametrize("fault", ["replaced", "sealed", "denied"])
async def test_chart_does_not_publish_after_async_boundary(tmp_path, monkeypatch, fault):
    from jiuwenswarm.genesis_workbench import workbench_toolset

    turn = _recovered_turn(tmp_path)
    tools = {t.card.name: t for t in workbench_toolset.build_workbench_host_tools(turn)}
    events = []
    turn.emit = lambda event, data: events.append(event)
    state = turn.collections
    calls = []

    async def authorize(ids):
        calls.append(ids)
        if len(calls) == 2:
            if fault == "replaced":
                turn.collections = CollectionState()
            elif fault == "sealed":
                state.seal()
            else:
                raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "denied")

    turn.authorize_dataset_sources = authorize
    monkeypatch.setattr(workbench_toolset, "build_chart_spec", lambda *args, **params: {"chartType": "bar"})
    result = json.loads(await tools["workbench_render_chart"].invoke({"dataset_id": "q"}))
    assert calls == [["q"], ["q"]] and not result["ok"]
    assert not turn.evidence.charts and not events


async def test_report_retry_only_settles_identical_request(tmp_path, monkeypatch):
    from jiuwenswarm.genesis_workbench import workbench_toolset
    from jiuwenswarm.genesis_workbench.datasets import save_dataset

    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="guided_auto",
    )
    meta, _, _ = save_dataset(
        tmp_path, '[{"n": 1}, {"n": 2}]', name="Table", source_app_id="orders",
        source_url="https://fixture.test/orders", source_kind="visible_table", pages_fetched=1,
    )
    tools = {t.card.name: t for t in workbench_toolset.build_workbench_host_tools(collector)}
    metrics = []
    for label in ("a", "b"):
        value = json.loads(await tools["workbench_analyze_dataset"].invoke({
            "name": label, "dataset_id": meta["dataset_id"], "metric": "count",
        }))
        metrics.append(value["dataset_id"])

    def fail_report(*args, **kwargs):
        raise OSError("unavailable")

    async def report(key):
        return json.loads(await tools["workbench_generate_word_report"].invoke({
            "title": "Orders", "sections": [{"dataset_id": key, "chart_type": "none"}],
            "overview_dataset_id": meta["dataset_id"],
        }))

    with monkeypatch.context() as patch:
        patch.setattr(workbench_toolset, "generate_word_report", fail_report)
        assert not (await report(metrics[0]))["ok"]
    assert collector.report_failures and not collector.delivered_artifacts
    assert (await report(metrics[1]))["ok"]
    assert collector.report_failures
    assert (await report(metrics[0]))["ok"]
    assert not collector.report_failures and len(collector.delivered_artifacts) == 2


def test_recovery_does_not_rebind_an_unaffected_sibling_with_identical_definition(tmp_path):
    turn = _recovered_turn(tmp_path)
    turn.evidence.sources["c"] = _meta("c", "C")
    for key in ("left", "right"):
        turn.note_calculation(_query(key, "c"), terminal=False, emit_card=False, calculated=True)
    turn.note_calculation(_query("original", "p", "left"), terminal=True, emit_card=False, calculated=True)
    turn.note_calculation(_query("wrong", "q", "right"), terminal=True, emit_card=False, calculated=True)
    assert not turn.inputs_blocked and not turn.can_deliver_observed_review
    turn.note_calculation(_query("correct", "q", "left"), terminal=True, emit_card=False, calculated=True)
    assert turn.can_deliver_observed_review and turn.may_publish(["correct"])


@pytest.mark.parametrize("source,manual,allowed", [
    ("q", True, True), ("q", False, False), ("p", True, False), ("old", True, False), ("", True, False),
])
async def test_fill_proposal_after_recovery_needs_fresh_input_and_review(tmp_path, monkeypatch, source, manual, allowed):
    from jiuwenswarm.genesis_workbench import workbench_toolset

    turn = _recovered_turn(tmp_path)
    datasets = {**turn.evidence.sources, "old": _query("old", "p")}
    monkeypatch.setattr(workbench_toolset, "load_dataset", lambda directory, key: (datasets[key], [{"count": 1}]))
    tools = {t.card.name: t for t in workbench_toolset.build_workbench_host_tools(turn)}
    events = []
    turn.emit = lambda event, data: events.append(event)
    result = json.loads(await tools["workbench_propose_fill_plan"].invoke({
        "fill_plan": [{"field_id": "count", "value": "1"}],
        "source_dataset_id": source, "requires_human_submit": manual,
    }))
    assert result["ok"] is allowed
    assert ("ui.fill_plan" in events) is allowed
    assert turn.published_inputs == ({"q"} if allowed else set())
