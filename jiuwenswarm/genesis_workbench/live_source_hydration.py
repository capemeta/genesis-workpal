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
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import uuid4

from .navigation.policy import is_framework_meta_api
from .recipe_freshness import normalize_api_pathname, normalize_page_route
from .task_planning import BrowserRead, TaskIntent, api_catalog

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


@dataclass(frozen=True)
class ReloadResult:
    """Only a verified receipt carries a cursor for subsequent reads."""

    ok: bool = False
    unsafe_effect: bool = False
    seq: int = 0
    url: str = ""
    new_list_apis: int = 0


def _reload_receipt(raw_ok: bool, raw_txt: str, allowed_origins: set[str] | list[str]) -> ReloadResult:
    payload = _parse_json_obj(raw_txt)
    unknown = ReloadResult(unsafe_effect=True)
    if payload.get("unsafe_effect", False) is not False:
        return unknown
    if payload.get("ok") is False:
        # Only these host rejections are known to precede page.reload().
        if "nav_start_seq" in payload or payload.get("reloaded", False) is not False:
            return unknown
        if payload.get("error") in ("READ_ONLY_POLICY_BLOCKED", "WORKBENCH_PAGE_OUTSIDE_SCOPE") or (
            payload.get("unsafe_effect") is False
            and payload.get("error") in ("RELOAD_OBSERVATION_UNAVAILABLE", "RELOAD_CANCELLED")
        ):
            return ReloadResult()
        return unknown
    seq = payload.get("nav_start_seq")
    url = payload.get("url")
    if (
        raw_ok is not True or payload.get("ok") is not True or payload.get("error")
        or payload.get("reloaded", True) is not True
        or type(seq) is not int or not 0 < seq <= 2**53 - 1
        or not isinstance(url, str) or _origin_of(url) not in {o.lower() for o in allowed_origins if o}
    ):
        return unknown
    count = payload.get("new_list_apis")
    return ReloadResult(ok=True, seq=seq, url=url, new_list_apis=count if type(count) is int and count >= 0 else 0)


