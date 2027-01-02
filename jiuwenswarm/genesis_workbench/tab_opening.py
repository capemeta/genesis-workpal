"""Turn-scoped authorization and native Workbench tab opening receipts."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import ipaddress
import re
import secrets
import time
from typing import Any, Iterable, Literal
from urllib.parse import parse_qsl, unquote, urlsplit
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

# Well-known public websites and search engines recognized for fast routing and user-anchor matching.
# Tuple format: (canonical_url, display_label, root_domain, aliases_lowercase)
_KNOWN_EXTERNAL_SITES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("https://www.baidu.com", "百度", "baidu.com", ("百度", "baidu", "baidu.com")),
    ("https://www.google.com", "Google", "google.com", ("谷歌", "google", "google.com")),
    ("https://www.bing.com", "必应", "bing.com", ("必应", "bing", "bing.com")),
    ("https://www.sogou.com", "搜狗", "sogou.com", ("搜狗", "sogou", "sogou.com")),
    ("https://github.com", "GitHub", "github.com", ("github", "github.com")),
    ("https://gitee.com", "Gitee", "gitee.com", ("gitee", "码云", "gitee.com")),
    ("https://www.zhihu.com", "知乎", "zhihu.com", ("知乎", "zhihu", "zhihu.com")),
    ("https://zh.wikipedia.org", "维基百科", "wikipedia.org", ("维基百科", "wikipedia", "wikipedia.org")),
    ("https://www.bilibili.com", "哔哩哔哩", "bilibili.com", ("哔哩哔哩", "b站", "bilibili", "bilibili.com")),
    ("https://www.douban.com", "豆瓣", "douban.com", ("豆瓣", "douban", "douban.com")),
    ("https://weibo.com", "微博", "weibo.com", ("微博", "weibo", "weibo.com")),
    ("https://www.csdn.net", "CSDN", "csdn.net", ("csdn", "csdn.net")),
    ("https://juejin.cn", "掘金", "juejin.cn", ("掘金", "juejin", "juejin.cn")),
)

_EXTERNAL_ACTION_VERB_RE = re.compile(
    r"(?:打开|访问|进入|前往|跳转|上|去|用|在).{0,6}(?:百度|谷歌|必应|搜狗|知乎|维基百科|哔哩哔哩|b站|豆瓣|微博|码云|掘金|"
    r"\b(?:baidu|google|bing|sogou|github|gitee|zhihu|wikipedia|bilibili|douban|weibo|csdn|juejin)\b)"
    r"|(?:百度|谷歌|必应|搜狗|知乎|github|gitee|csdn|掘金).{0,4}(?:搜索|搜一下|搜下|搜|查一下|查下|查找|查|看看|看下|找)"
    r"|\b(?:open|visit|go\s+to|search(?:\s+on)?)\s+(?:baidu|google|bing|sogou|github|gitee|zhihu|wikipedia)\b",
    re.IGNORECASE,
)

_CURRENT_APP_OR_HYBRID_RE = re.compile(
    r"(?:当前页|当前页面|本页|当前系统|这个系统|本系统|平台内|系统内|应用内|"
    r"对账|核对|对比|预填|填报|表单|上一步|上一轮|重新导出|修改图表|改按|已采集|数据集|"
    r"current\s+page|current\s+app|reconcile|prefill)",
    re.IGNORECASE,
)

_FOLLOWUP_TEMP_TAB_RE = re.compile(
    r"(?:(?:点开|打开|进入|查看|看下|看看|点击).{0,6}第\s*[一二三四五六七八九十\d]+\s*(?:条|个|项|篇|页)"
    r"|(?:刚才|刚刚|前面|上面).{0,6}(?:打开的|临时|网页|标签|百度|谷歌|必应|搜索)"
    r"|(?:换个词|继续|再).{0,4}(?:搜一下|搜下|搜索|查一下|查下))",
    re.IGNORECASE,
)

_BENIGN_QUERY_PARAM_VALUES: frozenset[str] = frozenset({
    "utf-8", "utf8", "gbk", "gb2312", "zh", "zh-cn", "zh_cn", "en", "en-us", "en_us",
    "true", "false", "asc", "desc", "web", "news", "all", "relevance", "time", "date",
})
_BENIGN_SHORT_NUM_RE = re.compile(r"^\d{1,5}$")
_OPAQUE_BLOB_RE = re.compile(r"^[A-Za-z0-9+/_=-]{28,}$")


@dataclass(frozen=True)
class ExternalWebFastRoute:
    """Deterministic fast-route descriptor for unambiguous external web/search turns."""

    site_label: str
    url_hint: str
    explicit_url: bool = False
    followup_temp_tab: bool = False


@dataclass(frozen=True)
class ExternalOpenGuardDecision:
    """Deterministic security guard verdict for opening an external URL tab."""

    decision: Literal["allow", "confirm"]
    reason_code: str = ""
    reason_message: str = ""


def _normalize_origin_set(origins: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for raw in origins:
        validated = validate_open_url(str(raw or ""))
        if validated is None:
            continue
        _, origin = validated
        for cand in compatible_temporary_origins(origin):
            out.add(cand.lower())
    return out


def _host_matches_root(host: str, root_domain: str) -> bool:
    clean_host = host.lower().rstrip(".")
    clean_root = root_domain.lower().rstrip(".")
    return clean_host == clean_root or clean_host.endswith(f".{clean_root}")


def detect_external_web_fast_route(
    prompt: str,
    *,
    allowed_origins: Iterable[str] = (),
    mentioned_apps: Iterable[Any] = (),
    referenced_tabs: Iterable[Any] = (),
    has_attachments: bool = False,
    has_session_temp_tabs: bool = False,
) -> ExternalWebFastRoute | None:
    """Detect pure external-web / search requests that can bypass heavy Stage-1 data planning.

    Returns ``None`` whenever the request mentions workspace apps/tabs, attachments,
    or current-system / hybrid data work so Stage-1 planning keeps full control.
    """
    text = str(prompt or "").strip()
    if not text or has_attachments or any(True for _ in mentioned_apps) or any(True for _ in referenced_tabs):
        return None
    if _CURRENT_APP_OR_HYBRID_RE.search(text):
        return None

    app_origins = _normalize_origin_set(allowed_origins)

    # 1. Explicit http(s) URL outside the current app's allowed origins.
    explicit = explicit_web_urls(text)
    for cleaned_url, origin in explicit.items():
        if origin.lower() not in app_origins:
            host = (urlsplit(cleaned_url).hostname or origin).lower()
            return ExternalWebFastRoute(site_label=host, url_hint=cleaned_url, explicit_url=True)

    # 2. Unambiguous external site / search-engine open or search intent.
    if _EXTERNAL_ACTION_VERB_RE.search(text):
        lower_text = text.lower()
        for canonical_url, display_label, _root_domain, aliases in _KNOWN_EXTERNAL_SITES:
            if any(alias in lower_text for alias in aliases):
                validated = validate_open_url(canonical_url)
                if validated is not None and validated[1].lower() not in app_origins:
                    return ExternalWebFastRoute(
                        site_label=display_label,
                        url_hint=canonical_url,
                        explicit_url=False,
                    )

    # 3. Follow-up interaction targeting an already-open session temporary tab.
    if has_session_temp_tabs and _FOLLOWUP_TEMP_TAB_RE.search(text):
        return ExternalWebFastRoute(
            site_label="临时会话标签",
            url_hint="",
            explicit_url=False,
            followup_temp_tab=True,
        )

    return None


def _is_origin_user_anchored(
    origin: str,
    user_prompt: str,
    session_known_origins: Iterable[str] = (),
) -> bool:
    """Return True if ``origin`` is anchored in the user's prompt or already-open session temp tabs."""
    known = _normalize_origin_set(session_known_origins)
    if origin.lower() in known:
        return True

    prompt_lower = str(user_prompt or "").lower()
    if not prompt_lower:
        return False

    try:
        host = (urlsplit(origin).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if not host:
        return False

    bare_host = host[4:] if host.startswith("www.") else host
    if host in prompt_lower or bare_host in prompt_lower:
        return True

    # Check well-known localized aliases (e.g. "百度" -> baidu.com).
    for _url, _label, root_domain, aliases in _KNOWN_EXTERNAL_SITES:
        if _host_matches_root(host, root_domain):
            if any(alias in prompt_lower for alias in aliases):
                return True

    # Check primary domain label (e.g. "openclaw" for openclaw.org) when >= 4 chars.
    labels = [seg for seg in bare_host.split(".") if seg]
    if len(labels) >= 2:
        primary = labels[-2]
        if len(primary) >= 4 and re.search(rf"(?<![a-z0-9]){re.escape(primary)}(?![a-z0-9])", prompt_lower):
            return True
    return False


def _query_and_path_grounded_in_prompt(url: str, user_prompt: str) -> bool:
    """Verify URL query parameters and long path tokens are grounded in the user's prompt.

    Used under strict enterprise no-external egress envelopes so business records read
    from an enterprise app cannot be exfiltrated via URL query strings or encoded paths.
    """
    prompt_norm = re.sub(r"\s+", " ", str(user_prompt or "").lower()).strip()
    prompt_compact = re.sub(r"[\s\"'“”‘’`]+", "", prompt_norm)
    try:
        parts = urlsplit(url)
    except ValueError:
        return False

    # Inspect non-trivial path segments for opaque/encoded exfiltration payloads.
    for raw_seg in (parts.path or "").split("/"):
        seg = unquote(raw_seg).strip()
        if not seg:
            continue
        if len(seg) > 24 or _OPAQUE_BLOB_RE.fullmatch(seg):
            seg_compact = re.sub(r"[\s\"'“”‘’`]+", "", seg.lower())
            if seg_compact not in prompt_compact:
                return False

    if not parts.query:
        return True

    for key, raw_val in parse_qsl(parts.query, keep_blank_values=False):
        val = unquote(raw_val).strip()
        if not val:
            continue
        val_lower = val.lower()
        if val_lower in _BENIGN_QUERY_PARAM_VALUES or _BENIGN_SHORT_NUM_RE.fullmatch(val_lower):
            continue
        val_compact = re.sub(r"[\s\"'“”‘’`]+", "", val_lower)
        if not val_compact:
            continue
        if val_lower in prompt_norm or val_compact in prompt_compact:
            continue
        # Allow multi-token search queries if every meaningful token came from user_prompt.
        tokens = [tok for tok in re.split(r"[\s,+]+", val_lower) if len(tok) >= 2]
        if tokens and all(tok in prompt_norm or tok in prompt_compact for tok in tokens):
            continue
        _ = key
        return False

    return True


def evaluate_external_open_guard(
    *,
    url: str,
    origin: str,
    user_prompt: str,
    untrusted_content_read: bool,
    restrict_external_egress: bool,
    session_known_origins: Iterable[str] = (),
    approved_urls: Iterable[str] = (),
    approved_origins: Iterable[str] = (),
) -> ExternalOpenGuardDecision:
    """Evaluate deterministic anti-injection and egress-exfiltration guards before opening an external URL."""
    clean_url = str(url or "").strip()
    clean_origin = str(origin or "").strip().lower()
    if clean_url in set(approved_urls) or clean_origin in {o.lower() for o in approved_origins}:
        return ExternalOpenGuardDecision(decision="allow")

    anchored = _is_origin_user_anchored(clean_origin, user_prompt, session_known_origins)

    if untrusted_content_read and not anchored:
        return ExternalOpenGuardDecision(
            decision="confirm",
            reason_code="UNTRUSTED_EXTERNAL_NAV_CONFIRM",
            reason_message=(
                f"本轮已读取外部页面或附件内容，助手请求打开非您直接指定的外部网址（{clean_url}）。"
                "为防范网页内容诱导跳转，请确认是否允许打开。"
            ),
        )

    if restrict_external_egress:
        if not anchored:
            return ExternalOpenGuardDecision(
                decision="confirm",
                reason_code="EGRESS_EXTERNAL_ORIGIN_CONFIRM",
                reason_message=(
                    f"当前企业应用受数据不出境策略保护，助手请求打开外部网址（{clean_url}）。"
                    "请核对网址中不含敏感业务信息后再确认打开。"
                ),
            )
        if not _query_and_path_grounded_in_prompt(clean_url, user_prompt):
            return ExternalOpenGuardDecision(
                decision="confirm",
                reason_code="EGRESS_EXTERNAL_QUERY_CONFIRM",
                reason_message=(
                    f"当前企业应用受数据不出境策略保护，即将打开的外部网址包含未出现在您原始输入中的参数（{clean_url}）。"
                    "请核对网址参数不含业务数据后再确认打开。"
                ),
            )

    return ExternalOpenGuardDecision(decision="allow")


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


def sanitize_open_sandbox_tabs(raw_sandbox_tabs: Any, *, limit: int = 8) -> list[dict[str, str]]:
    """Normalize client-reported open temporary sandbox tabs (untrusted client metadata)."""
    if not isinstance(raw_sandbox_tabs, list):
        return []
    out: list[dict[str, str]] = []
    seen_tab_ids: set[str] = set()
    for item in raw_sandbox_tabs:
        if len(out) >= limit:
            break
        if not isinstance(item, dict):
            continue
        tab_id = str(item.get("tab_id") or "").strip()
        if not _TAB_ID_RE.fullmatch(tab_id) or tab_id in seen_tab_ids:
            continue
        seen_tab_ids.add(tab_id)
        title = str(item.get("title") or "").strip()[:120]
        raw_url = str(item.get("url") or "").strip()
        validated = validate_open_url(raw_url) if raw_url else None
        entry: dict[str, str] = {"tab_id": tab_id, "title": title or (validated[1] if validated else tab_id)}
        if validated is not None:
            entry["url"] = validated[0]
            entry["origin"] = validated[1]
        out.append(entry)
    return out


def reconcile_sandbox_tabs(
    saved: OrderedDict[str, dict[str, Any]],
    raw: Any,
    *,
    complete: bool,
    expert_origins: set[str],
) -> list[dict[str, str]]:
    """Keep omitted grants dormant unless the client proved that the list was complete."""
    live = sanitize_open_sandbox_tabs(raw)
    by_id = {item["tab_id"]: item for item in live}
    complete = (
        complete is True and isinstance(raw, list) and len(raw) == len(live)
        and all(item.get("origin") for item in live)
    )
    authorized = []
    for tid, meta in list(saved.items()):
        current = by_id.get(tid)
        origins = [origin for origin in meta.get("origins", []) if not expert_origins or origin.lower() in expert_origins]
        if not origins:
            saved.pop(tid)
            continue
        meta["origins"] = origins
        if current is None:
            if complete:
                saved.pop(tid)
        elif current.get("origin") and current["origin"].lower() not in {origin.lower() for origin in origins}:
            saved.pop(tid)
        elif current.get("origin"):
            authorized.append(current)
    return authorized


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
