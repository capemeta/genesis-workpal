"""Route-scoped `page_tap` filtering and live CDP source hydration for Workbench data turns.

Solves three structural gaps when the user starts from any page (homepage, another menu,
or already on the target page with warm/cold CDP):
1. Cross-route `page_tap` leakage: drops `window.__genesisApiRing` items captured on a
   different SPA route before Stage-1 planning sees them.
2. Already-on-target `staged_data` discovery: when clicking an already-active menu does not
   re-fire the list API after `nav_start_seq`, reuse warm current-route CDP records and DOM tables.
3. Rebind page-only references to live CDP records. An ordinary browser connection never
   authorizes discarding the page. Only a separately bound host operation may do that.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Callable
from urllib.parse import urlsplit

from .errors import WorkbenchError
from .page_observation import InvalidObservation, PageReader, TargetObservation
from .reload_turn import ReloadRequest, ReloadResult, ReloadTurn, safe_reload_current_page
from .navigation.policy import is_framework_meta_api
from .recipe_freshness import normalize_api_pathname, normalize_page_route
from .task_planning import BrowserRead, TaskIntent, api_catalog
from .source_binding import SourceRead, changed, match_catalog

logger = logging.getLogger(__name__)


def _origin_of(url: Any) -> str:
    if not isinstance(url, str) or not url.strip():
        return ""
    try:
        parts = urlsplit(url.strip())
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            return ""
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname.encode("idna").decode("ascii")
        default_port = 443 if parts.scheme == "https" else 80
        port = f":{parts.port}" if parts.port is not None and parts.port != default_port else ""
        return f"{parts.scheme}://{host}{port}"
    except ValueError:
        return ""


def _parse_json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _same_live_route(candidate_doc_url: Any, live_url: Any) -> bool:
    """Return True when candidate_doc_url matches live_url on origin + SPA route (ignoring query/anchor)."""
    doc_str = str(candidate_doc_url or "").strip()
    live_str = str(live_url or "").strip()
    if not doc_str or not live_str:
        return True
    doc_origin = _origin_of(doc_str)
    live_origin = _origin_of(live_str)
    if not doc_origin or not live_origin or doc_origin != live_origin:
        return False
    doc_route = normalize_page_route(doc_str)
    live_route = normalize_page_route(live_str)
    if not doc_route.route_key or not live_route.route_key:
        return False
    return doc_route.route_key == live_route.route_key


def filter_captured_apis_for_live_route(
    apis: Any,
    live_url: Any,
) -> list[dict[str, Any]]:
    """Drop frontend `page_tap` APIs captured on a different SPA route than `live_url`."""
    if not isinstance(apis, list):
        return []
    live_str = str(live_url or "").strip()
    live_route = normalize_page_route(live_str) if live_str else None
    has_live_route = bool(live_route and live_route.route_key)
    kept: list[dict[str, Any]] = []
    for item in apis:
        if not isinstance(item, dict):
            continue
        doc_url = item.get("documentUrl") or item.get("document_url")
        if has_live_route and isinstance(doc_url, str) and doc_url.strip():
            if not _same_live_route(doc_url, live_str):
                continue
        kept.append(item)
    return kept


def has_target_business_api(choices: list[dict[str, Any]], tab_id: str) -> bool:
    """A reference tab or an unverified page tap cannot establish target readiness."""
    return any(
        item.get("tab_id") == tab_id and _is_cdp_business_api(item)
        for item in choices
    )


def target_ready(proof: TargetObservation | None, local_apis: list[dict]) -> bool | None:
    """Never infer readiness from a projected catalog or an authorized reference."""
    if proof is not None:
        return proof.has_target_business_api
    return any(item.get("currentQuery") is not False and _is_cdp_business_api(item) for item in local_apis)


def _is_cdp_business_api(item: dict[str, Any]) -> bool:
    if is_page_tap_only_entry(item) or item.get("initiationVerified") is False:
        return False
    url_path = str(item.get("urlPath") or item.get("url_path") or "")
    if not url_path or is_framework_meta_api(url_path):
        return False
    return True


def is_page_tap_only_entry(entry: dict[str, Any]) -> bool:
    """Recognize page taps including old entries with no host sequence."""
    if entry.get("source") == "page_tap":
        return True
    req_id = str(entry.get("reqId") or "")
    return (
        req_id.startswith("api-")
        and entry.get("seq") is None
        and entry.get("initiationVerified") is None
    )


def _match_cdp_candidate(
    cdp_apis: list[dict[str, Any]],
    *,
    target_path: str,
    target_items_path: str,
    require_get: bool,
    live_url: str,
) -> dict[str, Any] | None:
    """Pick the freshest CDP-backed API matching the exact normalized pathname and itemsPath."""
    candidates: list[dict[str, Any]] = []
    for item in cdp_apis:
        if not isinstance(item, dict) or is_page_tap_only_entry(item):
            continue
        if item.get("currentQuery") is False or item.get("initiationVerified") is False:
            continue
        if not isinstance(item.get("reqId"), str) or not item["reqId"].strip():
            continue
        method = str(item.get("method") or "").upper()
        if require_get and method != "GET":
            continue
        cand_path = normalize_api_pathname(str(item.get("urlPath") or item.get("url_path") or ""))
        if not cand_path or cand_path != target_path:
            continue
        cand_items = str(item.get("itemsPath") or "").strip()
        if target_items_path and cand_items and cand_items != target_items_path:
            continue
        doc_url = item.get("documentUrl") or item.get("document_url")
        if live_url and isinstance(doc_url, str) and doc_url.strip():
            if not _same_live_route(doc_url, live_url):
                continue
        candidates.append(item)
    if not candidates:
        return None
    # Prefer the most recent CDP sequence / highest table alignment match.
    candidates.sort(
        key=lambda a: (
            1 if isinstance(a.get("tableAlignment"), dict) else 0,
            int(a.get("seq") or 0),
        ),
        reverse=True,
    )
    return candidates[0]


async def _read_target_tab_browser(
    collector: Any,
    tool_name: str,
    args: dict[str, Any],
    *,
    context_tab_id: str | None = None,
    target_tab_id: str | None = None,
) -> tuple[bool, str]:
    """Read browser state from the primary tab or an authorized secondary/temporary tab."""
    eff_tab = target_tab_id or context_tab_id
    is_secondary = bool(eff_tab and context_tab_id and eff_tab != context_tab_id)
    if is_secondary:
        read_sec = getattr(collector, "read_secondary_browser", None)
        if read_sec is None:
            return False, ""
        res = await read_sec(eff_tab, tool_name, args)
        return res if isinstance(res, tuple) and len(res) == 2 else (False, "")
    if collector.read_registered_browser is None:
        return False, ""
    return await collector.read_registered_browser(tool_name, args)


async def discover_unlocked(
    reader: PageReader,
    meta: dict,
    origins: list[str],
    guard: Callable[[], None],
) -> tuple[TargetObservation | None, dict, list]:
    """Read once under the caller's lock. Legacy display is negotiated before any v1 request."""
    guard()
    pair = await reader.pair(meta, guard)
    guard()
    if pair is not None:
        proof, profile, apis = pair
        if _origin_of(profile["url"]) not in origins:
            raise InvalidObservation("Target origin changed")
        return proof, profile, apis
    collector = reader.collector
    since = meta.get("nav_start_seq", 0)
    args = {"since_seq": since} if since else {}

    async def legacy(name: str) -> dict:
        guard()
        ok, raw = await asyncio.wait_for(_read_target_tab_browser(
            collector, name, args, context_tab_id=collector.context_tab_id, target_tab_id=reader.tab,
        ), timeout=12)
        guard()
        return _parse_json_obj(raw) if ok else {}

    profile = await legacy("workbench_page_profile")
    url = profile.get("url") or meta.get("url")
    if (profile.get("error") or profile.get("ok") is False or profile.get("page_state") == "login_suspected"
            or (url and _origin_of(url) not in origins)):
        return None, {}, []
    apis = (await legacy("workbench_list_apis")).get("apis")
    return None, profile, apis if isinstance(apis, list) else []


