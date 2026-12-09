"""Pure, dependency-free external channel classification and display metadata helpers."""

from __future__ import annotations

from typing import Any

EXTERNAL_CHANNEL_IDS: frozenset[str] = frozenset({
    "feishu",
    "dingtalk",
    "wecom",
    "wechat",
    "xiaoyi",
    "telegram",
    "discord",
    "slack",
    "whatsapp",
    "welink",
})

_ENTERPRISE_PREFIX_TO_PLATFORM: tuple[tuple[str, str], ...] = (
    ("feishu_enterprise:", "feishu"),
    ("dingtalk_enterprise:", "dingtalk"),
    ("wecom_enterprise:", "wecom"),
)


def normalize_external_channel_id(channel_id: Any) -> str:
    """Normalize a raw channel_id into its canonical external platform key, or ''."""
    raw = str(channel_id or "").strip().lower()
    if not raw:
        return ""
    if raw in EXTERNAL_CHANNEL_IDS:
        return raw
    for prefix, platform in _ENTERPRISE_PREFIX_TO_PLATFORM:
        if raw.startswith(prefix):
            return platform
    return ""


def is_external_channel_id(channel_id: Any) -> bool:
    """Return True when channel_id belongs to an external IM platform."""
    return bool(normalize_external_channel_id(channel_id))


def _normalize_chat_type(raw_chat_type: Any) -> str:
    value = str(raw_chat_type or "").strip().lower()
    if value in {"p2p", "direct", "private", "dm", "single", "c2c"}:
        return "direct"
    if value in {"group", "channel", "supergroup", "room", "guild", "topic_group"}:
        return "group"
    return ""


def _pick_first_str(mapping: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def extract_channel_meta(raw_meta: dict[str, Any]) -> dict[str, Any]:
    """Extract safe, non-sensitive channel display metadata from session metadata."""
    raw_channel_id = str(raw_meta.get("channel_id") or "").strip()
    platform = normalize_external_channel_id(raw_channel_id)
    channel_metadata = raw_meta.get("channel_metadata")
    if not isinstance(channel_metadata, dict):
        channel_metadata = {}
    delivery_context = raw_meta.get("delivery_context")
    route_metadata = (
        delivery_context.get("route_metadata")
        if isinstance(delivery_context, dict) and isinstance(delivery_context.get("route_metadata"), dict)
        else {}
    )
    merged: dict[str, Any] = {**route_metadata, **channel_metadata}

    chat_type = _normalize_chat_type(
        merged.get("im_chat_type") or merged.get("chat_type") or merged.get("conversation_type"),
    )
    chat_name = _pick_first_str(
        merged,
        ("chat_name", "group_name", "room_name", "channel_name", "conversation_title"),
    )
    app_id = _pick_first_str(merged, ("app_id", "bot_id", "client_id"))
    app_name = _pick_first_str(merged, ("app_name", "bot_name"))
    sender_name = _pick_first_str(merged, ("sender_name", "user_name", "nick_name"))

    result: dict[str, Any] = {
        "platform": platform or raw_channel_id.lower(),
        "raw_channel_id": raw_channel_id,
    }
    if chat_type:
        result["chat_type"] = chat_type
    if chat_name:
        result["chat_name"] = chat_name
    if app_id:
        result["app_id"] = app_id
    if app_name:
        result["app_name"] = app_name
    if sender_name:
        result["sender_name"] = sender_name
    return result
