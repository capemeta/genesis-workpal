"""Fixed business answers and failure injection for Workbench P3."""

from hashlib import sha256
import json
from pathlib import Path

from docx import Document
from openpyxl import load_workbook
import pytest

from jiuwenswarm.genesis_workbench import analysis, reconciliation, word_report
from jiuwenswarm.genesis_workbench.datasets import load_dataset, save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.sql_query import query_datasets


_AS_OF = "2026-12-01T00:00:00Z"
_SCOPE = sha256(json.dumps([["as_of", _AS_OF]], separators=(",", ":")).encode()).hexdigest()


def _save(directory, rows, *, app="fixture", snapshot=True, grain="order", scope=_SCOPE, as_of=_AS_OF):
    evidence = None
    coverage = None
    if snapshot:
        evidence = {
            "protocol": "snapshot_v1", "scope_digest": sha256(json.dumps(
                [f"https://{app}.test", "/list", "items", [["as_of", as_of]]], separators=(",", ":"),
            ).encode()).hexdigest(), "scope_values": {"as_of": as_of}, "items_path": "items",
            "comparison_scope_digest": scope, "scope_fields": ["as_of"], "snapshot_digest": "3" * 64,
            "key_path": "id", "grain": grain, "page_rows": [len(rows)], "received_rows": len(rows),
            "terminated": True, "key_digest": sha256(json.dumps(
                [row["id"] for row in rows], separators=(",", ":"),
            ).encode()).hexdigest(),
        }
        coverage = {"status": "complete", "captured_pages": 1, "captured_rows": len(rows)}
    meta, _, _ = save_dataset(
        directory, json.dumps(rows), name=app, source_app_id=app, source_url=f"https://{app}.test/list",
        pages_fetched=1, source_kind="api_capture" if snapshot else "provided_records",
        coverage=coverage, collection=evidence, source_tab_id="tab_" + ("b" if app == "ledger" else "a") * 32,
    )
    return meta["dataset_id"]


@pytest.mark.parametrize("first, second", [
    ({"fee": {"net": "10"}, "fee.net": "999"}, {"fee": {"net": "10"}}),
    ({"fee.net": "10"}, {"fee": {"net": "10"}}),
    ({"fee": {"net": "10"}}, {"fee.net": "10"}),
    ({"fee": ["10"]}, {"fee": {"0": "10"}}),
])
def test_dotted_column_must_have_one_identity(tmp_path, first, second):
    key = _save(tmp_path, [{"id": i, "u": "CNY", **r} for i, r in enumerate([first, second])])
    path = "fee.0" if isinstance(first.get("fee"), list) else "fee.net"
    with pytest.raises(WorkbenchError) as error:
        analysis.analyze_dataset(tmp_path, key, "Fee", metric="sum", value_column=path, unit_column="u")
    assert error.value.code == "AMBIGUOUS_FIELD_PATH"


def test_replay_preserves_nested_and_literal_identity(tmp_path):
    from jiuwenswarm.genesis_workbench.verification import TaskContract, TurnEvidence

    contract = None
    for data, identity in (({"fee.net": 10}, ["fee.net"]), ({"fee": {"net": 10}}, ["fee", "net"])):
        key = _save(tmp_path, [{"id": 1, "u": "CNY", **data}])
        result = analysis.analyze_dataset(tmp_path, key, "Fee", metric="sum", value_column="fee.net", unit_column="u")
        proof = analysis.read_calculation(tmp_path, *load_dataset(tmp_path, result["dataset_id"]))
        assert proof["status"] == "verified" and proof["total"] == 10
        assert json.loads(proof["definition"]["field_paths"]) == [identity]
        evidence = TurnEvidence(
            sources={key: load_dataset(tmp_path, key)[0]}, results={result["dataset_id"]: result}, contract=contract,
        )
        verdict = evidence.evaluate(tmp_path, "", True)
        if not contract:
            contract = TaskContract.parse(verdict["candidate"])
            assert contract
        else:
            assert verdict["status"] == "incomplete"


def test_grouped_turn_delivers_exact_values_and_keeps_path_binding(tmp_path):
    from jiuwenswarm.genesis_workbench.verification import TaskContract, TurnEvidence

    def collect(flat):
        rows = [
            {"id": i, "amt": amount, "unit": "CNY",
             **({"info.team": team} if flat else {"info": {"team": team}})}
            for i, (team, amount) in enumerate([("East", "9007199254740993.01"), ("West", "0.2"), ("East", "0.02")])
        ]
        key = _save(tmp_path, rows)
        summary = analysis.analyze_dataset(
            tmp_path, key, "By team", metric="sum", value_column="amt", group_column="info.team", unit_column="unit",
        )
        return TurnEvidence(sources={key: load_dataset(tmp_path, key)[0]}, results={summary["dataset_id"]: summary})

    plan = collect(False).evaluate(tmp_path, "按部门统计", True)["candidate"]
    assert json.loads(plan["metrics"][0]["field_paths"]) == [["info", "team"]]
    confirmed = collect(False)
    confirmed.contract = TaskContract.parse(plan)
    result = confirmed.evaluate(tmp_path, "确认", True)
    assert result["status"] == "verified"
    assert result["facts"][0]["breakdown"] == {
        "count": 2,
        "items": [
            {"period": "", "label": "East", "value": "9007199254740993.03"},
            {"period": "", "label": "West", "value": "0.2"},
        ],
    }
    changed = collect(True)
    changed.contract = confirmed.contract
    assert changed.evaluate(tmp_path, "确认", True)["status"] == "incomplete"


def test_nested_dotted_shadow_and_reserved_labels(tmp_path):
    source = _save(tmp_path, [{"id": 1, "fee": {"tax.net": 90, "tax": {"net": 3}}, "u": "CNY"}])
    with pytest.raises(WorkbenchError) as error:
        analysis.analyze_dataset(tmp_path, source, "Fee", metric="sum", value_column="fee.tax.net", unit_column="u")
    assert error.value.code == "AMBIGUOUS_FIELD_PATH"
    source = _save(tmp_path, [{"id": i, "dept": v} for i, v in enumerate([None, "（空值）"])])
    with pytest.raises(WorkbenchError) as label:
        analysis.analyze_dataset(tmp_path, source, "Dept", group_column="dept")
    assert label.value.code == "AMBIGUOUS_GROUP_LABEL"


