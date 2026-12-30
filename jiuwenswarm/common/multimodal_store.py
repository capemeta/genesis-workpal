# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Catalogue storage using the existing settings lock and credential provider."""

from copy import deepcopy
from io import StringIO
import os
import logging
import re
from pathlib import Path

from dotenv import dotenv_values
from ruamel.yaml import YAML

from jiuwenswarm.common.config import config_write_lock, load_yaml_round_trip
from jiuwenswarm.common.config_persistence import commit_multimodal, publish_environment
from jiuwenswarm.common.multimodal_models import (
    CAPABILITIES, MultimodalError, normalize_legacy_model, public_snapshot, references, transition, validate_catalogue,
)
from jiuwenswarm.common.multimodal_projection import (
    ALIASES, FIELDS, migrate_catalogue, model_block, project_catalogue, resolve_legacy,
)
from jiuwenswarm.common.security.base_crypto import get_crypto_provider
from jiuwenswarm.common.utils import get_config_file
from jiuwenswarm.common.realtime_model_defaults import REALTIME_FIELD_DEFAULTS

logger = logging.getLogger(__name__)


def _credentials(value, *, encrypt: bool, secret: bool = False, environment_references: bool = False):
    crypto = get_crypto_provider()
    if crypto is None:
        return deepcopy(value)
    if isinstance(value, dict):
        return {key: _credentials(item, encrypt=encrypt, environment_references=environment_references,
                                 secret=("api_key" in key.lower() or "token" in key.lower())
                                 and not key.lower().endswith("_tokens"))
                for key, item in value.items()}
    if isinstance(value, list):
        return [
            _credentials(item, encrypt=encrypt, secret=secret, environment_references=environment_references)
            for item in value
        ]
    if secret and isinstance(value, str) and value:
        if environment_references and re.fullmatch(r"\$\{[A-Z_]+\}", value):
            return value
        try:
            return crypto.encrypt(value) if encrypt else crypto.decrypt(value)
        except Exception:
            raise MultimodalError("MM_CONFIG_READ_FAILED") from None
    return value


def _yaml_bytes(data: dict) -> bytes:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.default_flow_style = False
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096
    stream = StringIO()
    yaml.dump(data, stream)
    return stream.getvalue().encode()


