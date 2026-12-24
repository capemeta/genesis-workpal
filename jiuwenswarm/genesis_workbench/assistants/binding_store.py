"""Scoped, cross-process optimistic-concurrency store for personal assistant bindings."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Iterator

import portalocker

from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.genesis_workbench.assistants.schema import validate_personal_binding_settings
from jiuwenswarm.genesis_workbench.assistants.store import atomic_write_json
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.models import utc_now_iso

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$")


def _validate_key(value: str, label: str) -> str:
    cleaned = str(value or "").strip()
    if not _KEY_RE.fullmatch(cleaned):
        raise WorkbenchError(
            400,
            "INVALID_KEY",
            f"{label}格式无效（须为小写字母、数字和连字符）",
            detail={"detail_key": "workbenchAssistants.errors.invalidKey", "field": label},
        )
    return cleaned


def _partition_id(owner_key: str, environment: str, app_instance_id: str) -> tuple[str, str]:
    owner_hash = "local-personal" if owner_key == "local-personal" else sha256(owner_key.encode("utf-8")).hexdigest()[:32]
    env_clean = str(environment or "local").strip().lower()
    if env_clean not in {"local", "staging", "prod"}:
        raise WorkbenchError(400, "INVALID_ENVIRONMENT", f"不支持的环境标识：{environment}")
    inst_hash = sha256(f"{env_clean}:{app_instance_id}".encode("utf-8")).hexdigest()[:32]
    return owner_hash, f"{env_clean}_{inst_hash}"


class PersonalBindingStore:
    """Partitioned binding and extension preference store decoupled from layout user_prefs.json."""

    def __init__(self, *, base_dir: Path | None = None) -> None:
        self._base_dir = base_dir

    def _root(self) -> Path:
        root = (
            self._base_dir
            if self._base_dir is not None
            else (get_workspace_root_dir() / "workbench" / "assistant_bindings")
        ).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _file_and_lock(self, scope: dict[str, Any]) -> tuple[Path, Path]:
        owner_hash, part_name = _partition_id(
            str(scope["owner_key"]),
            str(scope["environment"]),
            str(scope["app_instance_id"]),
        )
        owner_dir = self._root() / owner_hash
        owner_dir.mkdir(parents=True, exist_ok=True)
        locks_dir = owner_dir / ".locks"
        locks_dir.mkdir(parents=True, exist_ok=True)
        return owner_dir / f"{part_name}.json", locks_dir / f"{part_name}.lock"

    @contextmanager
    def _lock(self, lock_path: Path) -> Iterator[None]:
        lock = portalocker.Lock(str(lock_path), mode="a", timeout=5)
        try:
            lock.acquire()
        except portalocker.exceptions.LockException as exc:
            raise WorkbenchError(
                409,
                "SETTINGS_LOCK_BUSY",
                "个人助理配置正在被另一窗口写入，请稍后重试",
                detail={"detail_key": "workbenchAssistants.errors.settingsLockBusy"},
            ) from exc
        try:
            yield
        finally:
            lock.release()

    def _read_raw(self, path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            return parsed if isinstance(parsed, dict) else None
        except (OSError, ValueError):
            return None

    def get_settings(self, scope: dict[str, Any]) -> dict[str, Any]:
        """Read scoped settings without mutating disk (returns revision 0 skeleton if absent)."""
        file_path, _ = self._file_and_lock(scope)
        current = self._read_raw(file_path)
        if current is None:
            return {
                "schema_version": 1,
                "settings_revision": 0,
                "deleted": False,
                "scope": deepcopy(scope),
                "app_default": None,
                "scenes": {},
                "updated_at": None,
            }
        return deepcopy(current)

    def _apply_mutation(
        self,
        scope: dict[str, Any],
        *,
        expected_revision: int,
        mutator: Any,
    ) -> dict[str, Any]:
        file_path, lock_path = self._file_and_lock(scope)
        with self._lock(lock_path):
            existing = self._read_raw(file_path)
            current_rev = int(existing["settings_revision"]) if existing is not None else 0
            if current_rev != int(expected_revision):
                raise WorkbenchError(
                    409,
                    "SETTINGS_CONFLICT",
                    "个人助理绑定已在其他窗口更新，请重新载入后再修改",
                    detail={
                        "detail_key": "workbenchAssistants.errors.settingsConflict",
                        "current_revision": current_rev,
                        "expected_revision": expected_revision,
                    },
                )
            if existing is None:
                doc: dict[str, Any] = {
                    "schema_version": 1,
                    "settings_revision": 1,
                    "deleted": False,
                    "scope": deepcopy(scope),
                    "app_default": None,
                    "scenes": {},
                    "updated_at": utc_now_iso(),
                }
            else:
                doc = deepcopy(existing)
                doc["settings_revision"] = current_rev + 1
                doc["scope"] = deepcopy(scope)
                doc["updated_at"] = utc_now_iso()

            mutator(doc)
            validate_personal_binding_settings(doc)
            atomic_write_json(file_path, doc)
            return doc

    def upsert_personal_binding(
        self,
        scope: dict[str, Any],
        *,
        expected_revision: int,
        scene_key: str,
        binding: dict[str, Any],
    ) -> dict[str, Any]:
        """Create or update a single personal assistant binding within a scene."""
        skey = _validate_key(scene_key, "scene_key")
        bkey = _validate_key(str(binding.get("binding_id") or ""), "binding_id")

        def _mutate(doc: dict[str, Any]) -> None:
            doc["deleted"] = False
            scene = doc["scenes"].setdefault(skey, {"personal_bindings": [], "preferred": None, "extensions": []})
            item = {
                "binding_id": bkey,
                "assistant_ref": deepcopy(binding["assistant_ref"]),
                "enabled": bool(binding.get("enabled", True)),
                "updated_at": utc_now_iso(),
            }
            bindings = [b for b in scene["personal_bindings"] if b["binding_id"] != bkey]
            bindings.append(item)
            scene["personal_bindings"] = bindings

        return self._apply_mutation(scope, expected_revision=expected_revision, mutator=_mutate)

    def remove_personal_binding(
        self,
        scope: dict[str, Any],
        *,
        expected_revision: int,
        scene_key: str,
        binding_id: str,
    ) -> dict[str, Any]:
        """Remove a personal binding and clear any preferred pointers targeting it."""
        skey = _validate_key(scene_key, "scene_key")
        bkey = _validate_key(binding_id, "binding_id")

        def _mutate(doc: dict[str, Any]) -> None:
            scene = doc["scenes"].get(skey)
            if scene is not None:
                scene["personal_bindings"] = [
                    b for b in scene.get("personal_bindings", []) if b["binding_id"] != bkey
                ]
                pref = scene.get("preferred")
                if isinstance(pref, dict) and pref.get("source") == "personal" and pref.get("binding_id") == bkey:
                    scene["preferred"] = None
            app_pref = doc.get("app_default")
            if isinstance(app_pref, dict) and app_pref.get("source") == "personal" and app_pref.get("binding_id") == bkey:
                doc["app_default"] = None

        return self._apply_mutation(scope, expected_revision=expected_revision, mutator=_mutate)

    def set_preferred(
        self,
        scope: dict[str, Any],
        *,
        expected_revision: int,
        preferred: dict[str, Any] | None,
        scene_key: str | None = None,
    ) -> dict[str, Any]:
        """Set or clear preferred assistant selection at scene level or application level."""
        skey = _validate_key(scene_key, "scene_key") if scene_key is not None else None

        def _mutate(doc: dict[str, Any]) -> None:
            if preferred is not None:
                doc["deleted"] = False
                source = str(preferred.get("source") or "")
                bkey = _validate_key(str(preferred.get("binding_id") or ""), "binding_id")
                if source == "personal":
                    if skey is not None:
                        scene = doc["scenes"].get(skey) or {}
                        valid_ids = {b["binding_id"] for b in scene.get("personal_bindings", []) if b.get("enabled", True)}
                    else:
                        valid_ids = {
                            b["binding_id"]
                            for sc in doc["scenes"].values()
                            for b in sc.get("personal_bindings", [])
                            if b.get("enabled", True)
                        }
                    if bkey not in valid_ids:
                        raise WorkbenchError(
                            422,
                            "INVALID_PREFERRED_BINDING",
                            f"默认选择指向不存在或已停用的个人绑定：{bkey}",
                            detail={"detail_key": "workbenchAssistants.errors.invalidPreferredBinding"},
                        )
                normalized = {"source": source, "binding_id": bkey}
            else:
                normalized = None

            if skey is not None:
                scene = doc["scenes"].setdefault(skey, {"personal_bindings": [], "preferred": None, "extensions": []})
                scene["preferred"] = normalized
            else:
                doc["app_default"] = normalized

        return self._apply_mutation(scope, expected_revision=expected_revision, mutator=_mutate)

    def upsert_extension(
        self,
        scope: dict[str, Any],
        *,
        expected_revision: int,
        scene_key: str,
        extension: dict[str, Any],
    ) -> dict[str, Any]:
        """Attach or update a scoped personal extension (deduplicated by extension_id)."""
        skey = _validate_key(scene_key, "scene_key")
        ext_id = _validate_key(str(extension.get("extension_id") or ""), "extension_id")

        def _mutate(doc: dict[str, Any]) -> None:
            doc["deleted"] = False
            scene = doc["scenes"].setdefault(skey, {"personal_bindings": [], "preferred": None, "extensions": []})
            items = [e for e in scene["extensions"] if e["extension_id"] != ext_id]
            clean = deepcopy(extension)
            clean["extension_id"] = ext_id
            items.append(clean)
            scene["extensions"] = items

        return self._apply_mutation(scope, expected_revision=expected_revision, mutator=_mutate)

    def remove_extension(
        self,
        scope: dict[str, Any],
        *,
        expected_revision: int,
        scene_key: str,
        extension_id: str,
    ) -> dict[str, Any]:
        """Detach a personal extension without deleting the underlying personal skill/asset."""
        skey = _validate_key(scene_key, "scene_key")
        ext_id = _validate_key(extension_id, "extension_id")

        def _mutate(doc: dict[str, Any]) -> None:
            scene = doc["scenes"].get(skey)
            if scene is not None:
                scene["extensions"] = [e for e in scene.get("extensions", []) if e["extension_id"] != ext_id]

        return self._apply_mutation(scope, expected_revision=expected_revision, mutator=_mutate)

    def soft_delete_all(
        self,
        scope: dict[str, Any],
        *,
        expected_revision: int,
    ) -> dict[str, Any]:
        """Clear all scoped settings while leaving a minimal tombstone skeleton (deleted=True)."""
        def _mutate(doc: dict[str, Any]) -> None:
            doc["deleted"] = True
            doc["app_default"] = None
            doc["scenes"] = {}

        return self._apply_mutation(scope, expected_revision=expected_revision, mutator=_mutate)