def test_invalid_instant_is_not_comparable_even_with_matching_digest(tmp_path):
    invalid = "2026-02-30T00:00:00Z"
    digest = sha256(json.dumps([["as_of", invalid]], separators=(",", ":")).encode()).hexdigest()
    rows = [{"id": "1", "state": "done"}]
    left, right = (_save(tmp_path, rows, app=app, scope=digest, as_of=invalid) for app in ("orders", "ledger"))
    result, _ = reconciliation.reconcile_datasets(
        tmp_path, left, right, "id", "id", "State", "one_to_one",
        value_fields=[{"left": "state", "right": "state", "type": "text"}],
    )
    assert not result["derivation"]["checks"]["same_scope_and_time"]
    assert result["derivation"]["status"] == "unverified"


@pytest.mark.parametrize("date", ["2026-12-02T00:00:00Z", "2026-02-30T00:00:00Z", "2026-12-01"])
def test_same_untrusted_comparison_digest_cannot_bind_different_times(tmp_path, date):
    rows = [{"id": 1, "state": "done"}]
    left = _save(tmp_path, rows)
    right = _save(tmp_path, rows, app="ledger", as_of=date)
    result, _ = reconciliation.reconcile_datasets(
        tmp_path, left, right, "id", "id", "State", "one_to_one",
        value_fields=[{"left": "state", "right": "state", "type": "text"}],
    )
    assert not result["derivation"]["checks"]["same_scope_and_time"]
    assert result["derivation"]["status"] == "unverified"


def test_undeclared_join_cannot_prove_a_business_discrepancy(tmp_path):
    left = _save(tmp_path, [{"id": "1", "local": "A", "state": "done"}])
    right = _save(tmp_path, [{"id": "1", "local": "B", "state": "done"}], app="ledger")
    result, metrics = reconciliation.reconcile_datasets(
        tmp_path, left, right, "local", "local", "State", "one_to_one",
        value_fields=[{"left": "state", "right": "state", "type": "text"}],
    )
    assert metrics["仅左表"] == metrics["仅右表"] == 1
    assert result["derivation"]["status"] == "unverified"


def test_reconciliation_keeps_typed_keys_and_binds_compared_paths(tmp_path):
    left = _save(tmp_path, [{"id": 0, "item": {"state": "done"}}])
    fields = [{"left": "item.state", "right": "item.state", "type": "text"}]
    for identifier in ("0", 0):
        right = _save(tmp_path, [{"id": identifier, "item": {"state": "done"}}], app="ledger")
        result, metrics = reconciliation.reconcile_datasets(
            tmp_path, left, right, "id", "id", "State", "one_to_one", value_fields=fields,
        )
        assert metrics["唯一匹配"] == int(identifier == 0)
        assert (result["derivation"]["status"] == "verified") == (identifier == 0)
        comparison = result["derivation"]["definition"]["value_fields"][0]
        assert json.loads(comparison["field_paths"]) == [["item", "state"], ["item", "state"]]
        reconciliation.generate_report(tmp_path, result["dataset_id"], "xlsx")
    shadowed = _save(tmp_path, [{"id": 0, "item": {"state": "bad"}, "item.state": "done"}], app="ledger")
    with pytest.raises(WorkbenchError) as error:
        reconciliation.reconcile_datasets(tmp_path, left, shadowed, "id", "id", "State", "one_to_one", value_fields=fields)
    assert error.value.code == "AMBIGUOUS_FIELD_PATH"


def test_empty_group_and_real_business_label_are_distinct_in_word(tmp_path):
    source = _save(tmp_path, [{"id": i, "dept": v} for i, v in enumerate([None, "", "未填写"])])
    result = analysis.analyze_dataset(tmp_path, source, "Dept", group_column="dept")
    _, rows, _, _, _ = word_report._extract_table_for_dataset(*load_dataset(tmp_path, result["dataset_id"]))
    assert len({row[0] for row in rows[:-1]}) == 3
    assert rows[-1][1] == "3"