def _stopped(collector: Any, turn: ReloadTurn | None, tab_id: str) -> ReloadResult | None:
    if turn is None:
        return None
    if collector is not turn.collector:
        return ReloadResult("skipped", "stopped")
    return turn.guard(tab_id)


async def recover_current_page_cdp_apis(
    collector: Any,
    *,
    context_tab_id: str,
    target_tab_id: str | None = None,
    referenced_tabs: list[dict[str, Any]],
    allowed_origins: set[str] | list[str],
    live_url: str,
    trial_requested: bool,
    allow_reload: bool,
    merge_alignments: Callable[[list[dict[str, Any]], list[dict[str, Any]]], list[dict[str, Any]]],
    reload_turn: ReloadTurn | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], ReloadResult | None]:
    """Reuse ordinary captures. Only an independently bound cold list can request recovery."""
    eff_tab_id = context_tab_id if target_tab_id is None else target_tab_id
    stopped = _stopped(collector, reload_turn, eff_tab_id)
    if stopped or not eff_tab_id or not context_tab_id or not allowed_origins:
        return {}, [], [], [], stopped
    if reload_turn and context_tab_id != reload_turn.context_tab_id:
        return {}, [], [], [], ReloadResult("skipped", "stopped")
    is_secondary = bool(eff_tab_id and context_tab_id and eff_tab_id != context_tab_id)
    if is_secondary and getattr(collector, "read_secondary_browser", None) is None:
        return {}, [], [], [], None
    if not is_secondary and collector.read_registered_browser is None:
        return {}, [], [], [], None

    reader = PageReader(collector, eff_tab_id)

    def guard() -> None:
        if _stopped(collector, reload_turn, eff_tab_id):
            raise InvalidObservation("Recovery stopped")

    async def _probe() -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], bool]:
        args = {}
        prof: dict[str, Any] = {}
        apis_raw: list[dict[str, Any]] = []
        ok_a = False
        async with collector.browser_read_lock:
            if _stopped(collector, reload_turn, eff_tab_id):
                return {}, [], [], [], False
            pair = await reader.pair({}, guard)
            if pair is not None:
                guard()
                _, prof, raw = pair
                if _origin_of(prof["url"]) not in allowed_origins or not _same_live_route(prof["url"], live_url):
                    return {}, [], [], [], False
                native = [item for item in raw if item["source"] == "cdp"]
                merged = merge_alignments(native, prof["apis"])
                references = [ref for ref in referenced_tabs if ref.get("tab_id") != eff_tab_id]
                catalog = api_catalog(eff_tab_id, merged, references, trial=trial_requested)
                # A3 observations never confer A2 recovery eligibility, even on a complete empty window.
                return prof, merged, prof["tables"], catalog, False
            ok_p, p_txt = await asyncio.wait_for(
                _read_target_tab_browser(
                    collector,
                    "workbench_page_profile",
                    args,
                    context_tab_id=context_tab_id,
                    target_tab_id=eff_tab_id,
                ),
                timeout=12.0,
            )
            if ok_p:
                prof = _parse_json_obj(p_txt)
            eff_url = str(prof.get("url") or live_url or "")
            if (
                _stopped(collector, reload_turn, eff_tab_id) or not ok_p or prof.get("error") or prof.get("ok") is False
                or _origin_of(eff_url) not in allowed_origins
                or not _same_live_route(eff_url, live_url)
            ):
                return {}, [], [], [], False
            ok_a, a_txt = await asyncio.wait_for(
                _read_target_tab_browser(
                    collector,
                    "workbench_list_apis",
                    args,
                    context_tab_id=context_tab_id,
                    target_tab_id=eff_tab_id,
                ),
                timeout=12.0,
            )
            if ok_a:
                a_obj = _parse_json_obj(a_txt)
                if isinstance(a_obj.get("apis"), list):
                    apis_raw = a_obj["apis"]
        tbls = prof.get("tables") if isinstance(prof.get("tables"), list) else []
        prof_apis = prof.get("apis") if isinstance(prof.get("apis"), list) else []
        # Keep only CDP-backed records on the current page route (never stale cross-route or page_tap-only).
        raw_source = apis_raw or prof_apis
        cdp_only = [
            item for item in raw_source
            if isinstance(item, dict)
            and not is_page_tap_only_entry(item)
            and _same_live_route(item.get("documentUrl") or item.get("document_url"), eff_url)
        ]
        merged = merge_alignments(cdp_only, prof_apis)
        references = [ref for ref in referenced_tabs if ref.get("tab_id") != eff_tab_id]
        choices = api_catalog(eff_tab_id, merged, references, trial=trial_requested)
        cold = (
            ok_a is True and ok_p is True and a_obj.get("apis") == [] and prof.get("url") == live_url
            and prof.get("apis", []) == [] and prof.get("tables", []) == []
            and all(
                item.get("ok", True) is True and not item.get("error") and item.get("truncated", False) is False
                for item in (prof, a_obj)
            )
        )
        return prof, cdp_only, tbls, choices, cold

    try:
        prof, apis_raw, tbls, choices, cold = await _probe()
    except WorkbenchError:
        raise
    except Exception:
        return {}, [], [], [], _stopped(collector, reload_turn, eff_tab_id)
    stopped = _stopped(collector, reload_turn, eff_tab_id)
    if stopped:
        return {}, [], [], [], stopped
    result = None
    if (
        reload_turn and cold and trial_requested is False and allow_reload is True
        and all(ref.get("tab_id") == eff_tab_id for ref in referenced_tabs)
        and not target_ready(None, apis_raw)
    ):
        result = await safe_reload_current_page(reload_turn, ReloadRequest(
            "discovery", reload_turn.turn_id, context_tab_id, eff_tab_id,
            collector.read_target_tabs.get(eff_tab_id, ""), live_url, collector.exec_mode,
            trial_requested, "current_list",
        ))
        if result and not result.can_reuse:
            return {}, [], [], [], result
    return prof, apis_raw, tbls, choices, result


