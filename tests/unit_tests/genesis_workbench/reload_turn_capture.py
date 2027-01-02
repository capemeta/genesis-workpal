"""A one-turn, current-list-only consumer for the synthetic reload experiment."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import re

from jiuwenswarm.genesis_workbench.datasets import save_dataset
from jiuwenswarm.genesis_workbench.task_execution import collect_browser_source, validate_sources
from jiuwenswarm.genesis_workbench.task_planning import BrowserRead, Goal, TaskIntent

from .reload_stdio_probe import Observation, Success, _Attempt, _require

CAPTURE = "workbench_capture_api_dataset"


@dataclass(frozen=True)
class Snapshot:
    binding: tuple[str, str, str, str, str]
    records: str
    coverage: dict


@dataclass
class CurrentList:
    origin: str
    tab: str
    app: str
    delivered: str | None = None

    @property
    def url(self) -> str:
        return self.origin + "/list"

    @staticmethod
    def discover(capabilities) -> None:
        schemas = [tool.inputSchema for tool in capabilities.tools if tool.name == CAPTURE]
        _require(len(schemas) == 1)
        fields = {
            "operation_id": {"type": "string"}, "protocol": {"type": "integer", "const": 1},
            "observation_id": {"type": "string"}, "nav_start_seq": {"type": "integer"},
            "budget_ms": {"type": "integer"},
        }
        schema = schemas[0]
        _require(schema["additionalProperties"] is False and schema["type"] == "object")
        _require(set(schema["required"]) == fields.keys() and schema["properties"] == fields)
        _require(type(schema["properties"]["protocol"]["const"]) is int)

    async def stage(self, attempt: _Attempt, result: Success, before: Observation) -> Snapshot | None:
        _require(result.new_list_apis <= 1)
        if not result.new_list_apis:
            return None
        data = await attempt._call(CAPTURE, {
            "observation_id": result.observation_id, "nav_start_seq": result.nav_start_seq,
        })
        _require(data.keys() == {"observation_id", "req_id", "nav_start_seq", "document_generation",
                                 "query_generation", "scope", "snapshot"})
        _require(data["observation_id"] == result.observation_id)
        for field, value in (("nav_start_seq", result.nav_start_seq), ("document_generation", result.document_generation),
                             ("query_generation", before.queryGeneration + 1)):
            _require(type(data[field]) is int and data[field] == value)
        _require(data["scope"] == sha256(b"[]").hexdigest()[:32])
        req_id = data["req_id"]
        _require(bool(re.fullmatch(r"cdp-api-[1-9][0-9]*", req_id)) and int(req_id[8:]) >= result.nav_start_seq)
        snapshot = data["snapshot"]
        _require(snapshot.keys() == {"ok", "records", "columns", "source_url", "pages_fetched", "total_count",
                                     "items_path", "coverage"})
        _require(len(json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode()) <= 1024 * 1024)
        _require(snapshot["ok"] is True and snapshot["source_url"] == self.origin + "/rows")
        _require(snapshot["items_path"] == "items" and type(snapshot["pages_fetched"]) is int and snapshot["pages_fetched"] == 1)
        rows = snapshot["records"]
        _require(isinstance(rows, list) and len(rows) <= 1000)
        _require(all(row.keys() == {"id", "label"} and type(row["id"]) is int and isinstance(row["label"], str)
                     for row in rows))
        coverage = snapshot["coverage"]
        _require(coverage.keys() == {"status", "reason", "channel", "captured_pages", "captured_rows", "expected_rows"})
        _require(coverage["status"] == "unknown" and type(coverage["captured_pages"]) is int and coverage["captured_pages"] == 1)
        _require(coverage["channel"] == "api_capture" and coverage["reason"] == "FULL_SCOPE_UNVERIFIED")
        for count in [snapshot["total_count"], coverage["captured_rows"], coverage["expected_rows"]]:
            _require(type(count) is int and count == len(rows))
        return Snapshot(
            (attempt.turn.turn_id, attempt.operation, attempt.tab, result.observation_id, req_id),
            json.dumps(rows, ensure_ascii=False, allow_nan=False), coverage,
        )

    async def deliver(self, attempt: _Attempt, staged: Snapshot, receipt: Success) -> None:
        """Consume offline once under the execution lease, outside the browser lock."""
        collector = attempt.turn.collector
        turn, operation, tab, observation, req_id = staged.binding
        _require((turn, operation, tab) == (collector.turn_id, attempt.operation, self.tab))
        _require(collector.read_target_tabs.get(tab) == self.app and self.origin in collector.allowed_origins)
        _require(self.delivered is None and observation == receipt.observation_id)
        source = BrowserRead(kind="api", tab_id=tab, all_pages=False, req_id=req_id, items_path="items")
        intent = TaskIntent(route="data", goals=[Goal(kind="detail", quote="当前列表")], sources=[source])
        catalog = [{"tab_id": tab, "reqId": req_id, "itemsPath": "items"}]
        validate_sources(intent, collector, [], catalog)

        async def consume(name: str, *, dataset_name: str, req_id: str, tab_id: str, items_path: str,
                          fetch_all_pages: bool, page_param, record_key, scope_filters, max_records,
                          max_pages, retry_dataset_id, observed_page_ids, source_app_name, source_menu_path) -> dict:
            _require(name == CAPTURE and (tab_id, req_id, items_path) == (tab, staged.binding[-1], "items"))
            _require(fetch_all_pages is False and all(value is None for value in (
                page_param, record_key, scope_filters, max_records, max_pages, retry_dataset_id, observed_page_ids,
            )))
            _require(self.delivered is None)
            meta, _, _ = save_dataset(
                collector.session_dir, staged.records, name=dataset_name, source_kind="api_capture",
                source_tab_id=tab, source_app_id=self.app, source_url=self.origin + "/rows", pages_fetched=1,
                coverage=staged.coverage,
            )
            collector.evidence.intent = intent
            collector.emit_collection(meta)
            self.delivered = meta["dataset_id"]
            return meta

        await collect_browser_source(source, collector, catalog, run_tool=consume)