def test_government_margins_and_rows_independent_of_input_order(tmp_path):
    rows = [
        {"id": f"{i:03d}", "dept": i // 6 % 4, "status": i % 6, "both": f"{i // 6 % 4}/{i % 6}"}
        for i in range(399)
    ]
    expected = {
        "dept": [102, 102, 99, 96],
        "status": [67, 67, 67, 66, 66, 66],
        "both": [17] * 12 + [17, 17, 17, 16, 16, 16] + [16] * 6,
    }
    forward, reversed_rows = (_save(tmp_path, items) for items in (rows, list(reversed(rows))))
    for column, answer in expected.items():
        outputs = [analysis.analyze_dataset(tmp_path, key, column, group_column=column) for key in (forward, reversed_rows)]
        for output in outputs:
            assert output["derivation"]["total"] == 399
            assert output["derivation"]["status"] == "verified"
            assert [row["count"] for row in load_dataset(tmp_path, output["dataset_id"])[1]] == answer
        assert outputs[0]["records_sha256"] == outputs[1]["records_sha256"]


def test_ratio_and_left_closed_date_range_and_missing_measurements(tmp_path):
    source = _save(tmp_path, [
        {"id": "01", "n": "1", "d": "2", "u": "pieces", "date": "2026-12-16T23:59:58+08:00"},
        {"id": "02", "n": "9", "d": "10", "u": "pieces", "date": "2026-12-16"},
        {"id": "03", "n": "3", "d": "4", "u": "pieces", "date": "2026-12-17T00:00:00+08:00"},
    ])
    opts = dict(value_column="n", denominator_column="d", unit_column="u", metric="ratio",
                date_column="date", time_bucket="day", from_date="2026-12-16", until_date="2026-12-17")
    result = analysis.analyze_dataset(tmp_path, source, "Yield", **opts)["derivation"]
    assert result["status"] == "verified"
    assert (result["numerator"], result["denominator"], result["total"]) == (10, 12, 83.33)
    assert result["excluded"] == {"outside_date_range": 1}
    bad = _save(tmp_path, [
        {"id": "0", "n": "0", "d": "0", "u": "pieces", "date": "2026-12-16"},
        {"id": "1", "n": "", "d": "12", "u": "pieces", "date": "2026-12-16"},
    ])
    invalid = analysis.analyze_dataset(tmp_path, bad, "Undefined yield", **opts)["derivation"]
    assert invalid["total"] is None and invalid["status"] == "unverified"
    assert invalid["excluded"] == {"invalid_number": 1}


def test_order_grain_decimal_and_unsupported_sql_join(tmp_path):
    orders = _save(tmp_path, [
        {"id": "001", "amount": "10.10", "unit": "CNY"}, {"id": "002", "amount": "20.20", "unit": "CNY"},
        {"id": "003", "amount": "-5.05", "unit": "CNY"},
    ])
    details = _save(tmp_path, [
        {"id": "L1", "order": "001"}, {"id": "L2", "order": "001"}, {"id": "L3", "order": "002"},
    ], grain="line")
    opts = dict(value_column="amount", unit_column="unit", metric="sum")
    assert analysis.analyze_dataset(tmp_path, orders, "Order net", **opts)["derivation"]["total"] == 25.25
    joined = query_datasets(tmp_path, {"o": orders, "d": details}, """
        SELECT SUM(o.amount) AS draft_total FROM o JOIN d ON o.id = d."order" LIMIT 1
    """, "Exploratory join")
    metadata, rows = load_dataset(tmp_path, joined["dataset_id"])
    assert metadata["derivation"]["status"] == "unverified"
    assert rows == [{"draft_total": 40.4}]
    mixed = _save(tmp_path, [{"id": "001", "amount": "1", "unit": "CNY"}, {"id": "002", "amount": "2", "unit": "USD"}])
    with pytest.raises(WorkbenchError, match="币种") as error:
        analysis.analyze_dataset(tmp_path, mixed, "Mixed", **opts)
    assert error.value.code == "MIXED_MEASUREMENT_UNITS"
    exact = _save(tmp_path, [{"id": "0000000000000001", "amount": "9007199254740993.09", "unit": "CNY"}])
    assert analysis.analyze_dataset(tmp_path, exact, "Large", **opts)["derivation"]["total"] == "9007199254740993.09"
    with pytest.raises(WorkbenchError) as dictionary:
        analysis.analyze_dataset(tmp_path, orders, "Dictionary", group_column="id", value_labels={"001": "A", "002": "A"})
    assert dictionary.value.code == "INVALID_VALUE_LABELS"


def test_same_totals_different_keys_values_and_source_mismatch(tmp_path):
    left = _save(tmp_path, [{"id": "A", "money": "10", "unit": "CNY"}, {"id": "B", "money": "20", "unit": "CNY"}])
    other = [{"id": "A", "money": "11", "unit": "CNY"}, {"id": "C", "money": "19", "unit": "CNY"}]
    fields = [{"left": "money", "right": "money", "type": "decimal", "left_unit": "unit", "right_unit": "unit"}]
    for scope, status in ((_SCOPE, "conflict"), ("4" * 64, "unverified")):
        right = _save(tmp_path, other, app="ledger", scope=scope)
        saved, metrics = reconciliation.reconcile_datasets(
            tmp_path, left, right, "id", "id", "Key and value", "one_to_one", value_fields=fields,
        )
        assert saved["derivation"]["status"] == status
        assert (metrics["仅左表"], metrics["仅右表"], metrics["值不一致"]) == (1, 1, 1)
    right = _save(tmp_path, [{"id": "A", "money": "10", "unit": None}], app="ledger", snapshot=False)
    saved, metrics = reconciliation.reconcile_datasets(
        tmp_path, left, right, "id", "id", "Unknown", "one_to_one", value_fields=fields,
    )
    assert saved["derivation"]["status"] == "unverified"
    assert metrics["无法比较"] == 1


def test_reconciliation_staging_readback_rejects_valid_zip_with_wrong_cells(tmp_path, monkeypatch):
    left, right = (_save(tmp_path, [{"id": "001", "state": "paid"}], app=app) for app in ("orders", "ledger"))
    result, _ = reconciliation.reconcile_datasets(
        tmp_path, left, right, "id", "id", "State", "one_to_one",
        value_fields=[{"left": "state", "right": "state", "type": "text"}],
    )
    dataset_id = result["dataset_id"]
    writer, members = reconciliation._REPORT_WRITERS["xlsx"]

    def bad_excel(path, *args):
        writer(path, *args)
        book = load_workbook(path)
        book["汇总"]["B2"] = 99
        book.save(path)
        book.close()

    with monkeypatch.context() as patch:
        patch.setitem(reconciliation._REPORT_WRITERS, "xlsx", (bad_excel, members))
        with pytest.raises(WorkbenchError) as exc:
            reconciliation.generate_report(tmp_path, dataset_id, "xlsx")
        assert exc.value.code == "INVALID_REPORT"
        assert not list((tmp_path / "outputs").rglob("*.xlsx"))
    path = reconciliation.generate_report(tmp_path, dataset_id, "xlsx")
    bad_excel(path, *reconciliation._report_data(tmp_path, dataset_id))
    with pytest.raises(WorkbenchError) as exc:
        reconciliation.find_report(tmp_path, dataset_id, "xlsx")
    assert exc.value.code == "REPORT_UNAVAILABLE"
    assert reconciliation.generate_report(tmp_path, dataset_id, "xlsx") == path
    assert reconciliation.find_report(tmp_path, dataset_id, "xlsx") == path


def test_word_report_rejects_deleted_required_table_even_in_readable_docx(tmp_path, monkeypatch):
    source = _save(tmp_path, [{"id": "A", "group": "one"}, {"id": "B", "group": "two"}])
    result = analysis.analyze_dataset(tmp_path, source, "Groups", group_column="group")
    from docx.document import Document as DocumentType
    save = DocumentType.save

    def omit_table(doc, path):
        table = doc.tables[0]._tbl
        table.getparent().remove(table)
        save(doc, path)

    with monkeypatch.context() as patch:
        patch.setattr(DocumentType, "save", omit_table)
        with pytest.raises(WorkbenchError) as exc:
            word_report.generate_word_report(tmp_path, title="Groups", sections=[{"dataset_id": result["dataset_id"]}])
        assert exc.value.code == "INVALID_REPORT"
        assert not list(tmp_path.rglob("*.docx"))
    output = word_report.generate_word_report(tmp_path, title="Groups", sections=[{"dataset_id": result["dataset_id"]}])
    document = Document(Path(output["file_path"]))
    assert len(document.inline_shapes) == 1 and len(document.tables) == 1


def test_unverified_derivation_cannot_regain_complete_coverage(tmp_path):
    source = _save(tmp_path, [
        {"id": "001", "amount": "7", "currency": "EUR"},
        {"id": "002", "amount": "?", "currency": "EUR"},
    ])
    partial = analysis.analyze_dataset(tmp_path, source, "Net", metric="sum", value_column="amount", unit_column="currency")
    assert partial["derivation"]["status"] == "unverified"
    nested = analysis.analyze_dataset(tmp_path, partial["dataset_id"], "Count")
    assert nested["derivation"]["status"] == "unverified"
    assert nested["coverage"]["status"] != "complete"
    report = word_report.generate_word_report(tmp_path, title="Count", sections=[{"dataset_id": nested["dataset_id"]}])
    assert report["verification"] == "unverified"


def test_values_must_be_independent_of_join_keys(tmp_path):
    left, right = (_save(tmp_path, [{"id": "A", "net": app}], app=app) for app in ("invoices", "ledger"))
    data, _ = reconciliation.reconcile_datasets(
        tmp_path, left, right, "id", "id", "Check", "one_to_one",
        value_fields=[{"left": "id", "right": "id", "type": "text"}],
    )
    assert data["derivation"]["status"] == "unverified"


def test_ratio_unit_sparse_observations_and_report_binding(tmp_path):
    source = _save(tmp_path, [
        {"id": "a", "dept": "A", "date": "2026-06-01", "n": 1, "d": 2, "u": "pieces"},
        {"id": "b", "dept": "B", "date": "2026-06-02", "n": 9, "d": 10, "u": "pieces"},
    ])
    result = analysis.analyze_dataset(
        tmp_path, source, "Yield", group_column="dept", date_column="date", time_bucket="day",
        metric="ratio", value_column="n", denominator_column="d", unit_column="u",
    )
    dataset_id = result["dataset_id"]
    assert result["derivation"]["measure_unit"] == "%"
    spec = analysis.build_chart_spec(tmp_path, dataset_id)
    assert [g["counts"] for g in spec["grouping"]["series"]] == [[50, None], [None, 90]]
    sections = [{"dataset_id": dataset_id, "heading": "399 accepted"}]
    report = word_report.generate_word_report(tmp_path, title="399 accepted", sections=sections)
    text = "\n".join(p.text for p in Document(report["file_path"]).paragraphs)
    assert "83.33 %" in text and "399 accepted" not in text
    unrelated = _save(tmp_path, [{"id": "c"}])
    with pytest.raises(WorkbenchError):
        word_report.generate_word_report(tmp_path, title="Yield", sections=sections, overview_dataset_id=unrelated)


def test_legacy_mask_cannot_be_counted_as_a_business_group(tmp_path):
    source = _save(tmp_path, [{"id": "1", "shippingRegion": "[REDACTED]"},
                              {"id": "2", "shippingRegion": "[REDACTED]"}])
    data = analysis.analyze_dataset(tmp_path, source, "Regions", group_column="shippingRegion")
    assert data["derivation"]["status"] == "unverified"
    assert analysis.analyze_dataset(tmp_path, source, "Rows")["derivation"]["status"] == "verified"
    report = word_report.generate_word_report(tmp_path, title="Regions", sections=[{"dataset_id": data["dataset_id"]}])
    assert report["verification"] == "unverified"


def test_wide_file_must_not_silently_lose_fields(tmp_path):
    from jiuwenswarm.genesis_workbench.file_parser import extract_records_from_table_file

    source = tmp_path / "wide.csv"
    source.write_text(",".join(f"col{i}" for i in range(41)) + "\n" + ",".join(map(str, range(41))))
    rows, meta = extract_records_from_table_file(str(source), library_root=tmp_path, downloads_dir=tmp_path)
    assert rows[0]["col40"] == "40" and not meta["truncated"]


def test_language_hints_preserve_scope_without_treating_navigation_as_a_dataset():
    from jiuwenswarm.genesis_workbench.verification import request_hints

    assert request_hints("分别统计每一笔，按类别汇总").full_scope
    assert request_hints("分别统计每一笔，按类别汇总").metric
    assert not request_hints("展开全部菜单").full_scope
    assert not request_hints("Select all tabs").full_scope
    assert not request_hints("只看当前页，不用导出 Excel").formats
    assert request_hints("只解释怎么操作，然后生成 Word 报告").formats == {"docx"}
    assert request_hints("不要提交，只告诉我有多少条").count
    assert not request_hints("如何提交申请？").action


def test_count_does_not_prove_a_sum_or_grouping(tmp_path):
    from jiuwenswarm.genesis_workbench.verification import TurnEvidence

    counts = TurnEvidence(count_observed=True)
    assert counts.evaluate(tmp_path, "统计一下有多少条", True)["status"] == "observed"
    for prompt in ("统计条数和总额", "按部门统计", "count and sum", "按日分组"):
        assert "metric" in counts.evaluate(tmp_path, prompt, True)["missing"]


def test_language_hints_do_not_treat_password_as_a_word_report(tmp_path):
    from jiuwenswarm.genesis_workbench.verification import TurnEvidence

    for prompt in ("Where is the password field?", "How can I excel at this?", "¿Dónde está el botón?"):
        assert TurnEvidence().evaluate(tmp_path, prompt, True)["status"] == "reply"
    for prompt in ("生成Word和Excel", "Generate a Word document", "Export .xlsx"):
        assert TurnEvidence().evaluate(tmp_path, prompt, True)["status"] == "incomplete"


def test_missing_group_and_self_ratio_do_not_establish_measurement(tmp_path):
    source = _save(tmp_path, [{"id": "1", "team": "X", "unit": "kg", "n": 3},
                              {"id": "2", "unit": "kg", "n": 4}])
    missing = analysis.analyze_dataset(tmp_path, source, "By team", group_column="team")
    ratio = analysis.analyze_dataset(tmp_path, source, "Yield", metric="ratio", value_column="n",
                                     denominator_column="n", unit_column="unit")
    assert missing["derivation"]["status"] == "unverified"
    assert ratio["derivation"]["status"] == "unverified"


def test_two_source_contract_cannot_swap_value_fields_or_reuse_previous_batch(tmp_path):
    from jiuwenswarm.genesis_workbench.verification import TaskContract, TurnEvidence

    left = _save(tmp_path, [{"id": "A", "gross": "34.7", "code": "CHF"}], app="shop")
    right = _save(tmp_path, [{"id": "A", "gross": "11.8", "net": 34.7, "currency": "CHF"}], app="ledger")
    fields = [{"left": "gross", "right": "net", "type": "decimal", "left_unit": "code", "right_unit": "currency"}]
    meta, _ = reconciliation.reconcile_datasets(
        tmp_path, left, right, "id", "id", "Amounts", "one_to_one", value_fields=fields,
    )
    evidence = TurnEvidence(sources={key: load_dataset(tmp_path, key)[0] for key in [right, left]},
                            results={meta["dataset_id"]: meta})
    plan = evidence.evaluate(tmp_path, "", True)["candidate"]
    assert plan and plan["comparisons"] == fields
    evidence.contract = TaskContract.parse(plan)
    assert evidence.evaluate(tmp_path, "", True)["status"] == "verified"
    evidence.contract = TaskContract.parse({**plan, "comparisons": [{**fields[0], "right": "gross"}]})
    assert evidence.evaluate(tmp_path, "", True)["status"] == "incomplete"
    evidence.contract = TaskContract.parse(plan)
    new_left = _save(tmp_path, [{"id": "A", "gross": "1", "code": "CHF"}], app="shop")
    del evidence.sources[left]
    evidence.sources[new_left] = load_dataset(tmp_path, new_left)[0]
    assert evidence.evaluate(tmp_path, "", True)["status"] == "incomplete"


def test_verified_contract_requires_each_binding_and_every_format(tmp_path):
    from jiuwenswarm.genesis_workbench.verification import TaskContract, TurnEvidence

    source = _save(tmp_path, [{"id": "Q", "kg": 30, "u": "kg", "区": "八区"}])
    calc = analysis.analyze_dataset(tmp_path, source, "Mass", metric="sum", value_column="kg",
                                    group_column="区", unit_column="u")
    key = calc["dataset_id"]
    evidence = TurnEvidence(sources={source: load_dataset(tmp_path, source)[0]}, results={key: calc})
    for fmt in ("docx", "xlsx"):
        evidence.record_output({"file_path": f"x.{fmt}", "delivery_sha256": "f" * 64,
                                "checked_artifact_ref": f"x.{fmt}", "embedded_dataset_ids": [key] if fmt == "docx" else []}, [key])
    initial = evidence.evaluate(tmp_path, "作成してください", True)
    assert initial["status"] == "observed"
    plan = initial["candidate"]
    assert plan["charts"] and set(plan["formats"]) == {"docx", "xlsx"}
    evidence.contract = TaskContract.parse(plan)
    assert evidence.evaluate(tmp_path, "", True)["status"] == "verified"
    evidence.deliveries[1]["ref"] = evidence.deliveries[0]["ref"]
    assert evidence.evaluate(tmp_path, "", True)["status"] == "incomplete"
    evidence.deliveries[1]["ref"] = "x.xlsx"
    for section, field, wrong in (
        ("sources", "scope_digest", "9" * 64), ("sources", "tab_id", "tab_" + "b" * 32),
        ("sources", "grain", "parcel"), ("metrics", "group_column", "other"),
        ("metrics", "metric", "avg"), ("metrics", "measure_unit", "lb"),
    ):
        altered = {**plan, section: [{**plan[section][0], field: wrong}]}
        evidence.contract = TaskContract.parse(altered)
        assert evidence.evaluate(tmp_path, "", True)["status"] == "incomplete"
    evidence.contract = TaskContract.parse(plan)
    evidence.outputs["docx"] = {source}
    assert "docx" in evidence.evaluate(tmp_path, "", True)["missing"]
    evidence.outputs["docx"] = {key}
    evidence.embedded.clear()
    assert "chart" in evidence.evaluate(tmp_path, "", True)["missing"]
    with pytest.raises(WorkbenchError):
        TaskContract.parse({**plan, "verified": True})


async def test_field_loss_blocks_raw_delivery_but_allows_independent_metric(tmp_path):
    from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools

    key = _save(tmp_path, [{"id": "a", "secretaryDepartment": "[REDACTED]", "cost": "33.5", "unit": "CNY"}])
    coll = WorkbenchTurnEventCollector(session_dir=tmp_path, app_id="fixture", app_name="orders",
                                       exec_mode="guided_auto", context_tab_id="tab_" + "a" * 32,
                                       allowed_origins=["https://fixture.test"], browser_snapshot_available=True)
    coll.emit_collection(load_dataset(tmp_path, key)[0])
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(coll)}
    raw = json.loads(await tools["workbench_export_excel"].invoke({"dataset_id": key}))
    assert raw["code"] == "FIELD_SCOPE_INCOMPLETE" and not raw["ok"]
    assert not list(tmp_path.rglob("*.xlsx"))
    assert coll.evidence.evaluate(tmp_path, "", True)["candidate"] is None
    calc = analysis.analyze_dataset(tmp_path, key, "Cost", metric="sum", value_column="cost", unit_column="unit")
    coll.note_calculation(calc, terminal=True)
    plan = coll.evidence.evaluate(tmp_path, "", True)["candidate"]
    assert plan["sources"][0]["scope_values"] == {"as_of": _AS_OF}
    assert plan["metrics"][0]["value_column"] == "cost"


