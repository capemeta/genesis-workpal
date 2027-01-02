"""Typed handoff from two verified page reads into one local order check."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .errors import WorkbenchError
from .task_planning import digest


def require(ok: Any, code: str = "ORDER_CHECK_SOURCE_CHANGED") -> None:
    if not ok:
        raise WorkbenchError(409, code, "Recheck the authorized order and finance reads")


def _cents(text: str) -> int:
    require(isinstance(text, str) and re.fullmatch(r"-?(0|[1-9][0-9]{0,17})(?:\.[0-9]{1,2})?", text),
            "ORDER_CHECK_AMOUNT")
    whole, _, part = text.lstrip("-").partition(".")
    return (-1 if text.startswith("-") else 1) * (int(whole) * 100 + int(part.ljust(2, "0")))


def money(value: int) -> str:
    return f"{'-' if value < 0 else ''}{abs(value) // 100}.{abs(value) % 100:02d}"


def projection_role(loop: dict) -> str | None:
    fields = loop["body"][0]["fields"]
    aliases = {item["alias"] for item in fields}
    common = {"order_id", "currency", "as_of", "entity"}
    if len(fields) != 5 or any(item.get("extract") != "text" for item in fields):
        return None
    if aliases == common | {"order_amount"}:
        return "orders"
    if aliases == common | {"posted_amount"}:
        return "finance"
    return None


def page_contract(loop: dict, inputs: dict, order_ref: str | None, columns: dict) -> dict | None:
    """Recognize only the explicit projection, including the filter position."""
    role = projection_role(loop)
    if not role and not order_ref:
        return None
    condition = loop["filter"]
    ref = condition["value"]["ref"]
    month = inputs.get(ref)
    require(
        role
        and condition["comparator"] == "eq" and set(inputs) == {ref}
        and columns[condition["column_ref"]].get("header") in {"业务月", "业务月份", "Business Month"}
        and bool(order_ref) == (role == "finance")
        and isinstance(month, str) and re.fullmatch(r"[1-9][0-9]{3}-(0[1-9]|1[0-2])", month),
        "ORDER_CHECK_MAPPING",
    )
    return {
        "role": role, "month": month, "parameter": ref, "step": loop["body"][0]["id"],
        "amount_field": "order_amount" if role == "orders" else "posted_amount", "order_run": order_ref,
    }


@dataclass(frozen=True)
class Source:
    proof: dict[str, Any]
    rows: dict[str, int]

    @property
    def signature(self) -> str:
        return digest(self.proof)


def read_source(runs, state: dict, role: str) -> Source:
    from .jsonl_integrity import read_extracted_jsonl_strict

    page = state.get("read_page") or {}
    binding = page.get("check") or {}
    require(
        state.get("status") == "completed" and state.get("execution_mode") == "execute"
        and state.get("page_read") is True and page.get("verified") is True
        and page.get("scope") in {"read_next", "read_append"}
        and type(page.get("pages")) is int and 1 <= page["pages"] == page.get("expected_pages") <= 50
        and type(page.get("rows")) is int and 0 < page["rows"] == page.get("expected_rows") <= 5000
        and type(page.get("matched")) is int and 0 <= page["matched"] <= page["rows"]
        and binding.get("role") == role and state.get("inputs_digest") == digest({binding["parameter"]: binding["month"]})
        and state.get("read_export_digest") and state.get("check_seal") == source_seal(state)
    )
    pages = state.get("check_pages")
    require(isinstance(pages, list) and len(pages) == page["pages"] and all(
        isinstance(item, dict) and type(item.get("rows")) is int and item["rows"] > 0
        and isinstance(item.get("digest"), str) and re.fullmatch(r"[a-f0-9]{64}", item["digest"])
        for item in pages
    ) and sum(item["rows"] for item in pages) == page["rows"])
    require(page["matched"], "ORDER_CHECK_EMPTY")
    path = runs._resolve_run_dir(state["run_id"]) / "extracted.jsonl"
    require(path.is_file() and path.stat().st_size <= 16 * 1024 * 1024, "ORDER_CHECK_SIZE")
    result, by_id, records = read_extracted_jsonl_strict(path, require_trailing_lf=True)
    require(result.physical_lines == len(records) == page["matched"] == len(by_id)
            and digest(records) == state["read_export_digest"])
    return normalize(records, binding, state["check_seal"])


def source_seal(state: dict) -> str:
    return digest({k: state.get(k) for k in (
        "run_id", "draft_id", "definition_digest", "revision", "namespace", "read_binding", "source_app",
        "inputs_digest", "tab_id", "expected_origin", "read_completed_at", "read_page", "read_export_digest",
        "page_digest", "output_digest", "order_source", "check_pages",
    )})


def normalize(records: list[dict], binding: dict, seal: str) -> Source:
    rows = {}
    scope = None
    amount = binding["amount_field"]
    for record in records:
        row = record["values_by_alias"]
        require(record["step_id"] == binding["step"] and not record.get("missing")
                and set(row) == {"order_id", amount, "currency", "as_of", "entity"}, "ORDER_CHECK_MAPPING")
        key = row["order_id"]
        require(isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_/-]{0,63}", key), "ORDER_CHECK_KEY")
        require(key not in rows, "ORDER_CHECK_DUPLICATE")
        require(row["currency"] == "CNY", "ORDER_CHECK_CURRENCY")
        instant, entity = row["as_of"], row["entity"]
        require(isinstance(instant, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", instant)
                and isinstance(entity, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", entity), "ORDER_CHECK_SCOPE")
        try:
            dt = datetime.fromisoformat(instant)
        except ValueError as exc:
            raise WorkbenchError(409, "ORDER_CHECK_SCOPE", "Invalid UTC instant") from exc
        require(f"{dt.year:04d}-{dt.month:02d}" >= binding["month"], "ORDER_CHECK_SCOPE")
        current = (binding["month"], instant, entity)
        require(scope is None or current == scope, "ORDER_CHECK_SCOPE")
        scope = current
        rows[key] = _cents(row[amount])
    require(scope, "ORDER_CHECK_EMPTY")
    return Source({"seal": seal, "scope": scope, "role": binding["role"]}, rows)


def compare(directory: Path, orders: Source, finance: Source) -> tuple[dict, list[list[str]]]:
    from .datasets import FieldBindings
    from .reconciliation import _joined

    require(orders.proof["role"] == "orders" and finance.proof["role"] == "finance", "ORDER_CHECK_MAPPING")
    require(orders.proof["scope"] == finance.proof["scope"], "ORDER_CHECK_SCOPE")
    left, right = orders.rows, finance.rows
    summary = dict(matched=0, different=0, left_only=0, right_only=0)
    details = []
    keys = _joined(directory, [{"id": k} for k in left], [{"id": k} for k in right], "id", "id",
                   "one_to_one", [], (FieldBindings(), FieldBindings()))
    for row in keys:
        key, status = row["key"], row["status"]
        require(status in summary, "ORDER_CHECK_KEY")
        a, b = left.get(key), right.get(key)
        delta = ""
        if a is not None and b is not None:
            if a != b:
                status = "different"
            delta = money(a - b)
        summary[status] += 1
        details.append([key, status, money(a) if a is not None else "", money(b) if b is not None else "", delta])
    require(len(details) == len(left.keys() | right.keys()) and summary["matched"] + summary["different"] == len(
        left.keys() & right.keys()
    ))
    total_a, total_b = sum(left.values()), sum(right.values())
    month, instant, entity = orders.proof["scope"]
    return {
        **summary, "order_total": money(total_a), "posted_total": money(total_b),
        "net": money(total_a - total_b), "month": month, "as_of": instant, "entity": entity, "currency": "CNY",
        "input_digests": [orders.signature, finance.signature],
        "detail_digest": digest(details),
    }, details


def workbook(summary: dict, details: list, sources: list[list[str]]) -> bytes:
    from openpyxl import Workbook, load_workbook

    from .automation_safety import _safe_excel_cell

    def cell(value: str) -> str:
        # Signed decimal literals are safe inline text and must round-trip exactly.
        if re.fullmatch(r"-[0-9]+\.[0-9]{2}", value):
            return value
        return _safe_excel_cell(value)

    tables = {
        "Summary": [["metric", "value"], *[[k, str(v)] for k, v in summary.items() if k != "input_digests"]],
        "Orders-Finance": [["order_id", "status", "order_CNY", "posted_CNY", "delta_CNY"], *details],
        "Sources": [["role", "application", "run", "draft", "pages", "rows", "selected", "digest"], *sources],
    }
    out = BytesIO()
    book = Workbook(write_only=True)
    for name, matrix in tables.items():
        sheet = book.create_sheet(name)
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = f"A1:{chr(64 + len(matrix[0]))}{len(matrix)}"
        for col in range(len(matrix[0])):
            sheet.column_dimensions[chr(65 + col)].width = 28
        for row in matrix:
            # Values are deliberately stored as text. A numeric cell would round long amounts.
            sheet.append([cell(v) for v in row])
    book.save(out)
    result = out.getvalue()
    reopened = load_workbook(BytesIO(result), read_only=True)
    try:
        require(reopened.sheetnames == list(tables))
        for name, matrix in tables.items():
            expected = [[cell(v) or None for v in row] for row in matrix]
            require([list(row) for row in reopened[name].values] == expected)
    finally:
        reopened.close()
    return result


def source_info(state: dict, role: str, source: Source) -> list[str]:
    receipt = state["read_page"]
    return [role, state["source_app"], state["run_id"], state["draft_id"], str(receipt["pages"]),
            str(receipt["rows"]), str(receipt["matched"]), source.signature]


def order_context(runs, run_id: str, authorize, finance: dict, month: str) -> dict:
    """Authorize before preview. A handoff identifies a run but confers no authority."""
    state = runs.get_state(run_id)
    authorize(state)
    require(state.get("run_id") == run_id and state.get("source_app") != finance["app_id"],
            "ORDER_CHECK_INDEPENDENCE")
    source = read_source(runs, state, "orders")
    require(source.proof["scope"][0] == month, "ORDER_CHECK_SCOPE")
    age = datetime.now(timezone.utc) - datetime.fromisoformat(state["read_completed_at"])
    require(timedelta(0) <= age <= timedelta(minutes=30), "ORDER_CHECK_EXPIRED")
    return {
        "run_id": run_id, "signature": source.signature, "app": state["source_app"], "seal": state["check_seal"],
        "origin": origin_of(state["expected_origin"]), "entity": source.proof["scope"][2],
        "as_of": source.proof["scope"][1], "count": len(source.rows),
    }


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    require(parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password
            and parts.path in ("", "/") and not parts.query and not parts.fragment, "ORDER_CHECK_INDEPENDENCE")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return f"{parts.scheme}://{parts.hostname}:{port}"


def deliver(runs, finance_id: str, finance_app: str, authorize, expected_digest: str | None) -> dict | bytes:
    """Rebuild from sealed records on every delivery. Nothing is exposed until both leases pass."""
    from contextlib import ExitStack

    right = runs.get_state(finance_id)
    require(right.get("source_app") == finance_app)
    authorize(right)
    bound = right.get("order_source") or {}
    order_id = bound.get("run_id")
    require(isinstance(order_id, str) and re.fullmatch(r"run_[a-f0-9]{12}", order_id) and order_id != finance_id
            and runs._resolve_run_dir(order_id).is_dir())
    with ExitStack() as locks:
        for run_id in sorted([order_id, finance_id]):
            locks.enter_context(runs.claim_workbench_execution(run_id))
        first, second = runs.get_state(order_id), runs.get_state(finance_id)
        require(first["run_id"] == order_id and second["run_id"] == finance_id and second == right)
        authorize(first)
        authorize(second)
        require(first["source_app"] != second["source_app"] and
                origin_of(first["expected_origin"]) != origin_of(second["expected_origin"]), "ORDER_CHECK_INDEPENDENCE")
        orders = read_source(runs, first, "orders")
        finance = read_source(runs, second, "finance")
        require(bound["signature"] == orders.signature and second["read_page"]["check"]["order_run"] == order_id)
        require(first["tab_id"] != second["tab_id"], "ORDER_CHECK_INDEPENDENCE")
        elapsed = datetime.fromisoformat(second["read_completed_at"]) - datetime.fromisoformat(first["read_completed_at"])
        require(timedelta(0) <= elapsed <= timedelta(minutes=30), "ORDER_CHECK_EXPIRED")
        directory = runs._resolve_run_dir(finance_id)
        summary, details = compare(directory, orders, finance)
        sources = [source_info(first, "orders", orders), source_info(second, "finance", finance)]
        summary.update(order_run=order_id, finance_run=finance_id, order_app=first["source_app"],
                       finance_app=second["source_app"], order_count=len(orders.rows), finance_count=len(finance.rows))
        summary["result_digest"] = digest(summary)
        if expected_digest is not None:
            require(summary["result_digest"] == expected_digest)
            output = workbook(summary, details, sources)
        else:
            output = summary
        for original, side in ((first, "orders"), (second, "finance")):
            require(runs.get_state(original["run_id"]) == original)
            authorize(original)
            read_source(runs, original, side)
        return output
