"""Route-scoped `page_tap` filtering and live CDP source hydration for Workbench data turns.

Solves three structural gaps when the user starts from any page (homepage, another menu,
or already on the target page with warm/cold CDP):
1. Cross-route `page_tap` leakage: drops `window.__genesisApiRing` items captured on a
   different SPA route before Stage-1 planning sees them.
2. Already-on-target `staged_data` discovery: when clicking an already-active menu does not
   re-fire the list API after `nav_start_seq`, reuses a warm current-route CDP API or
   performs a single bounded safe reload (`workbench_reload_current_page`) on cold CDP.
3. Cold-CDP `page_tap` hydration on direct `route="data"`: when a paginated API read binds
   to a `page_tap`-only `reqId` (which `target_mcp_wrapper` rejects for multi-page replay),
   rebinds transparently to the live CDP `reqId` matching the exact same normalized `urlPath`
   (reloading once in-place in `guided_auto` with `navigate` permission if CDP is cold).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Callable
from urllib.parse import urlsplit

from .navigation.policy import is_framework_meta_api
from .recipe_freshness import normalize_api_pathname, normalize_page_route
from .task_planning import BrowserRead, TaskIntent, api_catalog

logger = logging.getLogger(__name__)


def _origin_of(url: Any) -> str:
    if not isinstance(url, str) or not url.strip():
        return ""
    try:
        parts = urlsplit(url.strip())
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return ""
        default_port = 443 if parts.scheme == "https" else 80
        port = f":{parts.port}" if parts.port is not None and parts.port != default_port else ""
        return f"{parts.scheme}://{parts.hostname}{port}"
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
    if doc_origin and live_origin and doc_origin != live_origin:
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


def _is_cdp_business_api(item: dict[str, Any]) -> bool:
    if not isinstance(item, dict):
        return False
    if item.get("source") == "page_tap":
        return False
    url_path = str(item.get("urlPath") or item.get("url_path") or "")
    if not url_path or is_framework_meta_api(url_path):
        return False
    return True


def _is_page_tap_only_entry(source: BrowserRead, entry: dict[str, Any]) -> bool:
    if entry.get("source") == "page_tap":
        return True
    req_id = str(source.req_id or "")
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
        if not isinstance(item, dict) or item.get("source") == "page_tap":
            continue
        if item.get("currentQuery") is False:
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


async def _safe_reload_current_page(
    collector: Any,
    *,
    allowed_origins: set[str] | list[str],
    context_tab_id: str | None = None,
    target_tab_id: str | None = None,
) -> tuple[bool, int, str, bool]:
    """Perform a single bounded read-only reload via `workbench_reload_current_page`.

    Returns ``(ok, reload_seq, reloaded_url, unsafe_effect)``.
    """
    is_secondary = bool(target_tab_id and context_tab_id and target_tab_id != context_tab_id)
    if is_secondary and getattr(collector, "read_secondary_browser", None) is None:
        return False, 0, "", False
    if not is_secondary and collector.read_registered_browser is None:
        return False, 0, "", False
    try:
        async with collector.browser_read_lock:
            raw_ok, raw_txt = await asyncio.wait_for(
                _read_target_tab_browser(
                    collector,
                    "workbench_reload_current_page",
                    {"wait_ms": 4500},
                    context_tab_id=context_tab_id,
                    target_tab_id=target_tab_id,
                ),
                timeout=25.0,
            )
    except Exception:
        return False, 0, "", False
    payload = _parse_json_obj(raw_txt)
    if payload.get("unsafe_effect") is True:
        return False, 0, "", True
    ok = bool(raw_ok and payload.get("ok") is True and not payload.get("error"))
    reload_seq = int(payload.get("nav_start_seq") or 0)
    reloaded_url = str(payload.get("url") or "").strip()
    origin_set = {str(o).lower() for o in (allowed_origins or []) if o}
    if reloaded_url and origin_set and _origin_of(reloaded_url).lower() not in origin_set:
        return False, reload_seq, reloaded_url, False
    return ok, reload_seq, reloaded_url, False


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
    settle_max_retries: int = 3,
    settle_interval_s: float = 0.5,
    on_status: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], bool, bool]:
    """Recover live CDP business APIs when post-navigation `since_seq` observed none.

    Typical cause: user was already on the target page (clicking the active menu did not
    re-fire the SPA's list XHR) or CDP attached cold.

    Returns ``(profile, apis_raw, tables, api_choices, did_reload, unsafe_effect)``.
    """
    eff_tab_id = target_tab_id or context_tab_id
    is_secondary = bool(eff_tab_id and context_tab_id and eff_tab_id != context_tab_id)
    if is_secondary and getattr(collector, "read_secondary_browser", None) is None:
        return {}, [], [], [], False, False
    if not is_secondary and collector.read_registered_browser is None:
        return {}, [], [], [], False, False

    async def _probe(since_seq: int = 0) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], bool]:
        args = {"since_seq": since_seq} if since_seq > 0 else {}
        prof: dict[str, Any] = {}
        apis_raw: list[dict[str, Any]] = []
        ok_a = False
        async with collector.browser_read_lock:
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
        eff_url = str(prof.get("url") or live_url or "")
        # Keep only CDP-backed records on the current page route (never stale cross-route or page_tap-only).
        raw_source = apis_raw if (since_seq > 0 and ok_a) else (apis_raw or prof_apis)
        cdp_only = [
            item for item in raw_source
            if isinstance(item, dict)
            and item.get("source") != "page_tap"
            and _same_live_route(item.get("documentUrl") or item.get("document_url"), eff_url)
        ]
        merged = merge_alignments(cdp_only, prof_apis)
        choices = api_catalog(eff_tab_id, merged, referenced_tabs, trial=trial_requested)
        return prof, cdp_only, tbls, choices, ok_a

    # Phase 1: Zero-reload reuse of warm current-route CDP captures.
    try:
        prof, apis_raw, tbls, choices, ok_a = await _probe(0)
    except Exception:
        return {}, [], [], [], False, False
    if any(_is_cdp_business_api(a) for a in choices):
        return prof, apis_raw, tbls, choices, False, False

    # Phase 2: Bounded 1-time safe in-place reload when CDP is cold and policy allows navigation.
    if not allow_reload or not ok_a:
        return prof, apis_raw, tbls, choices, False, False

    if on_status is not None:
        on_status("当前已在目标页，正在刷新页面以获取实时数据接口")
    reload_ok, reload_seq, _reloaded_url, unsafe_effect = await _safe_reload_current_page(
        collector,
        allowed_origins=allowed_origins,
        context_tab_id=context_tab_id,
        target_tab_id=eff_tab_id,
    )
    if unsafe_effect:
        return prof, apis_raw, tbls, choices, True, True
    if not reload_ok:
        return prof, apis_raw, tbls, choices, True, False

    prof, apis_raw, tbls, choices, _ = await _probe(reload_seq)
    if any(_is_cdp_business_api(a) for a in choices):
        return prof, apis_raw, tbls, choices, True, False

    for _ in range(max(0, settle_max_retries)):
        if settle_interval_s > 0:
            await asyncio.sleep(settle_interval_s)
        await collector.check_runtime_access()
        prof, apis_raw, tbls, choices, _ = await _probe(reload_seq)
        if any(_is_cdp_business_api(a) for a in choices):
            break
    return prof, apis_raw, tbls, choices, True, False


async def hydrate_page_tap_api_sources(
    intent: TaskIntent,
    api_choices: list[dict[str, Any]],
    collector: Any,
    *,
    context_tab_id: str,
    referenced_tabs: list[dict[str, Any]],
    allowed_origins: set[str] | list[str],
    live_url: str,
    trial_requested: bool,
    allow_reload: bool,
    settle_max_retries: int = 3,
    settle_interval_s: float = 0.5,
    on_status: Callable[[str], None] | None = None,
    diag_context: dict[str, str] | None = None,
) -> tuple[TaskIntent, list[dict[str, Any]], bool]:
    """Rebind `page_tap`-only paginated API sources to live CDP `reqId` records before execution.

    Prevents `API_RECORD_NOT_FOUND` when a user starts directly on a target page with cold CDP
    (where `window.__genesisApiRing` has `api-*` but CDP `networkRing` is empty).

    Returns ``(updated_intent, updated_api_choices, unsafe_effect)``.
    """
    if intent.route != "data" or not intent.sources or collector.read_registered_browser is None:
        return intent, api_choices, False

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
        if matched_entry is None or not _is_page_tap_only_entry(src, matched_entry):
            continue
        targets.append((idx, src, matched_entry))

    if not targets:
        return intent, api_choices, False

    t0 = time.monotonic()

    async def _list_cdp_apis(since_seq: int = 0) -> tuple[bool, list[dict[str, Any]]]:
        args = {"since_seq": since_seq} if since_seq > 0 else {}
        try:
            async with collector.browser_read_lock:
                ok_a, a_txt = await asyncio.wait_for(
                    collector.read_registered_browser("workbench_list_apis", args),
                    timeout=10.0,
                )
        except Exception:
            return False, []
        if not ok_a:
            return False, []
        a_obj = _parse_json_obj(a_txt)
        raw = a_obj.get("apis")
        return True, [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []

    ok_list, cdp_apis = await _list_cdp_apis(0)
    if not ok_list:
        return intent, api_choices, False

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
    reloaded = False
    if len(rebound_map) < len(targets) and allow_reload:
        if on_status is not None:
            on_status("正在刷新当前页面以建立实时数据采集通道")
        reload_ok, reload_seq, reloaded_url, unsafe_effect = await _safe_reload_current_page(
            collector, allowed_origins=allowed_origins,
        )
        reloaded = True
        if unsafe_effect:
            return intent, api_choices, True
        if reload_ok:
            eff_url = reloaded_url or live_url
            ok_after, fresh_cdp = await _list_cdp_apis(reload_seq)
            if ok_after:
                rebound_map = _try_match_all(fresh_cdp)
            if len(rebound_map) < len(targets):
                for _ in range(max(0, settle_max_retries)):
                    if settle_interval_s > 0:
                        await asyncio.sleep(settle_interval_s)
                    await collector.check_runtime_access()
                    ok_after, fresh_cdp = await _list_cdp_apis(reload_seq)
                    if ok_after:
                        rebound_map = _try_match_all(fresh_cdp)
                        if len(rebound_map) == len(targets):
                            break
            if eff_url != live_url:
                live_url = eff_url

    if not rebound_map:
        return intent, api_choices, False

    new_sources = list(intent.sources)
    fresh_catalog_items: list[dict[str, Any]] = []
    for idx, hit in rebound_map.items():
        old_src = new_sources[idx]
        assert isinstance(old_src, BrowserRead)
        new_req_id = str(hit["reqId"]).strip()
        new_sources[idx] = old_src.model_copy(update={"req_id": new_req_id})
        fresh_catalog_items.append(hit)

    updated_intent = intent.model_copy(update={"sources": new_sources})
    new_catalog_entries = api_catalog(context_tab_id, fresh_catalog_items, referenced_tabs, trial=trial_requested)
    existing_keys = {(item.get("tab_id"), item.get("reqId")) for item in new_catalog_entries}
    merged_choices = [
        *new_catalog_entries,
        *[item for item in api_choices if (item.get("tab_id"), item.get("reqId")) not in existing_keys],
    ]
    ctx = diag_context or {}
    logger.info(
        "[workbench.diag] session=%s turn=%s req=%s stage=cdp_hydrate reason=rebound=%d reloaded=%d ms=%d",
        ctx.get("session", "-"),
        ctx.get("turn", "-"),
        ctx.get("req", "-"),
        len(rebound_map),
        int(reloaded),
        int((time.monotonic() - t0) * 1000),
    )
    return updated_intent, merged_choices, False
