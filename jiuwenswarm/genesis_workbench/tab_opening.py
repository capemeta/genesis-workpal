"""Turn-scoped authorization and native Workbench tab opening receipts."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import ipaddress
import re
import secrets
import time
from typing import Any
from urllib.parse import urlsplit
import uuid

from pydantic import BaseModel, ConfigDict, Field

from jiuwenswarm.genesis_workbench.errors import WorkbenchError

TAB_ID_PATTERN = r"^tab_[a-f0-9]{32}$"
TAB_TOKEN_PATTERN = r"^wbtab_[a-f0-9]{24}$"
_TAB_ID_RE = re.compile(TAB_ID_PATTERN)
_TAB_TOKEN_TTL_S = 30 * 60.0
_MAX_TAB_TOKENS = 16
_MAX_TAB_OPTIONS = 12
_URL_RE = re.compile(r"https?://[^\s<>\x22\x27`，。；！？、“”‘’（）【】]+", re.IGNORECASE)
_NUMERIC_HOST_RE = re.compile(r"^(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*$", re.IGNORECASE)


def validate_open_url(raw: str) -> tuple[str, str] | None:
    """Validate and normalize a single HTTP(S) address eligible for an isolated tab."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > 2048 or "\\" in cleaned or any(ch.isspace() for ch in cleaned):
        return None
    try:
        parts = urlsplit(cleaned)
        scheme = parts.scheme.lower()
        if scheme not in {"http", "https"} or parts.username is not None or parts.password is not None:
            return None
        host = (parts.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if (
            not host
            or "%" in host
            or host == "localhost"
            or host.endswith(".localhost")
            or host in {"metadata", "metadata.google.internal"}
        ):
            return None
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
            if _NUMERIC_HOST_RE.fullmatch(host):
                return None
        if address is not None and (
            address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or address.is_multicast
            or address.is_reserved
        ):
            return None
        port = parts.port
        if port is not None and not 1 <= port <= 65535:
            return None
        default_port = 443 if scheme == "https" else 80
        normalized_port = f":{port}" if port is not None and port != default_port else ""
        host_for_origin = f"[{host}]" if ":" in host else host
        origin = f"{scheme}://{host_for_origin}{normalized_port}"
        return cleaned, origin
    except ValueError:
        return None


def compatible_temporary_origins(origin: str) -> list[str]:
    """Return the primary origin plus safe canonical www./HTTPS redirect siblings."""
    origins = [origin]
    try:
        parts = urlsplit(origin)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        if not host or parts.port is not None:
            return origins
        try:
            ipaddress.ip_address(host)
            return origins
        except ValueError:
            pass
        if "." not in host:
            return origins
        if scheme == "http":
            https_same = f"https://{host}"
            if https_same not in origins:
                origins.append(https_same)
        sibling_host = host[4:] if host.startswith("www.") else f"www.{host}"
        sibling_origin = f"https://{sibling_host}"
        if sibling_origin not in origins:
            origins.append(sibling_origin)
    except ValueError:
        return origins
    return origins


def explicit_web_urls(prompt: str) -> dict[str, str]:
    """Return the literal user-provided addresses eligible for isolated tabs."""
    urls: dict[str, str] = {}
    for match in _URL_RE.finditer(prompt):
        raw = match.group().rstrip(".,;!)]")
        validated = validate_open_url(raw)
        if validated is None:
            continue
        cleaned, origin = validated
        urls[cleaned] = origin
        if len(urls) == 4:
            break
    return urls


class TabOpenReceipt(BaseModel):
    """Reply from the desktop renderer after handling a particular open request."""

    model_config = ConfigDict(extra="forbid")

    wb_session_id: str = Field(min_length=1, max_length=80)
    turn_id: str = Field(pattern=r"^wbt_[a-f0-9]{12}$")
    opening_id: str = Field(pattern=r"^wbo_[a-f0-9]{32}$")
    tab_id: str | None = Field(default=None, pattern=TAB_ID_PATTERN)
    error: str | None = Field(default=None, pattern=r"^(TAB_OPEN_FAILED|AMBIGUOUS_TAB|DESKTOP_REQUIRED)$")


@dataclass(frozen=True)
class PendingTabOpen:
    turn_id: str
    opening_id: str
    future: asyncio.Future[TabOpenReceipt]

    @classmethod
    def create(cls, turn_id: str) -> PendingTabOpen:
        return cls(turn_id, f"wbo_{uuid.uuid4().hex}", asyncio.get_running_loop().create_future())

    def resolve(self, receipt: TabOpenReceipt) -> bool:
        if self.future.done() or (receipt.turn_id, receipt.opening_id) != (self.turn_id, self.opening_id):
            return False
        if (receipt.tab_id is None) == (receipt.error is None):
            raise WorkbenchError(400, "INVALID_TAB_RECEIPT", "工作台打开回执必须包含标签或错误。")
        self.future.set_result(receipt)
        return True


def safe_tab_url_path(raw_url: str | None) -> str:
    """Extract a sanitized URL path (no query string, fragment, or credentials)."""
    text = str(raw_url or "").strip()
    if not text:
        return "/"
    try:
        parts = urlsplit(text)
    except ValueError:
        return "/"
    path = (parts.path or "/").strip()
    if not path.startswith("/"):
        path = f"/{path}"
    path = re.sub(r"[\x00-\x1f\s]+", "", path)
    return path[:120] or "/"


def sanitize_open_tabs(raw_open_tabs: Any, *, limit: int = 16) -> list[dict[str, str]]:
    """Normalize client-reported open workbench tab metadata (untrusted catalog input)."""
    if not isinstance(raw_open_tabs, list):
        return []
    out: list[dict[str, str]] = []
    seen_tab_ids: set[str] = set()
    for item in raw_open_tabs:
        if len(out) >= limit:
            break
        if not isinstance(item, dict):
            continue
        tab_id = str(item.get("tab_id") or "").strip()
        app_id = str(item.get("app_id") or "").strip()
        if not _TAB_ID_RE.fullmatch(tab_id) or not (0 < len(app_id) <= 80):
            continue
        if tab_id in seen_tab_ids:
            continue
        seen_tab_ids.add(tab_id)
        title = str(item.get("title") or app_id).strip()[:120]
        url = str(item.get("url") or "").strip()[:2048]
        entry: dict[str, str] = {"tab_id": tab_id, "app_id": app_id, "title": title}
        if url:
            entry["url"] = url
        out.append(entry)
    return out


@dataclass(frozen=True)
class TabChoiceOption:
    """One server-authoritative tab candidate for AMBIGUOUS_TAB disambiguation."""

    id: str
    tab_id: str
    app_id: str
    app_name: str
    title: str
    url_path: str

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "app_id": self.app_id,
            "app_name": self.app_name,
            "title": self.title,
            "url_path": self.url_path,
        }