def test_changed_displayed_scope_cannot_be_verified(tmp_path):
    from jiuwenswarm.genesis_workbench.verification import TaskContract, TurnEvidence

    key = _save(tmp_path, [{"id": "a"}])
    evidence = TurnEvidence(sources={key: load_dataset(tmp_path, key)[0]})
    plan = evidence.evaluate(tmp_path, "", True)["candidate"]
    assert plan["sources"][0]["scope_values"] == {"as_of": _AS_OF}
    plan["sources"][0]["scope_values"] = {"as_of": "2025-01-01"}
    evidence.contract = TaskContract.parse(plan)
    assert evidence.evaluate(tmp_path, "", True)["status"] == "incomplete"


def test_raw_candidate_cannot_lose_an_entire_column_between_runs(tmp_path):
    from jiuwenswarm.genesis_workbench.verification import TaskContract, TurnEvidence

    first = _save(tmp_path, [{"id": "A", "department": "Ops"}])
    run = TurnEvidence(sources={first: load_dataset(tmp_path, first)[0]})
    plan = run.evaluate(tmp_path, "", True)["candidate"]
    run.contract = TaskContract.parse(plan)
    assert run.evaluate(tmp_path, "", True)["status"] == "verified"
    second = _save(tmp_path, [{"id": "B", "state": "new"}])
    run.sources = {second: load_dataset(tmp_path, second)[0]}
    assert run.evaluate(tmp_path, "", True)["status"] == "incomplete"