async def _bind_sources(
    intent: TaskIntent, catalog: list[dict], collector: Any, live_url: str, trial: bool, reference_urls: dict[str, str],
) -> tuple[TaskIntent, list[dict], None]:
    """Stage replacements privately. An incompatible source invalidates the whole selection."""
    sources = list(intent.sources)
    choices = list(catalog)
    seen = set()
    for index, source in enumerate(sources):
        if not isinstance(source, BrowserRead) or source.kind != "api":
            continue
        tab = source.tab_id
        matches = [item for item in choices if item.get("tab_id") == tab and item.get("reqId") == source.req_id]
        if tab in seen or tab not in collector.read_target_tabs or len(matches) != 1:
            raise changed()
        seen.add(tab)
        item = matches[0]
        tap = is_page_tap_only_entry(item)
        if tap and source.req_id.startswith("cdp-api-"):
            raise changed()
        expected_url = live_url if tab == collector.context_tab_id else reference_urls.get(tab, "")
        if source.observed_page_ids and (trial or not intent.full_scope or tap):
            raise changed()
        async with collector.browser_read_lock, asyncio.timeout(30):
            reader = PageReader(collector, tab)
            proof = collector.source_observations.get(tab)
            if proof is None:
                pair = await reader.pair({}, reader.check)
                if pair is None:
                    if tap and (source.all_pages or source.observed_page_ids):
                        raise changed()
                    continue
                proof = pair[0]
                # A newly connected slot may reuse any previous native number.
                if not tap:
                    collector.source_observations.pop(tab, None)
                    raise changed()
            if proof.scope != reader.scope:
                raise changed()
            if tap:
                if not source.all_pages:
                    if source.req_id not in proof.taps:
                        raise changed()
                    continue
                if (trial or source.retry_dataset_id or source.scope_filters is None or not proof.complete
                        or not expected_url or proof.origin != _origin_of(expected_url)
                        or item.get("method") != "GET" or not item.get("itemsPath")
                        or source.items_path and item["itemsPath"] != source.items_path):
                    raise changed()
                candidates = [r for r in proof.records if r.req_id in proof.current_ids and r.method == "GET"
                              and r.path == item.get("urlPath") and r.items == item["itemsPath"]]
                if len(candidates) != 1:
                    raise changed()
                rec = candidates[0]
                source = source.model_copy(update={"req_id": rec.req_id})
                sources[index] = source
                choices = [entry for entry in choices if entry is not item]
                native = [entry for entry in choices if entry.get("tab_id") == tab and entry.get("reqId") == rec.req_id]
                if len(native) > 1:
                    raise changed()
                if not native:
                    native.append({"tab_id": tab, "reqId": rec.req_id, "method": rec.method, "urlPath": rec.path,
                                   "itemsPath": rec.items, "sampleKeys": [], "paginatable": True})
                    choices.append(native[0])
                item = native[0]
            rec = match_catalog(proof, source, item)
            request = {"req_id": rec.req_id, "items_path": rec.items, "fetch_all_pages": source.all_pages,
                       "verify_only": True}
            if tap:
                request["expected_url"] = expected_url
            if source.observed_page_ids:
                request["observed_page_ids"] = source.observed_page_ids
            if source.scope_filters is not None:
                request["scope_filters"] = source.scope_filters
            if source.page_param:
                request["page_param"] = source.page_param
            if not await SourceRead(collector, tab).read_unlocked("workbench_capture_api", request):
                raise changed()
    return intent.model_copy(update={"sources": sources}), choices, None


