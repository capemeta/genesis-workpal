"""Host-registered snapshot readers for Workbench. Unregistered MCP tools remain preview-only."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any

from .batch_store import BatchWriter, budget, check_cancel, desktop_job, encode, publication_guard
from .datasets import FieldCoverage, is_masked, sensitive_field, verified_scope_pairs
from .errors import WorkbenchError
from .task_planning import McpRead, TaskIntent, _unique, digest
from .verification import TaskContract


PAGE_ROWS = 10_000
PAGE_BYTES = 4 * 1024 * 1024
_PAGE_KEYS = frozenset({
    "protocol", "ok", "snapshot", "offset", "total", "scope", "items", "done", "next_cursor",
    "records_sha256", "truncated",
})
_HASH = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:[.][0-9]+)?")


def _invalid(reason: str = "schema") -> None:
    raise WorkbenchError(409, "MCP_SNAPSHOT_INVALID", reason)


def _value_matches(value: Any, kind: str) -> bool:
    if kind == "integer":
        return type(value) is int and abs(value) <= 2**53 - 1
    if kind == "boolean":
        return type(value) is bool
    if kind == "decimal":
        return isinstance(value, str) and len(value) <= 100 and bool(_DECIMAL.fullmatch(value))
    return isinstance(value, str) and not is_masked(value)


@dataclass(frozen=True)
class SnapshotAdapter:
    """A local grant for one exact connector, card, row schema and cursor protocol."""

    app_id: str
    agent_id: str
    server: str
    tool: str
    provider_digest: str
    tool_digest: str
    fields: tuple[tuple[str, str], ...]
    key: str
    grain: str
    scope_fields: tuple[str, ...]
    units: tuple[tuple[str, str], ...] = ()
    measures: tuple[tuple[str, str], ...] = ()
    scope_columns: tuple[tuple[str, str], ...] = ()
    max_pages: int = 1000

    def __post_init__(self) -> None:
        fields = dict(self.fields)
        if (not self.app_id or not self.agent_id or not _NAME.fullmatch(self.server)
                or not _NAME.fullmatch(self.tool) or not _NAME.fullmatch(self.grain)
                or not _HASH.fullmatch(self.provider_digest) or not _HASH.fullmatch(self.tool_digest)
                or type(self.max_pages) is not int or not 1 <= self.max_pages <= 2000
                or not 1 <= len(fields) == len(self.fields) <= 40
                or fields.get(self.key) not in {"integer", "string"}
                or set(fields.values()) - {"integer", "decimal", "string", "boolean"}
                or len(set(self.scope_fields)) != len(self.scope_fields) or "cursor" in self.scope_fields
                or len(dict(self.scope_columns)) != len(self.scope_columns)
                or set(dict(self.scope_columns)) - set(self.scope_fields)
                or any(self.scope_column(k) not in fields for k in self.scope_fields)
                or len(dict(self.measures)) != len(self.measures)
                or any(fields.get(k) not in {"decimal", "integer"} or v not in dict(self.units) for k, v in self.measures)
                or len(dict(self.units)) != len(self.units)
                or any(fields.get(k) != "string" or not v.strip() or v.strip() != v for k, v in self.units)
                or any(not v or len(v) > 80 or "." in v or sensitive_field(v) for v in (*fields, *self.scope_fields))):
            raise ValueError("Invalid snapshot reader definition")

    def scope_column(self, argument: str) -> str:
        return dict(self.scope_columns).get(argument, argument)

    @property
    def revision(self) -> str:
        return digest(asdict(self))

    def contract(self, intent: TaskIntent, tab: str) -> TaskContract:
        """Pin explicit scope and measure units before the user confirms the first query."""
        source = intent.sources[0]
        if (not isinstance(source, McpRead) or source.server != self.server or source.tool != self.tool
                or source.path != ["items"] or set(source.arguments) != set(self.scope_fields)
                or len(intent.sources) != 1 or not intent.full_scope or not intent.metrics or intent.comparisons
                or intent.kinds - {"metric", "chart", "docx", "xlsx"}):
            raise ValueError("Unsupported snapshot request")
        fields, units, measures = dict(self.fields), dict(self.units), dict(self.measures)
        if any(not _value_matches(v, fields[self.scope_column(k)]) for k, v in source.arguments.items()):
            raise ValueError("Scope does not match its declared column")
        metrics = []
        for metric in intent.metrics:
            if any(name and name not in fields for name in (
                metric.value_column, metric.group_column, metric.date_column, metric.denominator_column, metric.unit_column,
            )):
                raise ValueError("Unknown measure field")
            item = metric.model_dump(exclude_none=True)
            if metric.metric != "count" or metric.unit_column:
                if metric.unit_column not in units or any(
                    name and measures.get(name) != metric.unit_column
                    for name in (metric.value_column, metric.denominator_column)
                ):
                    raise ValueError("Missing measure unit or numeric field")
                unit = units[metric.unit_column]
                item.update(input_unit=unit, measure_unit="%" if metric.metric == "ratio" else unit)
            metrics.append(item)
        scope = {k: v if isinstance(v, str) else json.dumps(v) for k, v in source.arguments.items()}
        pairs = verified_scope_pairs(scope)
        if pairs is None:
            raise ValueError("Scope cannot be safely recorded")
        origin = "mcp://" + self.server
        path = "/" + self.tool + "/" + digest([self.revision, source.arguments])
        binding = {
            "app_id": self.app_id, "tab_id": tab, "url": origin + path, "key_path": self.key, "grain": self.grain,
            "scope_values": scope, "scope_digest": sha256(encode([origin, path, "items", pairs])).hexdigest(),
        }
        return TaskContract.parse({
            "version": 2, "sources": [binding], "metrics": metrics,
            "formats": sorted(intent.kinds & {"docx", "xlsx"}), "charts": "chart" in intent.kinds,
        })

    def ordered_row(self, row: dict) -> dict:
        if (not isinstance(row, dict) or len(row) != len(self.fields)
                or any(not _value_matches(row.get(k), kind) for k, kind in self.fields)
                or any(row[k] != unit for k, unit in self.units)):
            _invalid()
        return {k: row[k] for k, _ in self.fields}


def native_number(text: str) -> float:
    """Compare the SDK's numeric representation without rounding the original input."""
    value = float(text)
    if Decimal(text) != Decimal(str(value)):
        raise ValueError("MCP numeric precision changed")
    return value


