"""Bind one capture, including continuations and publication, to one turn-local observation."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import secrets
from typing import Any

from .errors import WorkbenchError
from .page_observation import (
    CAPTURE, SCHEMA, InvalidObservation, NativeRecord, ObservationArgs, PageReader, TargetObservation, decode,
)


def changed() -> WorkbenchError:
    return WorkbenchError(409, "WORKBENCH_QUERY_SCOPE_CHANGED", "页面或查询条件已变化，请重新查看目标页。")


def select_record(proof: TargetObservation, args: dict) -> NativeRecord:
    rid = args.get("req_id")
    rec = next((item for item in proof.records if item.req_id == rid), None)
    if (not rec or not rec.digest or not rec.usable or args.get("items_path", rec.items) != rec.items
            or (args.get("fetch_all_pages") and (rec.method != "GET" or not rec.paginatable))):
        raise changed()
    if "observed_page_ids" in args:
        rest = args["observed_page_ids"]
        if (not isinstance(rest, list) or not rest or args.get("fetch_all_pages")
                or not any(item.chain == (rid, *rest) and item.req_id in proof.current_ids for item in proof.records)):
            raise changed()
    elif rid not in proof.current_ids:
        raise changed()
    return rec


def project_sequences(collector: Any, tab: str, catalog: list[dict], *, full: bool) -> list[dict]:
    """Expose only complete host-certified chains, within the existing per-tab display budget."""
    proof = collector.source_observations.get(tab)
    if (not full or not proof or collector.exec_mode != "guided_auto"
            or not {"read_api_data", "fetch_paginated"}.issubset(collector.runtime_permissions)):
        return catalog
    result = list(catalog)
    entries = {item["reqId"]: item for item in catalog if item.get("tab_id") == tab}
    records = {r.req_id: r for r in proof.records}
    for tail in proof.records:
        if not tail.chain or tail.req_id not in entries or tail.req_id not in proof.current_ids:
            continue
        head = records[tail.chain[0]]
        if head.req_id in entries or len(entries) >= 20:
            continue
        projected = {
            **entries[tail.req_id], "reqId": head.req_id, "observed_page_ids": list(tail.chain[1:]),
            "seq": int(head.req_id.split("-")[-1]), "startSeq": head.start, "observationOnly": True,
            "paginatable": False, "itemCount": None,
        }
        projected.pop("verifiedEmpty", None)
        entries[head.req_id] = projected
        result.append(projected)
    return result


def match_catalog(proof: TargetObservation, source: Any, item: dict) -> NativeRecord:
    rec = select_record(proof, {
        "req_id": source.req_id, "fetch_all_pages": source.all_pages,
        **({"items_path": source.items_path} if source.items_path else {}),
        **({"observed_page_ids": source.observed_page_ids} if source.observed_page_ids else {}),
    })
    if (item.get("method") != rec.method or item.get("itemsPath") != rec.items or item.get("urlPath") != rec.path
            or item.get("observed_page_ids", []) != source.observed_page_ids
            or item.get("fixedFiltersDigest", rec.fixed) != rec.fixed
            or item.get("queryScopeDigest", rec.digest) != rec.digest
            or item.get("documentGeneration", proof.document) != proof.document
            or item.get("queryGeneration", rec.query) != rec.query or item.get("startSeq", rec.start) != rec.start):
        raise changed()
    return rec


class SourceRead:
    """One immutable read plan per operation. All MCP calls use the caller's exact tab."""

    def __init__(self, collector: Any, tab: str | None) -> None:
        self.reader = PageReader(collector, tab or "")
        self.access = collector.check_runtime_access
        self.proof: TargetObservation | None = getattr(collector, "source_observations", {}).get(tab)
        self.plan: dict | None = None
        self.record: NativeRecord | None = None
        self.stream_id = ""
        self.permissions = {"read_api_data"}

    def check(self) -> None:
        c = self.reader.collector
        self.reader.check()
        if c.check_runtime_access is not self.access:
            raise changed()
        if self.proof:
            present = c.source_observations.get(self.reader.tab)
            if (not present or self.proof.scope != self.reader.scope or present.binding != self.proof.binding
                    or present.document != self.proof.document or present.route != self.proof.route):
                raise changed()
        if self.reader.read and (not self.permissions.issubset(c.runtime_permissions)
                                 or ("fetch_paginated" in self.permissions and c.exec_mode != "guided_auto")):
            raise WorkbenchError(403, "WORKBENCH_REPLAY_NOT_ALLOWED", "当前权限不允许读取该来源。")

    async def _authorize(self) -> None:
        self.check()
        if self.access:
            await self.access()
        self.check()

    async def read_unlocked(self, name: str, args: dict) -> tuple[bool, str] | None:
        """Return None only for legacy clients or explicitly observed, restricted page taps."""
        if self.reader.legacy:
            return None
        try:
            if name not in (CAPTURE, SCHEMA):
                raise changed()
            if args.get("fetch_all_pages") or "observed_page_ids" in args:
                self.permissions.add("fetch_paginated")
            await self._authorize()
            if self.proof is None:
                pair = await self.reader.pair({}, self.check)
                if pair is None:
                    if args.get("fetch_all_pages") or "observed_page_ids" in args:
                        raise changed()
                    return None
                self.proof = pair[0]
                if args.get("req_id") not in self.proof.taps:
                    # An unrelated fresh slot can allocate exactly the same sequence. Require explicit discovery.
                    self.reader.collector.source_observations.pop(self.reader.tab, None)
                    raise changed()
            proof = self.proof
            if proof.scope != self.reader.scope:
                raise changed()
            if (name == CAPTURE and args.get("req_id") in proof.taps and not args.get("fetch_all_pages")
                    and "observed_page_ids" not in args and not args.get("verify_only")):
                return None
            rec = select_record(proof, args)
            plan = {k: v for k, v in args.items() if k != "continuation"}
            if self.plan is None:
                if "continuation" in args or "stream_id" in args or "release_stream" in args:
                    raise changed()
                self.record = rec
                self.plan = deepcopy(plan)
                if args.get("stream_pages"):
                    self.stream_id = secrets.token_hex(16)
            elif plan != self.plan or not self.stream_id or not args.get("continuation"):
                raise changed()
            return True, json.dumps(await self._request(name, args), ensure_ascii=False)
        except (InvalidObservation, RuntimeError, OSError) as exc:
            raise changed() from exc

    async def _request(self, name: str, args: dict) -> dict:
        proof, rec = self.proof, self.record
        if proof is None or rec is None:
            raise changed()
        expected = {
            "observation_version": 1, "bindingId": proof.binding, "routeKey": proof.route, "reqId": rec.req_id,
            "documentGeneration": proof.document, "queryGeneration": rec.query, "startSeq": rec.start,
        }
        fields = {
            "bindingId": proof.binding, "routeKey": proof.route, "expected_document_generation": proof.document,
            "expected_query_generation": rec.query, "expected_query_scope_digest": rec.digest,
            "expected_start_seq": rec.start, "expected_method": rec.method, "expected_path": rec.path,
        }
        if any(key in args and (type(args[key]) is not type(value) or args[key] != value)
               for key, value in fields.items()):
            raise changed()
        if args.get("stream_pages"):
            fields["stream_id"] = self.stream_id
        self.check()
        response = await self.reader.read(self.reader.tab, name, ObservationArgs({**args, **fields}, self.check))
        await self._authorize()
        if not isinstance(response, tuple) or len(response) != 2:
            raise changed()
        if response[0] is False and isinstance(response[1], str) and response[1] in {
            "COLLECTION_TIMEOUT", "COLLECTION_INTERRUPTED", "COLLECTION_DUPLICATE_KEY",
            "COLLECTION_DATA_CHANGED", "COLLECTION_PAGE_GAP", "COLLECTION_TOTAL_CONFLICT",
            "COLLECTION_START_REQUIRED", "COLLECTION_SCOPE_MISMATCH", "COLLECTION_SCOPE_REQUIRED",
            "COLLECTION_KEY_REQUIRED", "COLLECTION_AUTH_EXPIRED", "COLLECTION_SOURCE_REJECTED",
            "ROW_LIMIT_REACHED", "PAGE_LIMIT_REACHED", "DATASET_BUSY", "API_CAPTURE_LIMIT",
        }:
            raise WorkbenchError(409, response[1], "无法核实采集范围，请检查目标页面和查询条件。")
        if response[0] is not True:
            raise changed()
        data = decode(response[1])
        for key, value in expected.items():
            if type(data.get(key)) is not type(value) or data.pop(key) != value:
                raise changed()
        if name == CAPTURE and not args.get("verify_only"):
            if (not args.get("stream_pages") or data.get("done") is True) and (
                    data.get("source_url") != proof.origin + rec.path or data.get("items_path", rec.items) != rec.items):
                raise changed()
        if name == SCHEMA:
            data["reqId"] = rec.req_id
        return data

    async def verify(self) -> None:
        """Publication runs outside the browser lock, including callbacks from the writer."""
        try:
            await self._authorize()
            if self.plan is None:
                return
            async with self.reader.collector.browser_read_lock, asyncio.timeout(12):
                await self._authorize()
                await self._request(CAPTURE, {**self.plan, "verify_only": True})
        except (InvalidObservation, RuntimeError, OSError) as exc:
            raise changed() from exc

    async def close(self) -> None:
        if not self.stream_id:
            return
        try:
            async with asyncio.timeout(3), self.reader.collector.browser_read_lock:
                await self._authorize()
                await self.reader.read(self.reader.tab, CAPTURE, ObservationArgs({
                    "bindingId": self.proof.binding, "req_id": self.record.req_id,
                    "stream_id": self.stream_id, "release_stream": True,
                }, self.check))
        except (WorkbenchError, InvalidObservation, RuntimeError, OSError):
            # Never reconnect or borrow another turn's authority for cleanup. The host also expires idle streams.
            pass
