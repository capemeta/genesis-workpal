"""Order handoff and exact accounting boundaries."""

import pytest

from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.order_check import compare, normalize, page_contract, workbook


def bind(role="orders"):
    amount = "order_amount" if role == "orders" else "posted_amount"
    fields = [{"alias": a, "extract": "text"} for a in ("order_id", amount, "currency", "as_of", "entity")]
    loop = {
        "body": [{"fields": fields, "id": "extract"}],
        "filter": {"value": {"ref": "period"}, "column_ref": "month", "comparator": "eq"},
    }
    return page_contract(loop, {"period": "2026-12"}, None if role == "orders" else "run_0123456789ab",
                         {"month": {"header": "Business Month"}})


def record(key, amount, role="orders"):
    return {"step_id": "extract", "values_by_alias": {
        "order_id": key, "currency": "CNY", "as_of": "2027-01-01T00:00:00Z", "entity": "HQ",
        bind(role)["amount_field"]: amount,
    }}


@pytest.mark.parametrize("amount", ["1.005", "1e2", "1,000", "NaN", "1.", "01.01", "１２", 0.1, None, "1" * 19])
def test_invalid_money_is_never_rounded(amount):
    with pytest.raises(WorkbenchError) as failure:
        normalize([record("001", amount)], bind(), "a")
    assert failure.value.code == "ORDER_CHECK_AMOUNT"


@pytest.mark.parametrize(("column", "value", "reason"), [
    ("currency", "USD", "CURRENCY"), ("as_of", "2026-02-30T00:00:00Z", "SCOPE"),
    ("as_of", "2026-12-31T23:59:59+00:00", "SCOPE"), ("entity", "other", "SCOPE"),
    ("order_id", "001", "DUPLICATE"), ("order_id", "1*2", "KEY"), ("order_id", "", "KEY"),
])
def test_mixed_sources_and_invalid_keys_are_refused(column, value, reason):
    other = record("002", "12")
    other["values_by_alias"][column] = value
    with pytest.raises(WorkbenchError) as failure:
        normalize([record("001", "12"), other], bind(), "a")
    assert failure.value.code == "ORDER_CHECK_" + reason


def test_zero_net_preserves_differences_and_signed_amounts(tmp_path):
    a = normalize([record("001", "-0.10"), record("1", "0.10")], bind(), "a")
    b = normalize([record("001", "-0.20", "finance"), record("1", "0.20", "finance")], bind("finance"), "b")
    summary, lines = compare(tmp_path, a, b)
    assert summary["net"] == "0.00" and summary["different"] == 2
    assert [line[-1] for line in lines] == ["0.10", "-0.10"]
    from io import BytesIO

    from openpyxl import load_workbook

    book = load_workbook(BytesIO(workbook(summary, lines, [])), read_only=True)
    try:
        assert list(book["Orders-Finance"].values)[2][-1] == "-0.10"
    finally:
        book.close()
    with pytest.raises(WorkbenchError):
        compare(tmp_path, b, a)
    with pytest.raises(WorkbenchError):
        compare(tmp_path, a, a)