@pytest.mark.parametrize("metric", [
    {"metric": "sum"},
    {"metric": "ratio", "value_column": "net"},
    {"metric": "count", "field_paths": "not-json"},
    {"metric": "count", "from_date": "not-a-date"},
])
def test_reject_semantically_invalid_contract(metric):
    from jiuwenswarm.genesis_workbench.verification import TaskContract

    source = dict(app_id="erp", tab_id="tab_" + "a"*32, url="https://erp.test/list",
                  grain="invoice", key_path="id", scope_digest="b"*64, scope_values={})
    with pytest.raises(WorkbenchError):
        TaskContract.parse({"version": 2, "sources": [source], "metrics": [metric]})


def test_original_requirements_survive_partial_observation(tmp_path):
    from jiuwenswarm.genesis_workbench.verification import TurnEvidence
    from jiuwenswarm.genesis_workbench.task_planning import TaskIntent

    query = "按部门和状态分别统计，再计算总金额"
    intent = TaskIntent.parse(query, {
        "route": "data", "goals": [
            {"quote": "按部门", "kind": "metric", "metric": {"metric": "count", "group_column": "dept"}},
            {"quote": "和状态分别统计", "kind": "metric", "metric": {"metric": "count", "group_column": "status"}},
            {"quote": "再计算总金额", "kind": "metric", "metric": {"metric": "sum", "value_column": "amount", "unit_column": "unit"}},
        ],
    })
    key = _save(tmp_path, [dict(id=i, dept="A", status="open", amount=i, unit="CNY") for i in (1,2,3)])
    result = analysis.analyze_dataset(tmp_path, key, "Dept", metric="count", group_column="dept")
    evidence = TurnEvidence(sources={key: load_dataset(tmp_path, key)[0]}, results={result["dataset_id"]: result},
                            intent=intent)
    receipt = evidence.evaluate(tmp_path, query, True)
    assert not receipt["candidate"] and receipt["status"] == "incomplete"
    assert receipt["missing"] == ["goal:2", "goal:3"]