def parse_response(raw: Any, *, strict: bool = False, numeric: Callable[[str], Any] = str) -> Any:
    if not isinstance(raw, str):
        raise ValueError("Expected one JSON response")
    if len(raw) > PAGE_BYTES or len(raw.encode()) > PAGE_BYTES:
        raise WorkbenchError(413, "MCP_RESPONSE_LIMIT", "MCP page exceeds byte limit")

    def reject_constant(_: str) -> None:
        raise ValueError("Unsupported MCP number")

    return json.loads(raw, object_pairs_hook=_unique, parse_float=reject_constant if strict else numeric, parse_constant=reject_constant)


@desktop_job
def _collect(
    directory: Path, adapter: SnapshotAdapter, source: McpRead, plan: TaskContract,
    fetch: Callable[[str | None], str],
) -> dict:
    binding = plan.sources[0]
    seen = set()
    cursor = None
    identity = None
    counts = []
    fields = FieldCoverage()
    keys = sha256(b"[")
    with BatchWriter(directory) as writer:
        for index in range(adapter.max_pages):
            check_cancel()
            raw = fetch(cursor)
            check_cancel()
            page = parse_response(raw, strict=True)
            if (not isinstance(page, dict) or page.keys() != _PAGE_KEYS or page["protocol"] != "workpal.snapshot.v1"
                    or page["ok"] is not True or page["truncated"] is not False
                    or type(page["done"]) is not bool or not isinstance(page["items"], list)
                    or not page["items"]
                    or type(page["offset"]) is not int or page["offset"] != writer.count
                    or type(page["total"]) is not int or page["total"] <= 0
                    or not isinstance(page["snapshot"], str) or not 0 < len(page["snapshot"]) <= 256
                    or page["snapshot"].strip() != page["snapshot"]
                    or not isinstance(page["records_sha256"], str) or not _HASH.fullmatch(page["records_sha256"])):
                _invalid()
            page_size = len(page["items"])
            capacity = writer.count + page_size + (adapter.max_pages - index - 1) * PAGE_ROWS
            if page_size > PAGE_ROWS or page["total"] > min(budget().rows, capacity):
                _invalid("limit")
            current = (page["snapshot"], page["total"], page["records_sha256"])
            if (identity is not None and identity != current) or digest(page["scope"]) != digest(source.arguments):
                _invalid("changed")
            identity = current
            for raw_row in page["items"]:
                row = adapter.ordered_row(raw_row)
                if any(row[adapter.scope_column(k)] != v for k, v in source.arguments.items()):
                    _invalid("changed")
                key = row[adapter.key]
                if writer.count:
                    keys.update(b",")
                keys.update(encode(key))
                fields.observe(row)
                writer.add(row)
            counts.append(len(page["items"]))
            cursor = page["next_cursor"]
            if writer.count > page["total"] or page["done"] != (writer.count == page["total"]):
                _invalid("changed")
            if page["done"]:
                if cursor is not None:
                    _invalid()
                break
            if not isinstance(cursor, str) or not 0 < len(cursor) <= 512 or not cursor.strip() or cursor in seen:
                _invalid()
            seen.add(cursor)
        else:
            _invalid("limit")
        writer.flush()
        checksum = writer.digest.copy()
        checksum.update(b"]")
        if checksum.hexdigest() != page["records_sha256"]:
            _invalid("changed")
        keys.update(b"]")
        proof = {
            "protocol": "snapshot_v1", "scope_digest": binding.scope_digest, "scope_fields": list(binding.scope_values),
            "scope_values": binding.scope_values, "items_path": "items", "key_path": adapter.key,
            "snapshot_digest": digest(identity), "grain": adapter.grain, "key_digest": keys.hexdigest(),
            "page_rows": counts, "received_rows": writer.count, "terminated": True,
        }
        coverage = {
            "status": "complete", "channel": "mcp_snapshot", "captured_pages": len(counts),
            "captured_rows": writer.count, "expected_rows": writer.count, "distinct_keys": writer.count,
            "missing_keys": 0, "duplicate_keys": 0,
        }
        return writer.finish(
            adapter.server + " / " + adapter.tool, "mcp_snapshot", source_app_id=adapter.app_id,
            source_url=binding.url, pages_fetched=len(counts), provenance={
                "coverage": coverage, "collection": proof, "source_tab_id": binding.tab_id,
                "field_coverage": fields.summary(), "schema_digest": fields.schema_digest(),
            },
        )


async def collect_snapshot(
    directory: Path, adapter: SnapshotAdapter, source: McpRead, plan: TaskContract,
    read: Callable[[str | None], Awaitable[str]], authorize: Callable[[], Awaitable[None]],
) -> dict:
    """Keep the transport on its owning loop and the bounded writer off that loop."""
    loop = asyncio.get_running_loop()

    active = None

    async def request(cursor: str | None) -> str:
        nonlocal active
        check_cancel()
        active = asyncio.current_task()
        try:
            return await read(cursor)
        finally:
            active = None

    def pull(cursor: str | None) -> str:
        pending = asyncio.run_coroutine_threadsafe(request(cursor), loop)
        try:
            return pending.result(timeout=60)
        except TimeoutError:
            pending.cancel()
            _invalid("interrupted")

    with publication_guard(authorize) as cancelled:
        worker = asyncio.create_task(asyncio.to_thread(_collect, directory, adapter, source, plan, pull))
        try:
            async with asyncio.timeout(900):
                return await asyncio.shield(worker)
        finally:
            cancelled.set()
            if active:
                active.cancel()
            await asyncio.gather(worker, return_exceptions=True)
