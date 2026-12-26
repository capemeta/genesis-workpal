# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Confidence policy (design D-05): contrast words and match tiers. Pure functions."""

from __future__ import annotations

import re
from enum import Enum

from jiuwenswarm.genesis_workbench.navigation.matching import is_contains, is_exact, norm_label, squash_label

# Words that distinguish otherwise near-identical pages (same columns, different rows).
# If the target and a candidate differ on any of these, the match is never automatic.
CONTRAST_GROUPS: tuple[tuple[str, ...], ...] = (
    ("待", "已", "未"),
    ("全部", "我的", "本部门", "本人", "本单位"),
    ("统计", "明细", "列表", "汇总", "详情", "分析"),
    ("本月", "本年", "本周", "本季度", "上月", "去年", "历史", "当前", "今日", "今天"),
    ("pending", "approved", "rejected", "completed", "all", "my"),
)
# Common CJK compounds where single chars "待/已/未" are NOT workflow status qualifiers.
_BENIGN_CJK_COMPOUNDS_RE = re.compile(r"(?:接待|待遇|招待|对待|等待|看待|善待|优待|未来|未知|未必)")
# Trailing numeric badge counts rendered inside menu items (e.g. "待审核 12", "待办(5)", "消息[99+]").
_TRAILING_BADGE_RE = re.compile(r"(?:\s*\(\s*\d+\+?\s*\)|\s*\[\s*\d+\+?\s*\]|\s+\d+\+?)\s*$")
_ASCII_TOKEN_RE = re.compile(r"^[a-z0-9]+$")
_DIGITS_RE = re.compile(r"\d+")
_META_API_TAIL_SEGMENTS = frozenset({
    "getrouters", "getroutes", "routers", "routetree",
    "getmenus", "usermenus", "navmenus", "menutree",
    "getinfo", "userinfo", "getuserinfo", "currentuser", "authinfo",
    "permissions", "getpermissions", "captcha", "captchaimage",
    "heartbeat", "health", "healthz", "dictdata", "enumdict", "configkey",
})
_META_API_PATH_RE = re.compile(
    r"(?:^|/)(?:dict/data/type/|meta/enums(?:/|$)|system/config/configkey(?:/|$))",
    re.IGNORECASE,
)
_META_API_SUFFIX_RE = re.compile(r"\.(?:do|action|json)$", re.IGNORECASE)


def is_framework_meta_api(url_path: str) -> bool:
    """True for framework boot/router/auth/dictionary JSON endpoints (mirror of safety.cjs)."""
    raw = str(url_path or "").strip()
    if not raw:
        return False
    if raw.lower().startswith(("http://", "https://")):
        from urllib.parse import urlparse
        pathname = urlparse(raw).path
    else:
        pathname = raw.split("?", 1)[0].split("#", 1)[0]
    clean = pathname.rstrip("/")
    if not clean:
        return False
    if _META_API_PATH_RE.search(clean):
        return True
    segments = [seg for seg in clean.split("/") if seg]
    if not segments:
        return False
    tail = _META_API_SUFFIX_RE.sub("", segments[-1]).lower()
    return tail in _META_API_TAIL_SEGMENTS


class Tier(str, Enum):
    """Confidence tier governing how a match is acted upon (design D-05 / §5.11)."""

    A = "A"  # exact (or user-confirmed); proceed automatically
    B = "B"  # unique word-form containment without contrast difference; proceed and disclose
    C = "C"  # semantic approximation or weak landing; open first, confirm before data read
    D = "D"  # ambiguity, contrast-word conflict, or missing target; block with choose_menu


def _strip_badge_count(text: str) -> str:
    return _TRAILING_BADGE_RE.sub("", text).strip()


def _contrast_tokens(text: str, group: tuple[str, ...]) -> frozenset[str]:
    cleaned = _BENIGN_CJK_COMPOUNDS_RE.sub("", text)
    found: set[str] = set()
    for token in group:
        if _ASCII_TOKEN_RE.match(token):
            if re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", cleaned):
                found.add(token)
        elif token in cleaned:
            found.add(token)
    return frozenset(found)


def _normalized_digits(text: str) -> tuple[str, ...]:
    return tuple(str(int(d)) for d in _DIGITS_RE.findall(text))


def contrast_conflict(target: str, candidate: str) -> bool:
    """True when the two labels differ on a contrast word or on any meaningful number."""
    left = _strip_badge_count(norm_label(target))
    right = _strip_badge_count(norm_label(candidate))
    if not left or not right:
        return True
    for group in CONTRAST_GROUPS:
        if _contrast_tokens(left, group) != _contrast_tokens(right, group):
            return True
    return _normalized_digits(left) != _normalized_digits(right)


def grade_match(target: str, label: str) -> Tier | None:
    """Tier for using ``label`` as the user's ``target``; ``None`` means never automatic."""
    clean_t = _strip_badge_count(target)
    clean_l = _strip_badge_count(label)
    if is_exact(clean_t, clean_l):
        return Tier.A
    if is_contains(clean_t, clean_l) and not contrast_conflict(clean_t, clean_l):
        return Tier.B
    return None


def _strip_contrast_tokens(text: str) -> str:
    cleaned = squash_label(_strip_badge_count(text))
    for group in CONTRAST_GROUPS:
        for token in group:
            if _ASCII_TOKEN_RE.match(token):
                cleaned = re.sub(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", "", cleaned)
            else:
                cleaned = cleaned.replace(token, "")
    return _DIGITS_RE.sub("", cleaned)


def is_contrast_near(target: str, label: str) -> bool:
    """True when ``label`` closely matches ``target`` except for a contrast word or number.

    Example: "云视频预约待审核" vs "云视频预约已审核", or "证明申请统计" vs "证明申请".
    These must NEVER match automatically (Tier D), and should be surfaced first in choose_menu.
    """
    if not contrast_conflict(target, label):
        return False
    if is_contains(target, label):
        return True
    base_t = _strip_contrast_tokens(target)
    base_l = _strip_contrast_tokens(label)
    if len(base_t) < 2 or len(base_l) < 2:
        return False
    return base_t == base_l or (min(len(base_t), len(base_l)) >= 3 and (base_t in base_l or base_l in base_t))
