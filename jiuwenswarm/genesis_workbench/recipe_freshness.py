"""Query freshness, Hash business routing, and unified live-API selection for Observed Recipes (Round 4A).

Implements §7.1–7.4 and G4-01..G4-12:
- Separates page route canonicalization (preserving SPA business hash routes like `#/orders`,
  ignoring plain in-page anchors like `#section-1`, rejecting unknown/ambiguous hashes) from API pathname normalization.
- Canonical query scope digesting inspired by Skyvern `_canonical_url` (preserving empty/bare flags,
  repeated values, sort params; redacting known tracking nonces; excluding pagination params).
- Single pure selection decision (`select_live_api_for_recipe`) shared by both direct recipe run
  and assistant callable-flow proxy invocation, preventing out-of-order late responses, unverified
  empty fallbacks, cross-tab/document/query leaks, and unauthorized full-scope downgrades.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any, Literal
from urllib.parse import urlsplit

_NONCE_PARAM_NAMES = frozenset({
    "_", "_t", "t", "ts", "timestamp", "nocache", "cachebust", "_csrf", "csrf", "nonce", "rnd", "rand",
})
_PAGINATION_PARAM_NAMES = frozenset({
    "page", "pagenum", "pageno", "pageindex", "current", "currentpage", "p",
    "pagesize", "limit", "per_page", "perpage", "size", "rows",
    "offset", "skip", "cursor", "after", "next_cursor", "nextcursor",
})
_SORT_PARAM_NAMES = frozenset({
    "sort", "sortby", "sort_by", "orderby", "order_by", "order", "dir", "direction", "asc", "desc",
})
_BUSINESS_HASH_RE = re.compile(r"^#!?(/[A-Za-z0-9._~:/@-]{1,220})$")
_PLAIN_ANCHOR_RE = re.compile(r"^#[A-Za-z][A-Za-z0-9_-]{0,63}$")
_DYNAMIC_NUM_SEG_RE = re.compile(r"^\d{3,}$")
_DYNAMIC_UUID_SEG_RE = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,64})$",
    re.IGNORECASE,
)

SelectionStatus = Literal[
    "matched",
    "verified_empty",
    "pending",
    "scope_unverified",
    "stale",
    "schema_drift",
    "ambiguous_field",
    "permission_denied",
]


@dataclass(frozen=True)
class PageRouteInfo:
    """Normalized page route preserving SPA business hash routes while separating anchors & unknown hashes."""

    base_path: str
    hash_route: str
    route_key: str
    template_key: str
    hash_kind: Literal["none", "business_hash", "anchor", "unknown"]
    has_dynamic_segment: bool = False


def normalize_api_pathname(raw_url: str | None) -> str:
    """Normalize an API pathname only (strips scheme, host, query, fragment)."""
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
        path = parsed.path or ""
    except ValueError:
        path = text.split("?", 1)[0].split("#", 1)[0]
    clean = "/" + path.strip("/") if path.strip("/") else "/"
    return clean[:240]


def _templatize_route_segments(route_path: str) -> tuple[str, bool]:
    parts = [p for p in route_path.split("/") if p]
    if not parts:
        return "/", False
    changed = False
    out: list[str] = []
    for seg in parts:
        if _DYNAMIC_NUM_SEG_RE.fullmatch(seg) or _DYNAMIC_UUID_SEG_RE.fullmatch(seg):
            out.append("{id}")
            changed = True
        else:
            out.append(seg)
    return "/" + "/".join(out), changed


def normalize_page_route(raw_url: str | None) -> PageRouteInfo:
    """Extract normalized page route distinguishing business SPA hash routes from anchors and unknown hashes (G4-01)."""
    text = str(raw_url or "").strip()
    if not text:
        return PageRouteInfo("", "", "", "", "none", False)
    try:
        parsed = urlsplit(text)
        raw_path = parsed.path or ""
        raw_frag = parsed.fragment or ""
    except ValueError:
        head, _, raw_frag = text.partition("#")
        raw_path = head.split("?", 1)[0]

    base_clean = "/" + raw_path.strip("/") if raw_path.strip("/") else "/"
    base_clean = base_clean[:240]
    base_tpl, base_dyn = _templatize_route_segments(base_clean)

    if not raw_frag:
        return PageRouteInfo(base_clean, "", base_clean, base_tpl, "none", base_dyn)

    frag_with_hash = "#" + raw_frag
    # Strip query string attached inside SPA hash route (e.g. #/orders?status=paid -> #/orders)
    # ONLY when hash starts with #/ or #!/; keep non-business fragments strict.
    if frag_with_hash.startswith(("#/", "#!/")):
        frag_route_part = frag_with_hash.split("?", 1)[0]
        m = _BUSINESS_HASH_RE.fullmatch(frag_route_part)
        if not m:
            return PageRouteInfo(base_clean, "", "", "", "unknown", False)
        raw_hash_path = "/" + m.group(1).strip("/") if m.group(1).strip("/") else "/"
        hash_tpl, hash_dyn = _templatize_route_segments(raw_hash_path)
        route_key = f"{base_clean}#{raw_hash_path}"[:240]
        template_key = f"{base_tpl}#{hash_tpl}"[:240]
        return PageRouteInfo(
            base_clean,
            raw_hash_path,
            route_key,
            template_key,
            "business_hash",
            base_dyn or hash_dyn,
        )

    if _PLAIN_ANCHOR_RE.fullmatch(frag_with_hash):
        return PageRouteInfo(base_clean, "", base_clean, base_tpl, "anchor", base_dyn)

    return PageRouteInfo(base_clean, "", "", "", "unknown", False)


def page_route_matches_recipe(
    *,
    recipe_route_template: str | None,
    recipe_target_url_path: str | None,
    current_page_url: str | None,
) -> tuple[bool, str | None, PageRouteInfo]:
    """Compare live page route against recipe route template (v2) or target_url_path (v1) (G4-01, G4-09)."""
    live = normalize_page_route(current_page_url)
    if live.hash_kind == "unknown":
        return False, "unknown_hash_route", live

    expected_raw = str(recipe_route_template or "").strip() or str(recipe_target_url_path or "").strip()
    if not expected_raw:
        return True, None, live
    if not current_page_url:
        return False, "page_route_unknown", live

    expected = normalize_page_route(expected_raw)
    if expected.hash_kind == "unknown":
        return False, "unknown_hash_route", live

    # If recipe specifies a business hash route, live page MUST have matching template_key (and same base path).
    if expected.hash_kind == "business_hash":
        if live.hash_kind != "business_hash":
            return False, "page_path_mismatch", live
        if live.template_key != expected.template_key:
            return False, "page_path_mismatch", live
        return True, None, live

    # Legacy v1 recipe without hash route: if live page has a business hash route that v1 cannot distinguish,
    # require explicit rebind when base_path is a generic SPA shell like / or /index!
    if live.hash_kind == "business_hash" and not str(recipe_route_template or "").strip():
        if live.base_path in {"/", "/index", "/index.html"}:
            return False, "hash_route_rebind_required", live
    if live.base_path != expected.base_path and live.template_key != expected.template_key:
        return False, "page_path_mismatch", live
    return True, None, live


def canonical_query_scope_digest(
    raw_url: str | None,
    *,
    page_param: str | None = None,
) -> tuple[str, str]:
    """Compute canonical (query_scope_digest, sort_signature) preserving empty/bare/repeated values (G4-07).

    Never returns raw sensitive values; returns SHA-256 digests suitable only for equality comparison.
    """
    text = str(raw_url or "").strip()
    if not text:
        empty_d = hashlib.sha256(b"[]").hexdigest()[:32]
        return empty_d, ""
    try:
        parsed = urlsplit(text)
        query_str = parsed.query or ""
        # Also inspect query string inside SPA hash route (e.g. #/orders?status=paid)
        if not query_str and "#" in text and "?" in parsed.fragment:
            query_str = parsed.fragment.split("?", 1)[1]
    except ValueError:
        query_str = ""

    skip_page = set(_PAGINATION_PARAM_NAMES)
    if isinstance(page_param, str) and page_param.strip():
        skip_page.add(page_param.strip().lower())

    scope_triples: list[tuple[str, str, bool]] = []
    sort_pairs: list[tuple[str, str]] = []
    for seg in query_str.split("&"):
        if not seg:
            continue
        if "=" in seg:
            k, _, v = seg.partition("=")
            has_eq = True
        else:
            k, v, has_eq = seg, "", False
        k_low = k.lower()
        if k_low in skip_page:
            continue
        if k_low in _NONCE_PARAM_NAMES:
            # Keep empty vs non-empty nonce distinction like Skyvern _canonical_url, redact non-empty value.
            val = "__NONCE__" if v else ""
            scope_triples.append((k, val, has_eq))
            continue
        if k_low in _SORT_PARAM_NAMES:
            sort_pairs.append((k_low, v))
        scope_triples.append((k, v, has_eq))

    # Preserve order for duplicate keys by stable sort on lowercased key only (Python sort is Timsort = stable!).
    scope_triples.sort(key=lambda item: item[0].lower())
    raw_scope = json.dumps(scope_triples, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    raw_sort = json.dumps(sort_pairs, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    scope_digest = hashlib.sha256(raw_scope).hexdigest()[:32]
    sort_sig = hashlib.sha256(raw_sort).hexdigest()[:16] if sort_pairs else ""
    return scope_digest, sort_sig


@dataclass(frozen=True)
class RecipeSelectionDecision:
    """Unified pure selection result shared by direct recipe run and assistant proxy invocation (§7.2–7.4)."""

    status: SelectionStatus
    reason: str | None = None
    matched_api: dict[str, Any] | None = None
    route_key: str = ""
    query_generation: int | None = None
    document_generation: int | None = None
    query_scope_digest: str | None = None
    ambiguous_columns: tuple[str, ...] = ()
    diagnostic: dict[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return self.status == "matched" and self.matched_api is not None


def select_live_api_for_recipe(
    recipe: Any,
    api_choices: list[dict[str, Any]],
    context_tab_id: str | None,
    *,
    current_page_url: str | None = None,
    exec_mode: str | None = None,
    runtime_permissions: set[str] | frozenset[str] | None = None,
    require_ai_callable: bool = False,
    expected_document_generation: int | None = None,
    current_query_generation: int | None = None,
    expected_scope_filters: dict[str, str] | None = None,
    catalog_truncated: bool = False,
    in_flight_query: bool = False,
) -> RecipeSelectionDecision:
    """Single pure decision function for BOTH direct run and assistant proxy invocation (G4-01..12).

    Returns matched_api ONLY when status == "matched"; never returns an old/stale API on any non-matched status.
    """
    # 1. Permission & ai_callable check FIRST (G4-10)
    if require_ai_callable and not getattr(recipe, "ai_callable", True):
        return RecipeSelectionDecision(status="permission_denied", reason="WORKBENCH_REPLAY_NOT_ALLOWED")
    if exec_mode is not None and runtime_permissions is not None and getattr(recipe, "full_scope", False):
        if exec_mode != "guided_auto" or "fetch_paginated" not in runtime_permissions:
            return RecipeSelectionDecision(status="permission_denied", reason="FULL_SCOPE_PERMISSION_REQUIRED")

    # 2. Route identity check BEFORE inspecting API candidates (G4-01, G4-09)
    route_ok, route_err, route_info = page_route_matches_recipe(
        recipe_route_template=getattr(recipe, "target_route_template", None),
        recipe_target_url_path=getattr(recipe, "target_url_path", None),
        current_page_url=current_page_url,
    )
    if not route_ok:
        return RecipeSelectionDecision(
            status="scope_unverified" if route_err in {"unknown_hash_route", "hash_route_rebind_required", "page_route_unknown"} else "stale",
            reason=route_err,
            route_key=route_info.route_key,
        )

    if in_flight_query:
        return RecipeSelectionDecision(status="pending", reason="query_in_flight", route_key=route_info.route_key)

    if not api_choices:
        return RecipeSelectionDecision(status="scope_unverified", reason="no_live_apis", route_key=route_info.route_key)

    # 3. Filter candidates strictly within trusted tab, document, initiation, path, and scope boundaries
    target_path = normalize_api_pathname(getattr(recipe, "api_url_path", ""))
    recipe_items_path = str(getattr(recipe, "items_path", "") or "")
    path_matches: list[dict[str, Any]] = []
    stale_seen = False
    unattributed_seen = False

    for api in api_choices:
        if not isinstance(api, dict):
            continue
        if context_tab_id and api.get("tab_id") and api.get("tab_id") != context_tab_id:
            continue
        if normalize_api_pathname(str(api.get("urlPath") or "")) != target_path:
            continue
        if recipe_items_path and api.get("itemsPath") and str(api.get("itemsPath")) != recipe_items_path:
            continue
        # G4-12: Reject responses explicitly flagged as missing initiation attribution.
        if api.get("source") == "page_tap" and getattr(recipe, "full_scope", False):
            # A page tap explains the missing capture but authorizes neither replay nor reload.
            path_matches.append(api)
            continue
        if api.get("source") == "page_tap" or api.get("initiationVerified") is False:
            unattributed_seen = True
            continue
        if api.get("currentQuery") is False:
            stale_seen = True
            continue
        if any(k in api for k in ("documentGeneration", "queryGeneration", "startSeq")) and api.get("initiationVerified") is not True:
            unattributed_seen = True
            continue
        # G4-04 / G4-03: Reject cross-document or stale query-generation responses.
        api_doc_gen = api.get("documentGeneration")
        if expected_document_generation is not None and api_doc_gen != expected_document_generation:
            stale_seen = True
            continue
        api_qgen = api.get("queryGeneration")
        if current_query_generation is not None and api_qgen != current_query_generation:
            stale_seen = True
            continue
        # G4-07: If recipe uses fixed_constraints (or caller requires explicit scope_filters), verify match!
        req_fixed = getattr(recipe, "fixed_scope_filters", None) if getattr(recipe, "scope_mode", "follow_current") == "fixed_constraints" else None
        effective_expected_filters = expected_scope_filters if expected_scope_filters is not None else req_fixed
        if effective_expected_filters is not None:
            api_filters = api.get("scopeFilters")
            expected_hash = hashlib.sha256(json.dumps(
                sorted(effective_expected_filters.items()), ensure_ascii=False, separators=(",", ":"),
            ).encode()).hexdigest()
            if api.get("fixedFiltersDigest") != expected_hash and api_filters != effective_expected_filters:
                stale_seen = True
                continue
        path_matches.append(api)

    if not path_matches:
        if unattributed_seen:
            return RecipeSelectionDecision(status="scope_unverified", reason="initiation_unverified", route_key=route_info.route_key)
        if stale_seen:
            return RecipeSelectionDecision(status="stale", reason="stale_query_generation", route_key=route_info.route_key)
        return RecipeSelectionDecision(status="scope_unverified", reason="api_path_changed", route_key=route_info.route_key)

    if getattr(recipe, "full_scope", False):
        candidates = [
            api for api in path_matches
            if api.get("source") != "page_tap"
            and api.get("paginatable") is not False
            and str(api.get("method") or "GET").upper() == "GET"
        ]
        if not candidates:
            return RecipeSelectionDecision(status="scope_unverified", reason="api_not_paginatable", route_key=route_info.route_key)
    else:
        candidates = path_matches

    # G4-05: Truncated discovery catalog cannot prove uniqueness unless candidate carries verified initiation & current query gen.
    if catalog_truncated:
        verified_cands = [
            c for c in candidates
            if c.get("initiationVerified") is True
            and (current_query_generation is None or c.get("queryGeneration") == current_query_generation)
        ]
        if not verified_cands:
            return RecipeSelectionDecision(status="scope_unverified", reason="catalog_truncated_unverified", route_key=route_info.route_key)
        candidates = verified_cands

    # G4-03: Rank by (queryGeneration, startSeq, seq) — NEVER let a slow older query with higher response seq beat a newer startSeq!
    def _freshness_rank(api: dict[str, Any]) -> tuple[int, int, int]:
        qgen = int(api.get("queryGeneration") or 0)
        start_seq = int(api.get("startSeq") or 0)
        resp_seq = int(api.get("seq") or 0)
        return (qgen, start_seq, resp_seq)

    matched = max(candidates, key=_freshness_rank)
    req_id = str(matched.get("reqId") or "").strip()
    if not req_id:
        return RecipeSelectionDecision(status="scope_unverified", reason="missing_req_id", route_key=route_info.route_key)

    # 4. Separate verified_empty from unverified empty (G4-02, G4-10)
    item_count = matched.get("itemCount")
    total_count = matched.get("totalCount")
    if type(item_count) is not int or item_count < 0 or matched.get("status") not in (None, 200):
        return RecipeSelectionDecision(status="scope_unverified", reason="query_result_unverified")
    if item_count == 0:
        has_verified_empty = (
            type(total_count) is int and total_count == 0 and matched.get("status") == 200
            and matched.get("initiationVerified") is True and matched.get("verifiedEmpty") is True
            and not matched.get("totalConflict") and not matched.get("schemaTruncated")
        )
        if has_verified_empty:
            return RecipeSelectionDecision(
                status="verified_empty",
                reason="verified_empty_scope",
                matched_api=None,
                route_key=route_info.route_key,
                query_generation=matched.get("queryGeneration"),
                document_generation=matched.get("documentGeneration"),
                query_scope_digest=matched.get("queryScopeDigest"),
                diagnostic={"req_id": req_id, "item_count": 0, "total_count": 0},
            )
        return RecipeSelectionDecision(
            status="scope_unverified",
            reason="query_result_unverified",
            route_key=route_info.route_key,
            diagnostic={"req_id": req_id, "item_count": 0},
        )

    # 5. Field, scalar type, truncation, and ambiguity checks (G4-06)
    required_cols = recipe.required_columns() if callable(getattr(recipe, "required_columns", None)) else []
    non_scalar = {str(k) for k in (matched.get("nonScalarKeys") or []) if isinstance(k, str)}
    for col in required_cols:
        if col in non_scalar:
            return RecipeSelectionDecision(
                status="schema_drift",
                reason=f"non_scalar_field:{col}",
                route_key=route_info.route_key,
            )

    sample_keys = [str(k) for k in (matched.get("sampleKeys") or []) if isinstance(k, str)]
    truncated = bool(matched.get("schemaTruncated"))
    if required_cols and truncated:
        # G4-06: Incomplete structure sample cannot auto-pass OR falsely claim missing field!
        key_set = set(sample_keys)
        if any(col not in key_set for col in required_cols):
            return RecipeSelectionDecision(
                status="scope_unverified",
                reason="schema_sample_truncated",
                route_key=route_info.route_key,
            )

    if sample_keys:
        key_set = set(sample_keys)
        missing = [col for col in required_cols if col not in key_set]
        if missing:
            # Check if ambiguous same-display-label candidate columns exist (hands off to G-3 in 4B!)
            field_labels = getattr(recipe, "field_labels", None) or {}
            col_labels = matched.get("columnLabels") if isinstance(matched.get("columnLabels"), dict) else {}
            for miss_col in missing:
                want_label = str(field_labels.get(miss_col) or "").strip()
                if want_label and col_labels:
                    ambig = tuple(k for k, lbl in col_labels.items() if str(lbl).strip() == want_label and k in key_set)
                    if len(ambig) >= 2:
                        return RecipeSelectionDecision(
                            status="ambiguous_field",
                            reason=f"ambiguous_display_column:{want_label}",
                            route_key=route_info.route_key,
                            ambiguous_columns=ambig,
                        )
            return RecipeSelectionDecision(
                status="schema_drift",
                reason=f"missing_fields:{','.join(missing[:4])}",
                route_key=route_info.route_key,
            )

    return RecipeSelectionDecision(
        status="matched",
        reason=None,
        matched_api=matched,
        route_key=route_info.route_key,
        query_generation=matched.get("queryGeneration"),
        document_generation=matched.get("documentGeneration"),
        query_scope_digest=matched.get("queryScopeDigest"),
        diagnostic={
            "req_id": req_id,
            "query_generation": matched.get("queryGeneration"),
            "start_seq": matched.get("startSeq"),
            "seq": matched.get("seq"),
        },
    )