async def safe_reload_current_page(
    collector: Any,
    *,
    allowed_origins: set[str] | list[str],
    context_tab_id: str | None = None,
    target_tab_id: str | None = None,
) -> ReloadResult:
    """Use only a host-owned operation. No production view currently provides one."""
    reload_target = getattr(collector, "protected_reload", None)
    if not callable(reload_target) or not allowed_origins or not context_tab_id or collector.check_runtime_access is None:
        return ReloadResult()
    async with collector.browser_read_lock:
        await collector.check_runtime_access()
        if (
            collector.protected_reload is not reload_target
            or collector.exec_mode != "guided_auto"
            or not {"navigate", "read_api_data"}.issubset(collector.runtime_permissions)
            or collector.pending_effects
        ):
            return ReloadResult()
        try:
            raw_ok, raw_txt = await asyncio.wait_for(
                reload_target(target_tab_id or context_tab_id),
                timeout=25.0,
            )
            return _reload_receipt(raw_ok, raw_txt, allowed_origins)
        except asyncio.CancelledError:
            collector.pending_effects.append({
                "operation_id": f"reload_{uuid4().hex[:6]}",
                "tool": "workbench_reload_current_page",
                "tab_id": target_tab_id or context_tab_id or "",
            })
            raise
        except Exception:
            return ReloadResult(unsafe_effect=True)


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
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], bool, bool]:
    """Recover live CDP business APIs when post-navigation `since_seq` observed none.

    Typical cause: user was already on the target page (clicking the active menu did not
    re-fire the SPA's list XHR) or CDP attached cold.

    Returns ``(profile, apis_raw, tables, api_choices, did_reload, unsafe_effect)``.
    """
    eff_tab_id = target_tab_id or context_tab_id
    if not context_tab_id or not allowed_origins:
        return {}, [], [], [], False, False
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
            eff_url = str(prof.get("url") or live_url or "")
            if (
                not ok_p or prof.get("error") or prof.get("ok") is False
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
        raw_source = apis_raw if since_seq > 0 else (apis_raw or prof_apis)
        cdp_only = [
            item for item in raw_source
            if isinstance(item, dict)
            and not is_page_tap_only_entry(item)
            and _same_live_route(item.get("documentUrl") or item.get("document_url"), eff_url)
        ]
        merged = merge_alignments(cdp_only, prof_apis)
        references = [ref for ref in referenced_tabs if ref.get("tab_id") != eff_tab_id]
        choices = api_catalog(eff_tab_id, merged, references, trial=trial_requested)
        return prof, cdp_only, tbls, choices, ok_a

    # Phase 1: Zero-reload reuse of warm current-route CDP captures.
    try:
        prof, apis_raw, tbls, choices, ok_a = await _probe(0)
    except Exception:
        return {}, [], [], [], False, False
    if has_target_business_api(choices, eff_tab_id):
        return prof, apis_raw, tbls, choices, False, False

    if trial_requested or not allow_reload or not ok_a:
        return prof, apis_raw, tbls, choices, False, False

    receipt = await safe_reload_current_page(
        collector,
        allowed_origins=allowed_origins,
        context_tab_id=context_tab_id,
        target_tab_id=eff_tab_id,
    )
    if receipt.unsafe_effect:
        return prof, apis_raw, tbls, choices, True, True
    if not receipt.ok:
        return prof, apis_raw, tbls, choices, False, False

    prof, apis_raw, tbls, choices, _ = await _probe(receipt.seq)
    if has_target_business_api(choices, eff_tab_id):
        return prof, apis_raw, tbls, choices, True, False

    for _ in range(max(0, settle_max_retries)):
        if settle_interval_s > 0:
            await asyncio.sleep(settle_interval_s)
        await collector.check_runtime_access()
        prof, apis_raw, tbls, choices, _ = await _probe(receipt.seq)
        if has_target_business_api(choices, eff_tab_id):
            break
    return prof, apis_raw, tbls, choices, True, False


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
    settle_max_retries: int = 3,
    settle_interval_s: float = 0.5,
    diag_context: dict[str, str] | None = None,
) -> tuple[TaskIntent, list[dict[str, Any]], bool]:
    """Rebind `page_tap`-only paginated API sources to live CDP `reqId` records before execution.

    Prevents `API_RECORD_NOT_FOUND` when a user starts directly on a target page with cold CDP
    (where `window.__genesisApiRing` has `api-*` but CDP `networkRing` is empty).

    Returns ``(updated_intent, updated_api_choices, unsafe_effect)``.
    """
    if (intent.route != "data" or not intent.sources or collector.read_registered_browser is None
            or not context_tab_id or _origin_of(live_url) not in allowed_origins):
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
        if matched_entry is None or not is_page_tap_only_entry(matched_entry):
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
    if len(rebound_map) < len(targets) and allow_reload and not trial_requested:
        receipt = await safe_reload_current_page(
            collector, allowed_origins=allowed_origins, context_tab_id=context_tab_id,
        )
        reloaded = receipt.ok
        if receipt.unsafe_effect:
            return intent, api_choices, True
        if receipt.ok:
            # Rebinding is document-scoped, even when the new observation fails.
            rebound_map.clear()
            api_choices = [item for item in api_choices if item.get("tab_id") != context_tab_id]
            live_url = receipt.url
            ok_after, fresh_cdp = await _list_cdp_apis(receipt.seq)
            if ok_after:
                rebound_map = _try_match_all(fresh_cdp)
            if len(rebound_map) < len(targets):
                for _ in range(max(0, settle_max_retries)):
                    if settle_interval_s > 0:
                        await asyncio.sleep(settle_interval_s)
                    await collector.check_runtime_access()
                    ok_after, fresh_cdp = await _list_cdp_apis(receipt.seq)
                    if ok_after:
                        rebound_map = _try_match_all(fresh_cdp)
                        if len(rebound_map) == len(targets):
                            break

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
    new_catalog_entries = api_catalog(context_tab_id, fresh_catalog_items, [], trial=trial_requested)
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