def test_allocate_percentages_largest_remainder_exact_100_across_precisions():
    from decimal import Decimal
    from jiuwenswarm.genesis_workbench.measurement import (
        allocate_percentages,
        format_percent,
        normalize_percent_decimals,
        total_percent_label,
    )

    # Real 399-record distributions from Workbench proofApply screen
    dept_2 = allocate_percentages([392, 5, 1, 1], decimals=2, tie_keys=["行政审批局", "上犹县", "民政局", "自然资源局"])
    assert [format_percent(v, 2) for v in dept_2] == ["98.25%", "1.25%", "0.25%", "0.25%"]
    assert sum(dept_2, Decimal(0)) == Decimal("100.00")

    dept_4 = allocate_percentages([392, 5, 1, 1], decimals=4, tie_keys=["行政审批局", "上犹县", "民政局", "自然资源局"])
    assert sum(dept_4, Decimal(0)) == Decimal("100.0000")
    assert all(len(format_percent(v, 4).split(".")[1]) == 5 for v in dept_4)  # 4 digits + '%'

    status_2 = allocate_percentages([165, 154, 61, 15, 3, 1], decimals=2)
    assert [format_percent(v, 2) for v in status_2] == ["41.35%", "38.60%", "15.29%", "3.76%", "0.75%", "0.25%"]
    assert sum(status_2, Decimal(0)) == Decimal("100.00")

    status_4 = allocate_percentages([165, 154, 61, 15, 3, 1], decimals=4)
    assert sum(status_4, Decimal(0)) == Decimal("100.0000")

    # Equal 3-way split & zero-value invariance across precisions 0, 1, 2, 4, 6
    for prec in (0, 1, 2, 4, 6):
        three = allocate_percentages([1, 1, 1], decimals=prec)
        assert sum(three, Decimal(0)) == Decimal("100")
        with_zero = allocate_percentages([1, 1, 1, 0], decimals=prec)
        assert with_zero[-1] == Decimal(0)
        assert sum(with_zero, Decimal(0)) == Decimal("100")
        assert total_percent_label(prec) == (f"100.{'0' * prec}%" if prec else "100%")

    # Huge decimals > 2^53 stay exact
    huge = allocate_percentages(["9007199254740993.03", "0.2"], decimals=2)
    assert sum(huge, Decimal(0)) == Decimal("100.00")

    # Negative / empty / all-zero inputs return empty list (never fabricate 100%)
    assert allocate_percentages([]) == []
    assert allocate_percentages([0, 0]) == []
    assert allocate_percentages([10, -2]) == []

    # Invalid precision rejected
    for bad in (-1, 7, True, "2"):
        with pytest.raises(WorkbenchError) as exc:
            normalize_percent_decimals(bad)
        assert exc.value.code == "INVALID_PERCENT_DECIMALS"


