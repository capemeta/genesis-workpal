"""Local loopback proxy discovery and shared secret management."""

from __future__ import annotations

import json
import logging
import os
import secrets
import stat
import tempfile
import threading
from pathlib import Path

from jiuwenswarm.genesis_auth.config import get_genesis_auth_dir

logger = logging.getLogger(__name__)

_STATE_LOCK = threading.RLock()
_DEFAULT_PROXY_BASE_URL = "http://127.0.0.1:19199/api/genesis/model-proxy/v1"
_IN_MEMORY_URL: str | None = None
_IN_MEMORY_KEY: str | None = None
_FILE_CACHE_KEY: tuple[str, int, int, int] | None = None
_FILE_CACHE_VALUE: tuple[str, str] = ("", "")


def _proxy_state_path() -> Path:
    return get_genesis_auth_dir() / "genesis_proxy.json"


def _restrict_mode(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def _read_state_file() -> tuple[str, str]:
    global _FILE_CACHE_KEY, _FILE_CACHE_VALUE
    path = _proxy_state_path()
    try:
        st = path.stat()
    except OSError:
        _FILE_CACHE_KEY = None
        _FILE_CACHE_VALUE = ("", "")
        return "", ""
    cache_key = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
    if _FILE_CACHE_KEY == cache_key:
        return _FILE_CACHE_VALUE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return "", ""
    if not isinstance(raw, dict):
        return "", ""
    result = (str(raw.get("base_url") or "").strip(), str(raw.get("local_key") or "").strip())
    _FILE_CACHE_KEY = cache_key
    _FILE_CACHE_VALUE = result
    return result


def _write_state_file(base_url: str, local_key: str) -> None:
    global _FILE_CACHE_KEY, _FILE_CACHE_VALUE
    path = _proxy_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"base_url": base_url, "local_key": local_key}, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix="genesis_proxy_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        _restrict_mode(tmp_path)
        os.replace(tmp_name, path)
        _restrict_mode(path)
        _FILE_CACHE_KEY = None
        _FILE_CACHE_VALUE = ("", "")
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def register_local_proxy(host: str, port: int) -> tuple[str, str]:
    """Publish the active local model proxy URL and ensure a local shared secret exists."""
    global _IN_MEMORY_URL, _IN_MEMORY_KEY
    resolved_host = "127.0.0.1" if host in {"", "0.0.0.0", "::", "localhost"} else host
    base_url = f"http://{resolved_host}:{port}/api/genesis/model-proxy/v1"
    with _STATE_LOCK:
        _, existing_key = _read_state_file()
        key = _IN_MEMORY_KEY or existing_key or f"genesis-local-{secrets.token_urlsafe(24)}"
        _IN_MEMORY_URL = base_url
        _IN_MEMORY_KEY = key
        try:
            _write_state_file(base_url, key)
        except Exception as exc:
            logger.warning("Failed to persist genesis_proxy.json: %s", exc)
        return base_url, key


def get_local_proxy_config() -> tuple[str, str]:
    """Return (proxy_base_url, local_proxy_key) for runtime model entries."""
    global _IN_MEMORY_URL, _IN_MEMORY_KEY
    env_url = (os.environ.get("GENESIS_MODEL_PROXY_BASE_URL") or "").strip().rstrip("/")
    with _STATE_LOCK:
        file_url, file_key = _read_state_file()
        url = env_url or file_url or _IN_MEMORY_URL or _DEFAULT_PROXY_BASE_URL
        key = file_key or _IN_MEMORY_KEY
        if not key:
            key = f"genesis-local-{secrets.token_urlsafe(24)}"
            _IN_MEMORY_KEY = key
            try:
                _write_state_file(url, key)
            except Exception as exc:
                logger.debug("Could not persist newly generated local proxy key: %s", exc)
        return url, key


def verify_local_proxy_key(presented_key: str) -> bool:
    """Verify the Bearer key presented to the loopback model proxy."""
    if not presented_key:
        return False
    with _STATE_LOCK:
        _, file_key = _read_state_file()
        candidates = {candidate for candidate in (file_key, _IN_MEMORY_KEY) if candidate}
    if not candidates:
        _, expected = get_local_proxy_config()
        if expected:
            candidates.add(expected)
    return any(secrets.compare_digest(presented_key, expected) for expected in candidates)