async def hydrate_page_tap_api_sources(
    intent: TaskIntent,
    api_choices: list[dict[str, Any]],
    collector: Any,
    *,
    context_tab_id: str,
    allowed_origins: set[str] | list[str],
    live_url: str,
    trial_requested: bool,
    allow_reload: bool,
    reference_urls: dict[str, str] | None = None,
    reload_turn: ReloadTurn | None = None,
    diag_context: dict[str, str] | None = None,
) -> tuple[TaskIntent, list[dict[str, Any]], ReloadResult | None]:
    """Rebind `page_tap`-only paginated API sources to live CDP `reqId` records before execution.

    Prevents `API_RECORD_NOT_FOUND` when a user starts directly on a target page with cold CDP
    (where `window.__genesisApiRing` has `api-*` but CDP `networkRing` is empty).

    Returns ``(updated_intent, updated_api_choices, recovery_result)``.
    """
    stopped = _stopped(collector, reload_turn, context_tab_id)
    if stopped:
        return intent, [], stopped
    if reload_turn and context_tab_id != reload_turn.context_tab_id:
        return intent, [], ReloadResult("skipped", "stopped")
    if intent.route == "data" and intent.sources and getattr(collector, "read_observation", None):
        try:
            return await _bind_sources(intent, api_choices, collector, live_url, trial_requested, reference_urls or {})
        except (InvalidObservation, RuntimeError, OSError) as exc:
            raise changed() from exc
    if (intent.route != "data" or not intent.sources or collector.read_registered_browser is None
            or not context_tab_id or _origin_of(live_url) not in allowed_origins):
        return intent, api_choices, None

    targets: list[tuple[int, BrowserRead, dict[str, Any]]] = []
    for idx, src in enumerate(intent.sources):
        if not isinstance(src, BrowserRead) or src.kind != "api":
            continue
        if not (src.all_pages or src.observed_page_ids):
            continue
        if src.tab_id != context_tab_id:
            continue
        matched_entry = next(
            (item for item in api_choices if item.get("tab_id") == src.tab_id and item.get("reqId") == src.req_id),
            None,
        )
        if matched_entry is None or not is_page_tap_only_entry(matched_entry):
            continue
        targets.append((idx, src, matched_entry))

    if not targets:
        return intent, api_choices, None

    t0 = time.monotonic()

    async def _list_cdp_apis() -> tuple[bool, list[dict[str, Any]]]:
        try:
            async with collector.browser_read_lock:
                if _stopped(collector, reload_turn, context_tab_id):
                    return False, []
                ok_a, a_txt = await asyncio.wait_for(
                    collector.read_registered_browser("workbench_list_apis", {}),
                    timeout=10.0,
                )
        except WorkbenchError:
            raise
        except Exception:
            return False, []
        if not ok_a:
            return False, []
        a_obj = _parse_json_obj(a_txt)
        raw = a_obj.get("apis")
        return True, [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []

    ok_list, cdp_apis = await _list_cdp_apis()
    stopped = _stopped(collector, reload_turn, context_tab_id)
    if stopped:
        return intent, [], stopped
    if not ok_list:
        return intent, api_choices, None

    def _try_match_all(pool: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
        matched: dict[int, dict[str, Any]] = {}
        for idx, src, entry in targets:
            t_path = normalize_api_pathname(str(entry.get("urlPath") or ""))
            if not t_path:
                continue
            t_items = str(src.items_path or entry.get("itemsPath") or "").strip()
            hit = _match_cdp_candidate(
                pool,
                target_path=t_path,
                target_items_path=t_items,
                require_get=bool(src.all_pages),
                live_url=live_url,
            )
            if hit is not None:
                matched[idx] = hit
        return matched

    rebound_map = _try_match_all(cdp_apis)
    if reload_turn and len(rebound_map) < len(targets) and allow_reload and not trial_requested:
        # These sources always require multiple pages or a specific observation sequence.
        result = await safe_reload_current_page(reload_turn, ReloadRequest(
            "rebind", reload_turn.turn_id, context_tab_id, context_tab_id, collector.app_id,
            live_url, collector.exec_mode, trial_requested, "paginated",
        ))
        if result and not result.can_reuse:
            return intent, [], result

    if not rebound_map:
        return intent, api_choices, None

    new_sources = list(intent.sources)
    fresh_catalog_items: list[dict[str, Any]] = []
    for idx, hit in rebound_map.items():
        old_src = new_sources[idx]
        assert isinstance(old_src, BrowserRead)
        new_req_id = str(hit["reqId"]).strip()
        new_sources[idx] = old_src.model_copy(update={"req_id": new_req_id})
        fresh_catalog_items.append(hit)

    updated_intent = intent.model_copy(update={"sources": new_sources})
    new_catalog_entries = api_catalog(context_tab_id, fresh_catalog_items, [], trial=trial_requested)
    existing_keys = {(item.get("tab_id"), item.get("reqId")) for item in new_catalog_entries}
    merged_choices = [
        *new_catalog_entries,
        *[item for item in api_choices if (item.get("tab_id"), item.get("reqId")) not in existing_keys],
    ]
    ctx = diag_context or {}
    logger.info(
        "[workbench.diag] session=%s turn=%s req=%s stage=cdp_hydrate reason=rebound=%d ms=%d",
        ctx.get("session", "-"),
        ctx.get("turn", "-"),
        ctx.get("req", "-"),
        len(rebound_map),
        int((time.monotonic() - t0) * 1000),
    )
    return updated_intent, merged_choices, None