class MultimodalStore:
    """Resolve catalogue paths in the active user context for each operation."""

    @staticmethod
    def load_catalogue_locked(path: Path) -> tuple[dict, dict]:
        """Load the configuration and catalogue while the caller holds the config write lock."""
        return MultimodalStore._load(path)

    @staticmethod
    def _load(path: Path, *, migrate: bool = False) -> tuple[dict, dict]:
        try:
            raw = load_yaml_round_trip(path) or {}
            state = raw.get("multimodal")
            if state is None:
                if not migrate:
                    # Absent catalogue is "not configured", not a damaged file.
                    # Corrupt YAML, bad credentials and invalid catalogues stay
                    # MM_CONFIG_READ_FAILED.
                    raise MultimodalError("MM_NOT_CONFIGURED")
                persisted = dict(dotenv_values(path.with_name(".env"), encoding="utf-8-sig"))
                env = {**os.environ, **{key: value for key, value in persisted.items() if value is not None}}
                resolved = resolve_legacy(raw, env)
                legacy_models = {"models": {tool: model_block(resolved, tool) for tool in CAPABILITIES[:3]}}
                managed_keys = {f"{tool.upper()}_{suffix}" for tool in CAPABILITIES
                                for suffix in (*FIELDS.values(), "ENABLED", *ALIASES.get(tool, ()))}
                managed_env = {key: value for key, value in env.items() if key in managed_keys}
                state = migrate_catalogue(
                    _credentials(legacy_models, encrypt=False), _credentials(managed_env, encrypt=False),
                )
                # Migration preserves switches and missing values. It never runs
                # create-model rules or new-form validation.
                validate_catalogue(state)
                has_existing_vision = (
                    state["tools"]["vision"].get("model_id") is not None
                    or state["tools"]["vision"].get("enabled") is True
                )
                state["vision_auto_enable_consumed"] = has_existing_vision
            else:
                state = _credentials(state, encrypt=False)
                validate_catalogue(state)
                if "vision_auto_enable_consumed" not in state:
                    # Existing catalogues from older versions are treated as consumed so upgrades
                    # never unexpectedly flip a user's existing vision switch.
                    state["vision_auto_enable_consumed"] = True
                # Retire the previous write-version metadata when loading old catalogues.
                state.pop("revision", None)
                # Existing catalogues expose the effective connection too. Startup
                # apply (or the next edit) persists it and removes redundant aliases.
                state["models"] = [normalize_legacy_model(model) for model in state["models"]]
                # Refresh dynamic source_model_id references without acquiring config_write_lock
                # recursively or double-encrypting local credentials.
                MultimodalStore._refresh_source_model_references(path, raw, state)
            return raw, state
        except MultimodalError:
            raise
        except Exception:
            raise MultimodalError("MM_CONFIG_READ_FAILED") from None

    @staticmethod
    def _refresh_source_model_references(path: Path, raw: dict, state: dict) -> None:
        """Dynamically sync source_model_id entries from local cache/raw YAML and active proxy."""
        proxy_url, proxy_key = "", ""
        try:
            from jiuwenswarm.genesis_models.proxy_state import get_local_proxy_config

            proxy_url, proxy_key = get_local_proxy_config()
        except Exception:  # noqa: BLE001
            pass

        raw_defaults = []
        models_section = raw.get("models")
        if isinstance(models_section, dict) and isinstance(models_section.get("defaults"), list):
            raw_defaults = models_section["defaults"]
        env_map: dict[str, str] | None = None

        def _get_env_map() -> dict[str, str]:
            nonlocal env_map
            if env_map is None:
                persisted = dict(dotenv_values(path.with_name(".env"), encoding="utf-8-sig"))
                env_map = {**os.environ, **{k: v for k, v in persisted.items() if v is not None}}
            return env_map

        for model in state["models"]:
            if not isinstance(model, dict):
                continue
            conn = model.get("connection")
            if not isinstance(conn, dict):
                continue
            source_model_id = str(model.get("source_model_id") or "").strip()
            if source_model_id.startswith("genesis_"):
                try:
                    from jiuwenswarm.genesis_models.catalog import get_genesis_runtime_entry

                    entry = get_genesis_runtime_entry(source_model_id, allow_network=False)
                except Exception:  # noqa: BLE001
                    entry = None
                if isinstance(entry, dict):
                    mcc = entry.get("model_client_config") or {}
                    genesis_meta = entry.get("genesis_meta") if isinstance(entry.get("genesis_meta"), dict) else {}
                    provider_name = str(genesis_meta.get("provider_name") or "").strip()
                    conn["provider"] = f"启元AI · {provider_name}" if provider_name else "启元AI"
                    conn["model_name"] = str(mcc.get("model_name") or conn.get("model_name") or "").strip()
                    if proxy_url and proxy_key:
                        conn["api_base"] = proxy_url
                        conn["api_key"] = proxy_key
                    if model.get("purpose") == "understanding":
                        conn["vendor_key"] = "genesis-platform"
                    elif model.get("purpose") == "generation":
                        conn["protocol"] = "genesis-platform"
                    alias = str(entry.get("alias") or "").strip()
                    if alias and model.get("auto_managed"):
                        model["display_name"] = alias
                    model["_source_available"] = True
                else:
                    model["_source_available"] = False
                    if proxy_url and proxy_key:
                        conn["api_base"] = proxy_url
                        conn["api_key"] = proxy_key
                continue

            if source_model_id:
                hit = next(
                    (
                        item for item in raw_defaults
                        if isinstance(item, dict) and str(item.get("model_id") or "").strip() == source_model_id
                    ),
                    None,
                )
                if isinstance(hit, dict):
                    raw_client = hit.get("model_client_config")
                    if isinstance(raw_client, dict):
                        resolved_client = resolve_legacy(_credentials(raw_client, encrypt=False), _get_env_map())
                        api_base = str(resolved_client.get("api_base") or "").strip()
                        api_key = str(resolved_client.get("api_key") or "").strip()
                        model_name = str(resolved_client.get("model_name") or "").strip()
                        provider = str(resolved_client.get("client_provider") or "OpenAI").strip() or "OpenAI"
                        if api_base:
                            conn["api_base"] = api_base
                        if api_key:
                            conn["api_key"] = api_key
                        if model_name:
                            conn["model_name"] = model_name
                        conn["provider"] = provider
                    model["_source_available"] = True
                else:
                    model["_source_available"] = False
                continue

            # Legacy genesis snapshot without source_model_id: keep loopback proxy URL/key synced.
            is_genesis = (
                conn.get("vendor_key") == "genesis-platform"
                or conn.get("protocol") == "genesis-platform"
                or "/api/genesis/model-proxy/" in str(conn.get("api_base") or "")
            )
            if is_genesis and proxy_url and proxy_key:
                conn["api_base"] = proxy_url
                conn["api_key"] = proxy_key

    @staticmethod
    def _strip_transient_fields(state: dict) -> dict:
        cleaned = deepcopy(state)
        for model in cleaned.get("models") or []:
            if isinstance(model, dict):
                model.pop("_source_available", None)
        return cleaned

    @staticmethod
    def _commit(path: Path, raw: dict, state: dict, extra_updates: dict | None = None) -> dict[str, str | None]:
        persisted_state = MultimodalStore._strip_transient_fields(state)
        projected, updates = project_catalogue(raw, persisted_state)
        updates.update(extra_updates or {})
        # Protect authoritative and derived credentials with the same provider.
        projected["multimodal"] = _credentials(persisted_state, encrypt=True)
        for tool in CAPABILITIES[:3]:
            block = model_block(projected, tool)
            for key in ("model_config", "model_client_config", "model_config_obj"):
                if key in block:
                    block[key] = _credentials(block[key], encrypt=True, environment_references=True)
        commit_multimodal(path, _yaml_bytes(projected), _credentials(updates, encrypt=True))
        publish_environment(updates)
        return updates

    def initialize(self) -> None:
        """Commit migration and all execution fields together before consumers start."""
        path = get_config_file()
        with config_write_lock(config_path=path):
            raw, state = self._load(path, migrate=True)
            imported = deepcopy(state)
            try:
                updates = self._import_realtime_models(path, imported)
            except Exception as exc:
                # Optional legacy data must not prevent the authoritative catalogue from loading.
                # Retain the marker as unset so a repaired legacy connection can be retried.
                logger.warning("Legacy realtime model import skipped (%s)", type(exc).__name__)
                updates = {}
            else:
                state = imported
            self._commit(path, raw, state, updates)

    @staticmethod
    def _import_realtime_models(path: Path, state: dict) -> dict:
        """Import saved plugin connections once, retaining their selected identity."""
        if state.get("realtime_imported"):
            return {}
        from uuid import uuid4

        stored = dotenv_values(path.with_name(".env"), encoding="utf-8-sig")
        env = {**os.environ, **{key: value for key, value in stored.items() if value is not None}}
        prefixes = ("VIDEO_REALTIME_", "QWEN_OMNI_", "DOUBAO_REALTIME_", "VLLM_OMNI_")
        env = _credentials({key: value for key, value in env.items() if key.startswith(prefixes)}, encrypt=False)
        updates = {}
        selected = env.get("VIDEO_REALTIME_PROVIDER", "qwen_omni")
        for provider, prefix, model_key, url_key in (
            ("qwen_omni", "QWEN_OMNI", "QWEN_OMNI_MODEL_NAME", "QWEN_OMNI_REALTIME_URL"),
            ("doubao", "DOUBAO_REALTIME", "DOUBAO_REALTIME_MODEL", "DOUBAO_REALTIME_URL"),
            ("vllm_omni_ws", "VLLM_OMNI", "VLLM_OMNI_MODEL_NAME", "VLLM_OMNI_REALTIME_URL"),
        ):
            key = env.get(prefix + "_API_KEY", "")
            if provider == "vllm_omni_ws" and (not env.get(model_key) or not env.get(url_key)):
                continue
            if provider != "vllm_omni_ws" and not key:
                continue
            field = provider
            model_id = f"mm_{uuid4()}"
            connection = {
                "provider": provider, "protocol": "realtime", "api_key": key,
                "api_base": env.get(url_key) or REALTIME_FIELD_DEFAULTS[field + "_realtime_url"],
                "model_name": env.get(model_key) or REALTIME_FIELD_DEFAULTS[field + "_model"],
                "voice": env.get(prefix + "_VOICE") or REALTIME_FIELD_DEFAULTS[field + "_voice"],
            }
            state["models"].append({"model_id": model_id, "display_name": connection["model_name"],
                                    "purpose": "realtime", "capabilities": [], "connection": connection})
            if provider == selected and not env.get("VIDEO_REALTIME_MODEL_ID"):
                updates["VIDEO_REALTIME_MODEL_ID"] = model_id
        state["realtime_imported"] = True
        return updates

    def read(self, model_id: str | None = None) -> dict:
        path = get_config_file()
        with config_write_lock(config_path=path):
            _, state = self._load(path)
            if model_id is None:
                return public_snapshot(state)
            model = next((m for m in state["models"] if m["model_id"] == model_id), None)
            if model is None:
                raise MultimodalError("MM_MODEL_NOT_FOUND", {"model_id": model_id})
            editable = {
                key: deepcopy(value)
                for key, value in model.items()
                if key not in ("legacy_options", "_source_available")
            }
            return {"model": editable, "references": references(state, model_id)}

    def mutate(self, operation: str, params: dict) -> tuple[dict, dict[str, str | None]]:
        path = get_config_file()
        with config_write_lock(config_path=path):
            raw, state = self._load(path)
            candidate, result = transition(state, operation, params)
            updates = {}
            if result["changed"] or operation == "config.apply":
                updates = self._commit(path, raw, candidate)
            result["snapshot"] = public_snapshot(candidate)
            result["saved"] = True
            return result, updates


def initialize_multimodal_models() -> None:
    """Migrate and project saved settings before Runtime consumers start."""
    MultimodalStore().initialize()
