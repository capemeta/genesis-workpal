# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Label normalisation and matching (pure functions)."""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable, TypeVar

_WS_RE = re.compile(r"\s+")
# Punctuation that carries no meaning when comparing menu names.
_SQUASH_RE = re.compile(r"[\s\-_·•>→/\\|()（）\[\]【】{}:：,，.。]+")
_MIN_CONTAINS_LEN = 2

T = TypeVar("T")


def norm_label(value: object) -> str:
    """Case/width/whitespace-insensitive form used for display-level comparison."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    return _WS_RE.sub(" ", text).strip().lower()


def squash_label(value: object) -> str:
    """``norm_label`` with separators removed ("云视频预约 待审核" == "云视频预约待审核")."""
    return _SQUASH_RE.sub("", norm_label(value))


def is_exact(target: object, label: object) -> bool:
    left = squash_label(target)
    return bool(left) and left == squash_label(label)


def is_contains(target: object, label: object) -> bool:
    """One label is a (non-trivial) substring of the other, but they are not equal."""
    left, right = squash_label(target), squash_label(label)
    if not left or not right or left == right:
        return False
    short, long_ = (left, right) if len(left) <= len(right) else (right, left)
    return len(short) >= _MIN_CONTAINS_LEN and short in long_


def path_matches(candidate_path: Iterable[str], wanted_parents: Iterable[str]) -> bool:
    """True when every wanted parent appears, in order, in the candidate's owner chain."""
    owners = [squash_label(p) for p in candidate_path]
    cursor = 0
    for parent in wanted_parents:
        key = squash_label(parent)
        if not key:
            continue
        try:
            cursor = owners.index(key, cursor) + 1
        except ValueError:
            return False
    return True


def unique_by(items: Iterable[T], key) -> list[T]:
    seen: set[object] = set()
    out: list[T] = []
    for item in items:
        k = key(item)
        if k in seen:
            continue
        seen.add(k)
        out.append(item)
    return out
