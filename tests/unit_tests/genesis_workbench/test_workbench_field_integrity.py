"""Exercise field loss and scope evidence across both API storage formats."""

from hashlib import sha256
import json
from threading import Event

import pytest

from jiuwenswarm.genesis_workbench.batch_store import encode
from jiuwenswarm.genesis_workbench.datasets import inspect_dataset, load_dataset, save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.page_stream import _collect


def _proof(rows, filters):
    return {
        "protocol": "snapshot_v1", "snapshot_digest": "a" * 64, "key_path": "id", "grain": "order",
        "scope_fields": list(filters), "scope_values": filters, "items_path": "data.items",
        "scope_digest": sha256(encode(["https://example.test", "/orders", "data.items", sorted(filters.items())])).hexdigest(),
        "key_digest": sha256(encode([row["id"] for row in rows])).hexdigest(), "page_rows": [len(rows)],
        "received_rows": len(rows), "terminated": True,
    }


def _capture(root, rows, proof, streaming=False, conflict=None):
    cov = {"status": "complete", "channel": "api_capture", "captured_pages": 1, "captured_rows": len(rows)}
    if conflict:
        cov.update(conflict)
    url = "https://example.test/orders"
    if streaming:
        parts = iter([
            {"ok": True, "done": False, "sequence": 0, "pass": 1, "snapshot_key": "id",
             "records": rows, "continuation": "more"},
            {"ok": True, "done": True, "sequence": 1, "pages_fetched": 1, "source_url": url,
             "coverage": cov, "collection": proof},
        ])
        return _collect(
            root, "app", "tab_" + "a" * 32, ["https://example.test"], {"max_records": 20000, "max_pages": 2},
            "orders", lambda _: next(parts), Event(),
        )[0]
    return save_dataset(
        root, json.dumps(rows), name="orders", source_app_id="app", source_url=url, pages_fetched=1,
        source_kind="api_capture", collection=proof, coverage=cov,
    )[0]


@pytest.mark.parametrize("streaming", [False, True])
def test_field_loss_precedes_redaction_and_survives_reopen(tmp_path, streaming):
    rows = [{"id": i, "amount": 10, "secretaryDepartment": "[REDACTED]"} for i in range(1002)]
    rows[-1]["extra"] = {"value": "[REDACTED]", "password": "must-not-persist"}
    filters = {"year": "2026", "department": "技术部"}
    meta = _capture(tmp_path, rows, _proof(rows, filters), streaming)
    stored, values = load_dataset(tmp_path, meta["dataset_id"])
    assert stored["coverage"]["status"] == "complete"
    assert stored["field_coverage"] == meta["field_coverage"]
    assert stored["field_coverage"]["status"] == "partial"
    assert stored["field_coverage"]["removed_fields"] == 2
    assert stored["field_coverage"]["masked_fields"] == 1
    assert stored["field_coverage"]["missing_fields"] >= 1
    assert stored["collection"]["scope_values"] == filters
    assert stored["collection"]["items_path"] == "data.items"
    assert "secretaryDepartment" not in values[0]
    assert "password" not in values[-1]["extra"]
    assert inspect_dataset(tmp_path, meta["dataset_id"])["field_coverage"] == meta["field_coverage"]
    for path in (tmp_path / "work" / "datasets" / meta["dataset_id"]).glob("*.json"):
        assert b"must-not-persist" not in path.read_bytes()
        assert b"secretaryDepartment" not in path.read_bytes()


@pytest.mark.parametrize("streaming", [False, True])
def test_complete_fields_preserve_empty_filters_and_protect_evidence(tmp_path, streaming):
    rows = [{"id": 1, "name": "item"}, {"id": 2, "name": None}]
    meta = _capture(tmp_path, rows, _proof(rows, {}), streaming)
    assert meta["collection"]["scope_values"] == {}
    assert meta["field_coverage"] == {
        "version": 1, "status": "complete", "observed_fields": 2,
        "missing_fields": 0, "masked_fields": 0, "removed_fields": 0,
    }
    path = tmp_path / "work" / "datasets" / meta["dataset_id"] / "metadata.json"
    updated = json.loads(path.read_bytes())
    updated["field_coverage"]["observed_fields"] += 1
    path.write_bytes(encode(updated))
    with pytest.raises(WorkbenchError):
        load_dataset(tmp_path, meta["dataset_id"])


@pytest.mark.parametrize("change", ["value", "field", "path", "url"])
def test_filters_cannot_claim_a_different_scope(tmp_path, change):
    rows = [{"id": 1}]
    proof = _proof(rows, {"dept": "A"})
    if change == "value":
        proof["scope_values"]["dept"] = "B"
    elif change == "field":
        proof["scope_fields"] = []
    elif change == "path":
        proof["items_path"] = "other"
    else:
        proof["scope_digest"] = "b" * 64
    assert _capture(tmp_path, rows, proof)["coverage"]["status"] != "complete"


def test_conflicting_totals_never_upgrade_to_complete(tmp_path):
    rows = [{"id": 1}, {"id": 2}]
    cov = {"expected_rows": 2, "conflicting_rows": 20, "conflicting_page": 1}
    meta = _capture(tmp_path, rows, _proof(rows, {}), conflict=cov)
    stored = load_dataset(tmp_path, meta["dataset_id"])[0]["coverage"]
    assert stored["status"] != "complete"
    assert stored["reason"] == "COLLECTION_TOTAL_CONFLICT"
    assert stored["conflicting_rows"] == 20 and stored["conflicting_page"] == 1


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("case", [
    "mixed", "first_missing", "last_missing", "null", "masked", "ambiguous", "layout_change", "valid",
])
def test_api_scope_echo_cannot_contradict_snapshot(tmp_path, streaming, case):
    rows = [{"id": i, "division": {"code": "01"}, "year": 2026} for i in range(1002)]
    filters = {"division.code": "01", "year": "2026", "from": "2026-01-01"}
    if case == "mixed":
        rows[-1]["division"]["code"] = "02"
    elif case == "first_missing":
        rows[0].pop("year")
    elif case == "last_missing":
        del rows[-1]["division"]["code"]
    elif case == "null":
        rows[-1]["year"] = None
    elif case == "masked":
        rows[-1]["year"] = "[REDACTED]"
    elif case == "ambiguous":
        rows[-1]["division.code"] = "01"
    elif case == "layout_change":
        rows[-1]["division.code"] = rows[-1].pop("division")["code"]
    proof = _proof(rows, filters)
    if case == "valid":
        meta = _capture(tmp_path, rows, proof, streaming)
        assert load_dataset(tmp_path, meta["dataset_id"])[0]["coverage"]["status"] == "complete"
    else:
        with pytest.raises(WorkbenchError) as caught:
            _capture(tmp_path, rows, proof, streaming)
        assert caught.value.code == "COLLECTION_SCOPE_MISMATCH"
        assert not list(tmp_path.rglob("ds_*/metadata.json"))