@dataclass(frozen=True)
class ResolvedTabChoice:
    """Validated result of consuming a one-time ``tab_choice`` token."""

    app_id: str
    tab_id: str
    app_name: str
    title: str
    original_prompt: str


@dataclass
class _IssuedTabToken:
    token: str
    session_id: str
    turn_id: str
    app_id: str
    app_name: str
    original_prompt: str
    options: dict[str, TabChoiceOption]
    created_at: float = field(default_factory=time.monotonic)
    consumed: bool = False


class TabChoiceTokenStore:
    """Session-scoped one-time token store for ``choose_tab`` disambiguation.

    Mirrors ``NavTokenStore`` security properties:
    - Tokens are one-time, session-bound, TTL-bounded, and server-authoritative
      (``option_id -> tab_id`` never trusts client-forged ``tab_id``).
    - ``_session_pins`` remembers the user's chosen ``tab_id`` per ``app_id`` within the
      session and automatically invalidates if that tab closes, preventing infinite loops
      when a single turn needs to disambiguate 2+ multi-tab apps sequentially.
    """

    def __init__(
        self,
        *,
        ttl_s: float = _TAB_TOKEN_TTL_S,
        max_tokens: int = _MAX_TAB_TOKENS,
        clock: Any = None,
    ) -> None:
        self._ttl_s = float(ttl_s)
        self._max_tokens = int(max_tokens)
        self._clock = clock or time.monotonic
        self._tokens: OrderedDict[str, _IssuedTabToken] = OrderedDict()
        self._session_pins: dict[str, str] = {}

    def _prune(self) -> None:
        now = self._clock()
        expired = [tok for tok, rec in self._tokens.items() if (now - rec.created_at) > self._ttl_s]
        for tok in expired:
            self._tokens.pop(tok, None)
        while len(self._tokens) > self._max_tokens:
            self._tokens.popitem(last=False)

    def lookup_pinned_tab(self, app_id: str, live_open_tab_ids: set[str]) -> str | None:
        """Return a session-pinned ``tab_id`` for ``app_id`` if it is still open."""
        pinned = self._session_pins.get(app_id)
        if not pinned:
            return None
        if pinned in live_open_tab_ids:
            return pinned
        self._session_pins.pop(app_id, None)
        return None

    def pin_tab(self, app_id: str, tab_id: str) -> None:
        if app_id and _TAB_ID_RE.fullmatch(tab_id):
            self._session_pins[app_id] = tab_id

    def unpin_tab(self, app_id: str, tab_id: str | None = None) -> None:
        """Clear a session pin for ``app_id`` (optionally only when matching ``tab_id``)."""
        if not app_id:
            return
        if tab_id is None or self._session_pins.get(app_id) == tab_id:
            self._session_pins.pop(app_id, None)

    def issue(
        self,
        *,
        session_id: str,
        turn_id: str,
        app_id: str,
        app_name: str,
        original_prompt: str,
        candidates: list[TabChoiceOption],
    ) -> dict[str, Any] | None:
        """Mint a one-time ``tab_token`` when an app has >= 2 open authorized tabs."""
        self._prune()
        option_map: dict[str, TabChoiceOption] = {}
        wire_options: list[dict[str, Any]] = []
        seen_tab_ids: set[str] = set()
        idx = 0
        for cand in candidates[:_MAX_TAB_OPTIONS]:
            if not _TAB_ID_RE.fullmatch(cand.tab_id) or cand.tab_id in seen_tab_ids:
                continue
            seen_tab_ids.add(cand.tab_id)
            idx += 1
            opt_id = f"topt_{idx}"
            bound = TabChoiceOption(
                id=opt_id,
                tab_id=cand.tab_id,
                app_id=cand.app_id[:80],
                app_name=cand.app_name[:80],
                title=cand.title[:120],
                url_path=safe_tab_url_path(cand.url_path),
            )
            option_map[opt_id] = bound
            wire_options.append(bound.to_wire_dict())
        if len(wire_options) < 2:
            return None
        token = f"wbtab_{secrets.token_hex(12)}"
        self._tokens[token] = _IssuedTabToken(
            token=token,
            session_id=session_id,
            turn_id=turn_id,
            app_id=app_id[:80],
            app_name=app_name[:80],
            original_prompt=str(original_prompt or ""),
            options=option_map,
            created_at=self._clock(),
        )
        self._prune()
        return {
            "action": "choose_tab",
            "question_key": "workbenchPlan.ambiguousTab",
            "tab_token": token,
            "target_app_id": app_id[:80],
            "target_app_name": app_name[:80],
            "tab_options": wire_options,
            "original_prompt": str(original_prompt or ""),
        }

    def consume(
        self,
        *,
        token: str,
        option_id: str,
        session_id: str,
    ) -> ResolvedTabChoice | None:
        """Atomically consume a one-time ``tab_token`` and pin the chosen tab in session."""
        self._prune()
        record = self._tokens.get(token)
        if record is None or record.consumed or record.session_id != session_id:
            return None
        selected = record.options.get(option_id)
        if selected is None:
            return None
        record.consumed = True
        self._session_pins[selected.app_id] = selected.tab_id
        return ResolvedTabChoice(
            app_id=selected.app_id,
            tab_id=selected.tab_id,
            app_name=selected.app_name,
            title=selected.title,
            original_prompt=record.original_prompt,
        )