def test_analyze_dataset_percent_decimals_and_evidence_shares_end_to_end(tmp_path):
    from decimal import Decimal
    from jiuwenswarm.genesis_workbench.verification import TaskContract, TurnEvidence

    counts = [("已回执(2)", 165), ("已重新申请(5)", 154), ("已驳回(3)", 61), ("已超时(4)", 15), ("待提交(0)", 3), ("申请待审核(7)", 1)]
    records = []
    idx = 0
    for label, n in counts:
        for _ in range(n):
            idx += 1
            records.append({"id": f"r{idx}", "status": label, "amount": "10.00", "unit": "CNY"})
    source = _save(tmp_path, records)
    source_meta = load_dataset(tmp_path, source)[0]

    # 1. Default precision (2 decimals, percent_decimals omitted from definition for replay compatibility)
    default_res = analysis.analyze_dataset(tmp_path, source, "Status default", metric="count", group_column="status")
    assert "percent_decimals" not in default_res["derivation"]["definition"]
    default_meta, default_rows = load_dataset(tmp_path, default_res["dataset_id"])
    assert sum(Decimal(str(r["percent"])) for r in default_rows) == Decimal("100.00")
    assert analysis.read_calculation(tmp_path, default_meta, default_rows) == default_meta["derivation"]

    ev_default = TurnEvidence(sources={source: source_meta}, results={default_res["dataset_id"]: default_res})
    receipt_default = ev_default.evaluate(tmp_path, "", True)
    fact_default = receipt_default["facts"][0]
    assert "percent_decimals" not in fact_default
    assert sorted(fact_default["shares"], key=lambda s: Decimal(s[:-1]), reverse=True) == [
        "41.35%", "38.60%", "15.29%", "3.76%", "0.75%", "0.25%",
    ]
    assert all(set(item.keys()) == {"period", "label", "value"} for item in fact_default["breakdown"]["items"])

    # 2. Explicit 4 decimals end-to-end (definition, replay, TurnEvidence shares, TaskContract verification, chart top_n folding)
    res_4 = analysis.analyze_dataset(
        tmp_path, source, "Status 4dp", metric="count", group_column="status", percent_decimals=4,
    )
    assert res_4["derivation"]["definition"]["percent_decimals"] == 4
    meta_4, rows_4 = load_dataset(tmp_path, res_4["dataset_id"])
    assert sum(Decimal(str(r["percent"])) for r in rows_4) == Decimal("100.0000")
    assert analysis.read_calculation(tmp_path, meta_4, rows_4) == meta_4["derivation"]

    ev_4 = TurnEvidence(sources={source: source_meta}, results={res_4["dataset_id"]: res_4})
    candidate_4 = ev_4.evaluate(tmp_path, "", True)["candidate"]
    assert candidate_4["metrics"][0]["percent_decimals"] == 4
    ev_4.contract = TaskContract.parse(candidate_4)
    verified_4 = ev_4.evaluate(tmp_path, "", True)
    assert verified_4["status"] == "verified"
    fact_4 = verified_4["facts"][0]
    assert fact_4["percent_decimals"] == 4
    assert sum(Decimal(s[:-1]) for s in fact_4["shares"]) == Decimal("100.0000")
    assert all(len(s.split(".")[1]) == 5 for s in fact_4["shares"])

    chart_4 = analysis.build_chart_spec(tmp_path, res_4["dataset_id"], top_n=3)
    assert chart_4["percentDecimals"] == 4
    assert len(chart_4["categories"]) == 3  # top 2 + 其他
    assert chart_4["categories"][-1]["label"] == "其他"
    assert sum(Decimal(str(c["percent"])) for c in chart_4["categories"]) == Decimal("100.0000")

    # 3. Explicit 0 decimals (integer percentages)
    res_0 = analysis.analyze_dataset(
        tmp_path, source, "Status 0dp", metric="count", group_column="status", percent_decimals=0,
    )
    _, rows_0 = load_dataset(tmp_path, res_0["dataset_id"])
    assert sum(Decimal(str(r["percent"])) for r in rows_0) == Decimal("100")
    ev_0 = TurnEvidence(sources={source: source_meta}, results={res_0["dataset_id"]: res_0})
    fact_0 = ev_0.evaluate(tmp_path, "", True)["facts"][0]
    assert fact_0["percent_decimals"] == 0
    assert all("." not in s and s.endswith("%") for s in fact_0["shares"])
    assert sum(Decimal(s[:-1]) for s in fact_0["shares"]) == Decimal("100")

    # 4. Non-additive (avg) and negative sums do NOT get percentages or shares
    avg_res = analysis.analyze_dataset(
        tmp_path, source, "Avg amount", metric="avg", value_column="amount", unit_column="unit", group_column="status",
    )
    _, avg_rows = load_dataset(tmp_path, avg_res["dataset_id"])
    assert all("percent" not in r for r in avg_rows)
    ev_avg = TurnEvidence(sources={source: source_meta}, results={avg_res["dataset_id"]: avg_res})
    assert "shares" not in ev_avg.evaluate(tmp_path, "", True)["facts"][0]

    neg_src = _save(tmp_path, [
        {"id": "1", "dept": "A", "amount": "10", "unit": "CNY"},
        {"id": "2", "dept": "B", "amount": "-3", "unit": "CNY"},
    ])
    neg_res = analysis.analyze_dataset(
        tmp_path, neg_src, "Net sum", metric="sum", value_column="amount", unit_column="unit", group_column="dept",
    )
    _, neg_rows = load_dataset(tmp_path, neg_res["dataset_id"])
    assert all("percent" not in r for r in neg_rows)

    # 5. Grouped ratio renders horizontal_bar without percentages; undefined (0/0) cleanly raises CHART_VALUES_REQUIRE_TABLE
    ratio_src = _save(tmp_path, [
        {"id": "1", "dept": "A", "n": "1", "d": "2", "unit": "pcs"},
        {"id": "2", "dept": "B", "n": "3", "d": "4", "unit": "pcs"},
    ])
    ratio_res = analysis.analyze_dataset(
        tmp_path, ratio_src, "Dept ratio", metric="ratio", value_column="n", denominator_column="d", unit_column="unit", group_column="dept",
    )
    ratio_chart = analysis.build_chart_spec(tmp_path, ratio_res["dataset_id"])
    assert ratio_chart["chartType"] == "horizontal_bar"
    assert all("percent" not in c for c in ratio_chart["categories"])
    undef_ratio_src = _save(tmp_path, [
        {"id": "1", "dept": "A", "n": "1", "d": "2", "unit": "pcs"},
        {"id": "2", "dept": "B", "n": "0", "d": "0", "unit": "pcs"},
    ])
    undef_ratio_res = analysis.analyze_dataset(
        tmp_path, undef_ratio_src, "Dept ratio undef", metric="ratio", value_column="n", denominator_column="d", unit_column="unit", group_column="dept",
    )
    with pytest.raises(WorkbenchError) as ratio_exc:
        analysis.build_chart_spec(tmp_path, undef_ratio_res["dataset_id"])
    assert ratio_exc.value.code == "CHART_VALUES_REQUIRE_TABLE"


