# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Landing verification grading (design D-04). Pure functions."""

from __future__ import annotations

from typing import Any, Mapping


def grade_landing(verify: Mapping[str, Any], effect: Mapping[str, Any] | None) -> tuple[str, str | None]:
    """Grade the evidence that the intended page was reached.

    Returns ``(grade, contradiction)``. Grades: ``strong`` (a frame URL equals the
    clicked link), ``medium`` (the leaf is rendered as the active menu), ``weak``
    (heading or title mentions it), ``effect_only`` (the click had an observable
    effect but nothing identifies the page), ``verify_error`` (transport/budget error
    during verification), ``none``, and ``contradiction``.
    """
    err = verify.get("error")
    if isinstance(err, str) and err.strip():
        return "verify_error", err.strip()
    contradictions = verify.get("contradictions")
    if isinstance(contradictions, list) and contradictions:
        first = contradictions[0]
        return "contradiction", str(first.get("name") if isinstance(first, Mapping) else first)
    strengths = {
        str(item.get("strength")) for item in (verify.get("signals") or []) if isinstance(item, Mapping)
    }
    for grade in ("strong", "medium", "weak"):
        if grade in strengths:
            return grade, None
    observable = isinstance(effect, Mapping) and (
        effect.get("url_changed") or effect.get("doc_replaced") or int(effect.get("new_list_api_count") or 0) > 0
    )
    return ("effect_only" if observable else "none"), None
