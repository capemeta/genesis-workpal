"""Turn-local page discovery. These proofs never authorize capture or replay."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
import json
import logging
import math
import re
import time
from typing import Any, Callable
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

PROFILE = "workbench_page_profile"
LIST = "workbench_list_apis"
CAPTURE = "workbench_capture_api"
SCHEMA = "workbench_inspect_api_schema"
_SOURCE_FIELDS = {
    "bindingId": "string", "routeKey": "string", "observation_version": "integer",
    "expected_start_seq": "integer", "expected_method": "string", "expected_path": "string",
    "expected_document_generation": "integer", "expected_query_generation": "integer",
    "expected_query_scope_digest": "string",
}
_STREAM_FIELDS = {"verify_only": "boolean", "release_stream": "boolean", "stream_id": "string"}
_CALL_FIELDS = {
    "req_id": "string", "keyword": "string", "items_path": "string", "page_param": "string",
    "expected_url": "string", "expected_scope_digest": "string", "observed_page_ids": "array",
    "fetch_all_pages": "boolean", "stream_pages": "boolean", "continuation": "string",
    "scope_filters": "object", "max_records": "integer", "max_pages": "integer",
}
PRIVATE_FIELDS = frozenset({
    *_SOURCE_FIELDS, *_STREAM_FIELDS, "since_start_seq", "baseline_only", "observation_id", "preferred_get_path",
    "nav_binding_id", "nav_start_seq", "nav_start_request_seq", "observation", "candidates", "resume_state",
})
_UNSUPPORTED = "OBSERVATION_UNSUPPORTED"
_MAX = (1 << 53) - 1
_LOG = logging.getLogger(__name__)


class InvalidObservation(ValueError):
    """A malformed, stale or unsuccessful response is never an empty page."""


def _require(condition: bool) -> None:
    if not condition:
        raise InvalidObservation("WORKBENCH_QUERY_SCOPE_CHANGED")


def _number(value: Any, minimum: int = 0) -> int:
    _require(type(value) is int and minimum <= value <= _MAX)
    return value


def _token(value: Any) -> str:
    _require(isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value) is not None)
    return value


def _unique(pairs: list[tuple[str, Any]]) -> dict:
    result = dict(pairs)
    _require(len(pairs) == len(result))
    return result


def _finite(raw: str) -> float:
    value = float(raw)
    _require(math.isfinite(value))
    return value


def decode_object(raw: str) -> dict:
    _require(type(raw) is str and raw.startswith("{") and raw.endswith("}") and "\n" not in raw and "\r" not in raw)
    try:
        obj = json.loads(raw, object_pairs_hook=_unique, parse_float=_finite, parse_constant=_finite)
    except (ValueError, RecursionError) as exc:
        raise InvalidObservation("Invalid observation response") from exc
    return obj


def decode(raw: str) -> dict:
    obj = decode_object(raw)
    _require(obj.get("ok") is True and "error" not in obj and _number(obj.get("observation_version")) == 1)
    return obj


class ObservationArgs(dict):
    """Private observation and capture arguments. JSON/model arguments are always plain dicts."""

    def __init__(self, args: dict, check: Callable[[], None]) -> None:
        super().__init__(args, observation_version=1)
        self.check = check


def _properties(card: Any) -> dict:
    params = getattr(card, "input_params", None)
    if params is None:
        return {}
    _require(isinstance(params, dict) and isinstance(params.get("properties", {}), dict))
    return params.get("properties", {})


def _require_call_fields(props: dict, name: str, args: ObservationArgs) -> None:
    expected = _SOURCE_FIELDS | (_STREAM_FIELDS if name == CAPTURE else {})
    for key in args:
        if key in _CALL_FIELDS:
            expected[key] = _CALL_FIELDS[key]
        elif key == "record_key":
            spec = props.get(key)
            _require(isinstance(spec, dict))
            kind = "array" if isinstance(args[key], list) else "string"
            options = spec.get("oneOf", [spec])
            _require(isinstance(options, list) and any(
                isinstance(option, dict) and option.get("type") == kind for option in options
            ))
        else:
            _require(key in expected)
    if args.get("stream_pages"):
        # Check the next packet before the first GET allocates a remote iterator.
        expected["continuation"] = "string"
    for key, kind in expected.items():
        _require(isinstance(props.get(key), dict) and props[key].get("type") == kind)
    versions = props["observation_version"].get("enum")
    _require(versions == [1] and type(versions[0]) is int)


class ObservationChannel:
    """Negotiate only on the concrete client that will do both reads."""

    def __init__(self) -> None:
        self._supported = WeakKeyDictionary()
        self._cards = WeakKeyDictionary()

    def cards(self, client: Any) -> list | None:
        return self._cards.get(client)

    def forget(self, client: Any) -> None:
        """A reused client object must rediscover capabilities after its transport is closed."""
        if self._cards:
            self._supported.pop(client, None)
            self._cards.pop(client, None)

    def register(self, client: Any, cards: dict) -> None:
        common = {"observation_version", "since_seq", "since_start_seq", "bindingId"}
        self.forget(client)
        properties = {name: _properties(cards.get(name)) for name in (PROFILE, LIST)}
        self._cards[client] = list(cards.values())
        if not any(PRIVATE_FIELDS.intersection(props) for props in properties.values()):
            self._supported[client] = False
            return
        expected = {"observation_version": "integer", "bindingId": "string", "since_seq": "integer",
                    "since_start_seq": "integer", "observation_id": "string", "baseline_only": "boolean"}
        for name, props in properties.items():
            for key in (common if name == PROFILE else expected):
                _require(isinstance(props.get(key), dict) and props[key].get("type") == expected[key])
            versions = props["observation_version"].get("enum")
            _require(versions == [1] and type(versions[0]) is int)
        self._supported[client] = True

    async def call(self, client: Any, name: str, args: ObservationArgs) -> tuple[bool, str]:
        _require(name in (PROFILE, LIST, CAPTURE, SCHEMA))
        args.check()
        if client not in self._supported:
            cards = await client.list_tools(timeout=5)
            self.register(client, {card.name: card for card in cards})
            args.check()
        if not self._supported[client]:
            return False, _UNSUPPORTED
        timeout = 12
        if name in (CAPTURE, SCHEMA):
            card = next((card for card in self.cards(client) if card.name == name), None)
            _require_call_fields(_properties(card), name, args)
            timeout = 120 if args.get("fetch_all_pages") and not args.get("stream_pages") else 40
        payload = dict(args)
        if name in (PROFILE, LIST) and "preferred_get_path" in payload:
            # Partial upgrades retain the old display order on both halves of the pair.
            capable = set()
            for card in self.cards(client):
                if card.name not in (PROFILE, LIST):
                    continue
                hint = _properties(card).get("preferred_get_path")
                if isinstance(hint, dict) and hint.get("type") == "string" and hint.get("maxLength") == 240:
                    capable.add(card.name)
            if capable != {PROFILE, LIST}:
                payload.pop("preferred_get_path")
        result = await client.call_tool(name, payload, timeout=timeout)
        args.check()
        if name == CAPTURE and getattr(result, "success", None) is False:
            # Preserve known failure reasons only. Never parse rows or success receipts from MCP errors.
            error = getattr(result, "error", None)
            if isinstance(error, str) and len(error) <= 180:
                match = re.fullmatch(r'\{"ok":false,"error":"([A-Z_]{1,64})"\}', error)
                if match:
                    return False, match.group(1)
        return (True, result) if type(result) is str else (False, "")


@dataclass(frozen=True, slots=True)
class Baseline:
    binding: str
    seq: int
    start: int

    def meta(self) -> dict:
        return {"nav_binding_id": self.binding, "nav_start_seq": self.seq, "nav_start_request_seq": self.start}


@dataclass(frozen=True, slots=True)
class NativeRecord:
    req_id: str
    start: int
    query: int
    digest: str
    fixed: str
    method: str
    path: str
    items: str
    usable: bool
    paginatable: bool
    chain: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TargetObservation:
    scope: tuple
    binding: str
    route: str
    document: int
    query: int
    revision: int
    has_target_business_api: bool | None
    complete: bool
    current_ids: tuple[str, ...]
    records: tuple[NativeRecord, ...] = ()
    taps: tuple[str, ...] = ()
    origin: str = ""


def _head(obj: dict, window: dict) -> dict:
    head = obj.get("observation")
    _require(isinstance(head, dict) and _number(head.get("version")) == 1)
    for key in ("bindingId", "routeKey", "observation_id"):
        _token(head.get(key))
    for key in ("documentGeneration", "queryGeneration", "revision"):
        _number(head.get(key))
    for key in ("truncated", "pending", "incomplete"):
        _require(type(head.get(key)) is bool)
    for key in ("since_seq", "since_start_seq"):
        _require(_number(head.get(key)) == window.get(key, 0))
    _require(head["bindingId"] == window.get("bindingId", head["bindingId"]))
    return head


def classify(scope: tuple, head: dict, candidates: list) -> TargetObservation:
    from jiuwenswarm.genesis_workbench.navigation.policy import is_framework_meta_api

    _require(isinstance(candidates, list) and len(candidates) <= 30)
    complete = not head["pending"] and not head["incomplete"]
    found = False
    ids = set()
    starts = set()
    current = []
    records = {}
    for item in candidates:
        _require(isinstance(item, dict))
        seq = _number(item.get("seq"), 1)
        start = _number(item.get("startSeq"), 1)
        rid = item.get("reqId")
        _require(rid == f"cdp-api-{seq}" and rid not in ids and start not in starts)
        ids.add(rid)
        starts.add(start)
        _require(seq >= head["since_seq"] and start >= head["since_start_seq"])
        _require(_number(item.get("documentGeneration")) == head["documentGeneration"])
        _number(item.get("queryGeneration"))
        _require(item.get("method") in ("GET", "POST") and item.get("source", "cdp") == "cdp")
        path = item.get("urlPath")
        rows = item.get("itemsPath")
        _require(isinstance(path, str) and path.startswith("/") and len(path) <= 240 and "?" not in path and "#" not in path)
        _require(isinstance(rows, str) and 0 < len(rows) <= 240)
        for key in ("initiationVerified", "rootRequest", "currentQuery", "verifiedEmpty", "truncated",
                    "totalConflict", "paginatable"):
            _require(type(item.get(key)) is bool)
        for key in ("itemCount", "totalCount"):
            if key in item:
                _number(item[key])
        _require(_number(item.get("status")) == 200 and item["initiationVerified"] and item["rootRequest"])
        count, total = item.get("itemCount"), item.get("totalCount")
        empty = count == total == 0 and item["verifiedEmpty"]
        usable = not (item["totalConflict"] or item["truncated"] or count is None or (count == 0 and not empty)
                      or (total is not None and total < count) or (item["verifiedEmpty"] and not empty))
        digest = _token(item["queryScopeDigest"]) if "queryScopeDigest" in item else ""
        fixed = item.get("fixedFiltersDigest", "")
        _require("fixedFiltersDigest" not in item or isinstance(fixed, str) and bool(re.fullmatch("[0-9a-f]{64}", fixed)))
        chain = item.get("observed_ids", [])
        if "observed_ids" in item:
            _require(isinstance(chain, list) and 2 <= len(chain) <= 30 and chain[-1] == rid
                     and item["currentQuery"] and item["method"] == "POST"
                     and all(type(member) is str for member in chain))
        records[rid] = NativeRecord(rid, start, item["queryGeneration"], digest, fixed, item["method"],
                                    path, rows, usable, item["paginatable"], tuple(chain))
        if not item["currentQuery"]:
            continue
        if not usable:
            complete = False
            continue
        current.append(rid)
        if not is_framework_meta_api(path):
            found = True
    claimed = set()
    for tail in records.values():
        previous = 0
        for rid in tail.chain:
            member = records.get(rid)
            _require(member is not None and member.usable and rid not in claimed and member.start > previous
                     and (rid == tail.req_id or rid not in current) and member.method == "POST"
                     and member.query == tail.query and member.path == tail.path and member.items == tail.items
                     and bool(member.digest) and member.digest == tail.digest)
            claimed.add(rid)
            previous = member.start
    # Display clipping alone cannot invalidate a complete native index or prove absence.
    return TargetObservation(
        scope, head["bindingId"], head["routeKey"], head["documentGeneration"], head["queryGeneration"],
        head["revision"], True if found else False if complete and not head["truncated"] else None,
        complete, tuple(current),
        tuple(records.values()),
    )


class PageReader:
    """Pin the turn, tab and binding across bounded waits. Caller holds the browser lock."""

    def __init__(self, collector: Any, tab: str, *, preferred_get_path: str = "") -> None:
        self.collector = collector
        self.tab = tab
        self.preferred_get_path = preferred_get_path
        self.read = getattr(collector, "read_observation", None)
        self.scope = self._scope() if self.read else ()
        self.binding = ""
        self.last: TargetObservation | None = None
        self._anchor: tuple[int, int, str, int, int] | None = None
        self.legacy = self.read is None

    def _scope(self) -> tuple:
        c = self.collector
        app = c.read_target_tabs.get(self.tab, c.app_id if self.tab == c.context_tab_id else None)
        origins = c.origins_for_tab(app, self.tab) if app is not None else []
        if self.tab == c.context_tab_id and app == c.app_id and self.tab not in c.read_target_tabs:
            origins = c.allowed_origins
        return (c.owner_key, c.session_dir, c.turn_id, c.context_tab_id, self.tab, app, id(c.check_runtime_access),
                id(getattr(c, "source_guard", None)), id(self.read), getattr(c, "exec_mode", None),
                frozenset(c.allowed_origins), frozenset(c.runtime_permissions), frozenset(origins))

    def check(self) -> None:
        if self.read:
            if getattr(self.collector, "source_guard", None):
                self.collector.source_guard(self.tab)
            _require(bool(self.tab and self.scope[-1]) and self.scope == self._scope()
                     and self.read is self.collector.read_observation)

    async def _call(self, name: str, args: dict) -> dict | None:
        self.check()
        try:
            response = await asyncio.wait_for(
                self.read(self.tab, name, ObservationArgs(args, self.check)), timeout=12,
            )
        except (RuntimeError, OSError) as exc:
            raise InvalidObservation("Observation transport unavailable") from exc
        self.check()
        if response == (False, _UNSUPPORTED) and not self.binding and "bindingId" not in args:
            self.legacy = True
            return None
        _require(isinstance(response, tuple) and len(response) == 2 and response[0] is True)
        return decode(response[1])

    async def baseline(self) -> Baseline | None:
        if self.legacy:
            return None
        obj = await self._call(LIST, {"baseline_only": True})
        if obj is None:
            return None
        binding = _token(obj.get("bindingId"))
        _require(not self.binding or binding == self.binding)
        self.binding = binding
        return Baseline(self.binding, _number(obj.get("seq"), 1), _number(obj.get("startSeq"), 1))

    async def pair(self, meta: dict, guard: Callable[[], None]) -> tuple[TargetObservation, dict, list] | None:
        self.last = None
        cache = getattr(self.collector, "source_observations", {})
        cache.pop(self.tab, None)
        if self.legacy:
            return None
        window = {}
        if "nav_binding_id" in meta or "nav_start_request_seq" in meta:
            window = {"bindingId": _token(meta.get("nav_binding_id")),
                      "since_seq": _number(meta.get("nav_start_seq"), 1),
                      "since_start_seq": _number(meta.get("nav_start_request_seq"), 1)}
        elif meta.get("nav_start_seq"):
            # An old navigation result is usable only for legacy display, never as a v1 window.
            _number(meta["nav_start_seq"], 1)
            _require(not self.binding)
            return None
        started = time.monotonic()
        request = dict(window)
        if self.preferred_get_path:
            request["preferred_get_path"] = self.preferred_get_path
        profile = await self._call(PROFILE, request)
        if profile is None:
            return None
        head = _head(profile, window)
        _require(not self.binding or head["bindingId"] == self.binding)
        # Losing the previous result does not authorize a different route on a later settle attempt.
        anchor = (head["since_seq"], head["since_start_seq"], head["routeKey"],
                  head["documentGeneration"], head["queryGeneration"])
        if self._anchor and (not window or self._anchor[:2] == anchor[:2]):
            _require(self._anchor[2:] == anchor[2:])
        self.binding = head["bindingId"]
        url = profile.get("url")
        _require(isinstance(url, str) and profile.get("page_state") == "ready")
        _require(isinstance(profile.get("tables"), list) and len(profile["tables"]) <= 12
                 and all(isinstance(item, dict) for item in profile["tables"]))
        try:
            parsed = urlsplit(url)
        except ValueError as exc:
            raise InvalidObservation("Invalid observation URL") from exc
        _require(f"{parsed.scheme}://{parsed.netloc}" in self.scope[-1])
        # A ready profile pins the wait even if the very first listing fails.
        self._anchor = anchor
        guard()
        result = await self._call(LIST, {**request, "observation_id": head["observation_id"]})
        _require(result is not None and _head(result, window) == head and 0 <= time.monotonic() - started <= 12)
        observation = classify(self.scope, head, result.get("candidates"))
        index = {item["reqId"]: item for item in result["candidates"]}
        apis = result.get("apis")
        for entries in (profile.get("apis"), apis):
            _require(isinstance(entries, list) and len(entries) <= 20)
            seen = set()
            for entry in entries:
                _require(isinstance(entry, dict) and entry.get("source") in ("cdp", "page_tap"))
                rid = entry.get("reqId")
                _require(isinstance(rid, str) and 0 < len(rid) <= 120 and rid not in seen)
                seen.add(rid)
                if entry["source"] == "page_tap":
                    _require(not window and not rid.startswith("cdp-api-"))
                else:
                    _require(entry.get("currentQuery") is True and entry.get("initiationVerified") is True
                             and _number(entry.get("documentGeneration")) == observation.document)
                    _require(rid == f"cdp-api-{_number(entry.get('seq'), 1)}")
                    if entry.get("itemsPath") or rid in index:
                        item = index.get(rid)
                        _require(item is not None and item["currentQuery"] and not item["totalConflict"]
                                 and not item["truncated"] and entry.get("method") == item["method"]
                                 and entry.get("itemsPath") == item["itemsPath"]
                                 and str(entry.get("urlPath")).split("?")[0] == item["urlPath"]
                                 and _number(entry.get("queryGeneration")) == item["queryGeneration"]
                                 and _number(entry.get("startSeq"), 1) == item["startSeq"]
                                 and entry.get("verifiedEmpty", False) is item["verifiedEmpty"])
                        for key in ("itemCount", "totalCount", "status"):
                            _require(entry.get(key) == item.get(key) and type(entry.get(key)) is type(item.get(key)))
        profile = {key: profile[key] for key in ("url", "title", "tables", "pagination", "page_state",
                                                "same_origin_frames", "cross_origin_frame_count",
                                                "enum_dictionaries", "apis") if key in profile}
        _LOG.debug("Page discovery calls=2 candidates_bytes=%d ms=%d complete=%s",
                   len(json.dumps(result["candidates"], separators=(",", ":")).encode()),
                   (time.monotonic() - started) * 1000, observation.complete)
        self.check()
        guard()
        observation = replace(
            observation, origin=f"{parsed.scheme}://{parsed.netloc}",
            taps=tuple(api["reqId"] for api in apis if api["source"] == "page_tap"),
        )
        cache[self.tab] = observation
        self.last = observation
        return observation, profile, apis