def test_allocate_percentages_mathematical_invariants_and_adversarial_stress(tmp_path):
    """Verify conservation, quota (<1 ulp), monotonicity, zero invariance, permutation invariance, and hostile inputs."""
    from decimal import Decimal
    from fractions import Fraction
    import random
    from jiuwenswarm.genesis_workbench.measurement import allocate_percentages, format_percent

    rng = random.Random(20261228)

    adversarial_cases: list[list[Any]] = [
        [392, 5, 1, 1],
        [165, 154, 61, 15, 3, 1],
        [Decimal("0.1"), Decimal("0.2")],
        [Decimal("0.1"), Decimal("0.2"), Decimal("0.3"), Decimal("0.7")],
        [Decimal("0.1")] * 10,
        [Decimal("0.7")] * 5,
        [10**18, 1, 1, 0],
        ["9007199254740993.03", "9007199254740992.01", "0.2"],
        [10**32, 10**32, 10**32],
        [0, 0, 1, 0],
        *([1] * k for k in (1, 2, 3, 6, 7, 11, 13, 17, 29, 37)),
    ]
    # Add 250 randomized integer & decimal distributions
    for _ in range(150):
        n = rng.randint(1, 25)
        vec = [0 if rng.random() < 0.15 else rng.randint(1, 10_000) for _ in range(n)]
        if sum(vec) > 0:
            adversarial_cases.append(vec)
    for _ in range(100):
        n = rng.randint(2, 15)
        vec = [Decimal(rng.randint(0, 50_000)) / Decimal(10 ** rng.randint(0, 6)) for _ in range(n)]
        if sum(vec) > 0:
            adversarial_cases.append(vec)

    for case in adversarial_cases:
        fracs = [Fraction(Decimal(str(v))) for v in case]
        total = sum(fracs, Fraction(0))
        labels = [f"G{i:03d}" for i in range(len(case))]
        for prec in (0, 1, 2, 3, 4, 6):
            alloc = allocate_percentages(case, decimals=prec, tie_keys=labels)
            assert len(alloc) == len(case)
            # 1. Exact conservation: sum == 100
            assert sum(alloc, Decimal(0)) == Decimal(100)
            # 2. Quota property: |alloc - exact| < 10^-prec
            ulp = Fraction(1, 10**prec)
            for frac, pct in zip(fracs, alloc):
                exact = (frac * 100) / total
                assert abs(Fraction(pct) - exact) < ulp
                # 3. Zero invariance
                if frac == 0:
                    assert pct == Decimal(0)
            # 4. Monotonicity: x_i >= x_j => alloc_i >= alloc_j
            for i in range(len(case)):
                for j in range(len(case)):
                    if fracs[i] > fracs[j]:
                        assert alloc[i] >= alloc[j]
            # 5. Formatting has exact decimal places & never produces -0
            for pct in alloc:
                txt = format_percent(pct, prec)
                assert txt.endswith("%") and not txt.startswith("-")
                if prec == 0:
                    assert "." not in txt
                else:
                    assert len(txt[:-1].split(".")[1]) == prec

        # 6. Permutation invariance (order independence when tie_keys are provided)
        base_map = dict(zip(labels, allocate_percentages(case, decimals=4, tie_keys=labels)))
        order = list(range(len(case)))
        rng.shuffle(order)
        shuf_vals = [case[i] for i in order]
        shuf_labels = [labels[i] for i in order]
        shuf_map = dict(zip(shuf_labels, allocate_percentages(shuf_vals, decimals=4, tie_keys=shuf_labels)))
        assert shuf_map == base_map

    # 7. Hostile inputs to format_percent never crash and never produce -0.00%
    assert format_percent(Decimal("NaN"), 2) == ""
    assert format_percent(Decimal("Infinity"), 2) == ""
    assert format_percent(Decimal("-Infinity"), 2) == ""
    assert format_percent(Decimal("-0.0001"), 2) == "0.00%"
    assert format_percent(Decimal("-0.0"), 4) == "0.0000%"
    assert format_percent(Decimal("1e50"), 2).endswith(".00%")

    # 8. Huge sum > 10^30 (exceeds as_decimal adjusted() <= 30) still allocates exact 50.00% / 50.00% in analyze_dataset
    huge_rows = []
    for i in range(20):
        huge_rows.append({"id": f"a{i}", "grp": "A", "amt": "1000000000000000000000000000000", "u": "CNY"})
        huge_rows.append({"id": f"b{i}", "grp": "B", "amt": "1000000000000000000000000000000", "u": "CNY"})
    huge_src = _save(tmp_path, huge_rows)
    huge_res = analysis.analyze_dataset(
        tmp_path, huge_src, "Huge sum", metric="sum", value_column="amt", unit_column="u", group_column="grp",
    )
    _, huge_out = load_dataset(tmp_path, huge_res["dataset_id"])
    assert [r["percent"] for r in huge_out] == [50.0, 50.0]
