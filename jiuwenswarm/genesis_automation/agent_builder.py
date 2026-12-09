"""Conversational draft + structured creation of dedicated workbench Expert profiles (zero new nav concepts)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable
from urllib.parse import urlparse

from jiuwenswarm.genesis_workbench.agents import DEFAULT_WORKBENCH_TOOL_ALLOWLIST
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_ALLOWED_MODES = {"read_only", "guided_auto"}
_READ_ONLY_TOOLS = ["inspect_page", "list_apis", "read_attachment"]
_GUIDED_TOOLS = list(DEFAULT_WORKBENCH_TOOL_ALLOWLIST) + ["list_apis", "fetch_paginated", "export_excel"]


def _extract_origin(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def _make_expert_id(name: str) -> str:
    ascii_part = _SLUG_RE.sub("-", name.lower()).strip("-")
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    if not ascii_part:
        return f"wb-expert-{digest}"
    return f"wb-{ascii_part[:28].strip('-')}-{digest[:6]}"


def draft_workbench_expert(
    payload: dict[str, Any],
    *,
    llm_caller: Callable[[list[dict[str, str]]], tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Generate a structured Expert profile draft from a 1-sentence natural language intent."""
    intent = str(payload.get("intent") or "").strip()
    app_name = str(payload.get("app_name") or "").strip()[:64]
    app_url = str(payload.get("app_url") or "").strip()[:512]
    skills = [str(s).strip() for s in (payload.get("skills") or []) if str(s).strip()][:10]

    if not intent and not app_name:
        raise WorkbenchError(400, "EMPTY_INTENT", "请简述你想打造的专属助手职责")

    inferred_mode = "read_only" if any(k in intent for k in ("只读", "仅查看", "审核不修改", "审阅")) else "guided_auto"
    default_name = f"{app_name or '业务系统'}专属助手"
    if "统计" in intent or "报表" in intent or "台账" in intent:
        default_name = f"{app_name or '业务'}数据统计专员"
    elif "填报" in intent or "填表" in intent or "报销" in intent:
        default_name = f"{app_name or '业务'}智能填报专家"
    elif "审核" in intent or "合规" in intent:
        default_name = f"{app_name or '业务'}合规审查专家"

    default_prompt = (
        f"你是专注于「{app_name or '企业业务系统'}」的专属业务协同专家。\n"
        f"核心职责：{intent or '协助员工完成该系统的信息检索、精准统计与规范填报。'}\n"
        "执行原则：\n"
        "1. 统计汇总优先采用接口精准抓数并由 Python 确定性核算，绝不凭猜测估算；\n"
        "2. 涉及表单写入时严格校验字段来源与业务口径，密码字段零读取；\n"
        "3. 遇到提交、审批通过、付款或删除等高危按钮必须暂停交由人工复核。"
    )

    draft: dict[str, Any] = {
        "name": default_name[:40],
        "description": (intent or f"面向「{app_name or '业务系统'}」的专属自动化协同专家。")[:200],
        "category": "workbench-automation",
        "system_prompt": default_prompt,
        "skills": skills,
        "default_exec_mode": inferred_mode,
        "allowed_origins": [ori] if (ori := _extract_origin(app_url)) else [],
    }

    if llm_caller is not None and intent:
        try:
            raw_reply, _ = llm_caller(
                [
                    {
                        "role": "system",
                        "content": (
                            "根据用户的一句话描述，返回一个 JSON 对象用于预填工作台专属专家表单："
                            '{"name":"简洁中文名(<=18字)","description":"一句话描述","system_prompt":"清晰分点的业务口径与执行原则","default_exec_mode":"read_only|guided_auto"}'
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"目标系统：{app_name or '未指定'}\n已选技能：{', '.join(skills) or '无'}\n用户需求：{intent}",
                    },
                ],
            )
            first = raw_reply.find("{")
            last = raw_reply.rfind("}")
            if first != -1 and last > first:
                parsed = json.loads(raw_reply[first : last + 1])
                if isinstance(parsed, dict):
                    if parsed.get("name"):
                        draft["name"] = str(parsed["name"]).strip()[:40]
                    if parsed.get("description"):
                        draft["description"] = str(parsed["description"]).strip()[:200]
                    if parsed.get("system_prompt"):
                        draft["system_prompt"] = str(parsed["system_prompt"]).strip()[:2500]
                    if str(parsed.get("default_exec_mode") or "") in _ALLOWED_MODES:
                        draft["default_exec_mode"] = str(parsed["default_exec_mode"])
        except Exception:
            pass

    return draft


def create_workbench_expert(
    payload: dict[str, Any],
    *,
    expert_roots: tuple[Path, Path, Path] | None = None,
) -> dict[str, Any]:
    """Persist a structured workbench Expert into the standard Capability Hub agent_template catalog."""
    name = str(payload.get("name") or "").strip()[:48]
    if not name:
        raise WorkbenchError(400, "INVALID_EXPERT_NAME", "请填写专属助手名称")

    description = str(payload.get("description") or "").strip()[:240]
    system_prompt = str(payload.get("system_prompt") or "").strip()[:3000]
    if not system_prompt:
        raise WorkbenchError(400, "EMPTY_PROMPT", "请填写业务口径或执行原则")

    exec_mode = str(payload.get("default_exec_mode") or "guided_auto").strip().lower()
    if exec_mode not in _ALLOWED_MODES:
        exec_mode = "guided_auto"

    skills = [str(s).strip() for s in (payload.get("skills") or []) if str(s).strip()][:16]
    bound_app_ids = [str(a).strip() for a in (payload.get("bound_app_ids") or []) if str(a).strip()][:12]
    allowed_origins: list[str] = []
    for raw_url in payload.get("allowed_origins") or []:
        ori = _extract_origin(str(raw_url or ""))
        if ori and ori not in allowed_origins:
            allowed_origins.append(ori)
    template_path = str(payload.get("template_library_path") or "").strip()[:240]

    if expert_roots is not None:
        marketplace_path, local_root, _ = expert_roots
    else:
        from jiuwenswarm.server.runtime.extension_package_manager import expert_package_roots

        marketplace_path, local_root, _ = expert_package_roots("agent_template")

    pkg_id = str(payload.get("expert_id") or "").strip() or _make_expert_id(name)
    if ".." in pkg_id or "/" in pkg_id or "\\" in pkg_id:
        raise WorkbenchError(400, "INVALID_EXPERT_ID", "专家标识不合法")

    local_root.mkdir(parents=True, exist_ok=True)
    pkg_dir = (local_root / pkg_id).resolve()
    if not pkg_dir.is_relative_to(local_root.resolve()):
        raise WorkbenchError(400, "INVALID_EXPERT_ID", "专家目录路径非法")
    pkg_dir.mkdir(parents=True, exist_ok=True)

    tool_allowlist = list(_READ_ONLY_TOOLS if exec_mode == "read_only" else _GUIDED_TOOLS)
    manifest = {
        "id": pkg_id,
        "display_name": name,
        "description": description or f"面向工作台业务系统的专属协同专家（{name}）。",
        "category": "workbench-automation",
        "skills": skills,
        "tool_allowlist": tool_allowlist,
        "workbench_automation": {
            "bound_app_ids": bound_app_ids,
            "allowed_origins": allowed_origins,
            "default_exec_mode": exec_mode,
            "template_library_path": template_path,
        },
    }
    (pkg_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (pkg_dir / "PROMPT.md").write_text(system_prompt + "\n", encoding="utf-8")

    # Register in local marketplace.json so Capability Hub and Workbench selector both discover it immediately.
    marketplace_path.parent.mkdir(parents=True, exist_ok=True)
    marketplace: dict[str, Any] = {"plugins": []}
    if marketplace_path.is_file():
        try:
            loaded_mp = json.loads(marketplace_path.read_text(encoding="utf-8"))
            if isinstance(loaded_mp, dict):
                marketplace = loaded_mp
        except (OSError, ValueError):
            pass
    plugins = marketplace.get("plugins")
    if not isinstance(plugins, list):
        plugins = []
    entry = {
        "id": pkg_id,
        "name": name,
        "description": manifest["description"],
        "category": "workbench-automation",
        "installed": True,
        "source": "local",
    }
    plugins = [p for p in plugins if not (isinstance(p, dict) and p.get("id") == pkg_id)]
    plugins.insert(0, entry)
    marketplace["plugins"] = plugins
    mp_text = json.dumps(marketplace, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix="mp_", suffix=".tmp", dir=str(marketplace_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(mp_text)
        os.replace(tmp_name, marketplace_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    return {
        "agent_id": f"expert:{pkg_id}",
        "pkg_id": pkg_id,
        "name": name,
        "manifest": manifest,
        "path": str(pkg_dir),
    }
