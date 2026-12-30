"""Local sealing for governance payloads (queue rows, identity state, login pending).

Managed mode never falls back to plaintext. Supported backends:
- Windows: DPAPI (user-bound, purpose-derived entropy).
- macOS: Keychain master key + AES-256-GCM.
- Linux/other: deployment-provided 0600 key file (``WORKPAL_GOVERNANCE_SEAL_KEY_FILE``)
  or base64 32-byte key in ``WORKPAL_GOVERNANCE_SEAL_KEY``. Absence fails closed.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import secrets
import stat
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SCHEME_WIN_DPAPI = "win_dpapi_v1"
SCHEME_MACOS_KEYCHAIN_AESGCM = "macos_keychain_aesgcm_v1"
SCHEME_FILE_KEY_AESGCM = "file_key_aesgcm_v1"

_DPAPI_ENTROPY_PREFIX = b"genesis-workpal-governance-v1|"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_AESGCM_NONCE_BYTES = 12
_SEAL_LOCK = threading.RLock()
_SELF_CHECK: dict[str, Any] | None = None


class SealError(RuntimeError):
    """Raised when sealing is required but unavailable or tampered."""


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


_crypt32 = None
_kernel32 = None


def _load_dpapi() -> None:
    global _crypt32, _kernel32
    if _crypt32 is not None:
        return
    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _dpapi_encrypt(plaintext: bytes, purpose: str) -> bytes:
    _load_dpapi()
    entropy = _DPAPI_ENTROPY_PREFIX + purpose.encode("utf-8")
    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    entropy_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = _DataBlob(len(plaintext), in_buf)
    entropy_blob = _DataBlob(len(entropy), entropy_buf)
    out_blob = _DataBlob()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "Genesis WorkPal Governance",
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptProtectData failed with error {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)


def _dpapi_decrypt(ciphertext: bytes, purpose: str) -> bytes:
    _load_dpapi()
    entropy = _DPAPI_ENTROPY_PREFIX + purpose.encode("utf-8")
    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    entropy_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = _DataBlob(len(ciphertext), in_buf)
    entropy_blob = _DataBlob(len(entropy), entropy_buf)
    out_blob = _DataBlob()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptUnprotectData failed with error {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)


def _macos_master_key() -> bytes:
    from jiuwenswarm.genesis_auth.protector import _MacOsKeychainBackend

    backend = _MacOsKeychainBackend()
    key = backend.get_or_create_key(create_if_missing=True)
    if not key or len(key) != 32:
        raise SealError("MACOS_KEYCHAIN_KEY_UNAVAILABLE")
    return key


def _file_key() -> bytes:
    raw_b64 = os.environ.get("WORKPAL_GOVERNANCE_SEAL_KEY", "").strip()
    if raw_b64:
        try:
            key = base64.urlsafe_b64decode(raw_b64.encode("ascii"))
        except Exception as exc:  # noqa: BLE001
            raise SealError("SEAL_KEY_INVALID") from exc
        if len(key) != 32:
            raise SealError("SEAL_KEY_INVALID")
        return key
    key_file = os.environ.get("WORKPAL_GOVERNANCE_SEAL_KEY_FILE", "").strip()
    if not key_file:
        raise SealError("OS_PROTECTION_UNAVAILABLE")
    path = Path(key_file)
    if not path.is_file():
        raise SealError("SEAL_KEY_MISSING")
    try:
        mode = path.stat().st_mode
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise SealError("SEAL_KEY_PERMISSIONS_UNSAFE")
        raw = path.read_bytes()
    except SealError:
        raise
    except OSError as exc:
        raise SealError("SEAL_KEY_UNREADABLE") from exc
    if len(raw) != 32:
        try:
            raw = base64.urlsafe_b64decode(raw.strip())
        except Exception as exc:  # noqa: BLE001
            raise SealError("SEAL_KEY_INVALID") from exc
    if len(raw) != 32:
        raise SealError("SEAL_KEY_INVALID")
    return raw


def _active_scheme() -> str:
    if os.name == "nt":
        return SCHEME_WIN_DPAPI
    if sys.platform == "darwin":
        return SCHEME_MACOS_KEYCHAIN_AESGCM
    return SCHEME_FILE_KEY_AESGCM


def seal_bytes(data: bytes, *, purpose: str) -> bytes:
    """Seal arbitrary bytes into a self-describing envelope byte string."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("payload must be bytes")
    if not purpose:
        raise ValueError("purpose is required")
    scheme = _active_scheme()
    if scheme == SCHEME_WIN_DPAPI:
        ciphertext = _dpapi_encrypt(bytes(data), purpose)
    else:
        key = _macos_master_key() if scheme == SCHEME_MACOS_KEYCHAIN_AESGCM else _file_key()
        nonce = secrets.token_bytes(_AESGCM_NONCE_BYTES)
        aad = f"genesis-workpal-governance-v1|{purpose}".encode()
        ciphertext = nonce + AESGCM(key).encrypt(nonce, bytes(data), aad)
    envelope = {"v": 1, "scheme": scheme, "ct": base64.urlsafe_b64encode(ciphertext).decode("ascii")}
    return json.dumps(envelope, separators=(",", ":")).encode("utf-8")


def unseal_bytes(blob: bytes, *, purpose: str) -> bytes | None:
    """Unseal bytes produced by :func:`seal_bytes`; returns None if unreadable/tampered."""
    if not blob:
        return None
    try:
        envelope = json.loads(bytes(blob).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(envelope, dict) or envelope.get("v") != 1:
        return None
    scheme = envelope.get("scheme")
    ct_raw = envelope.get("ct")
    if not isinstance(ct_raw, str):
        return None
    try:
        ciphertext = base64.urlsafe_b64decode(ct_raw.encode("ascii"))
    except Exception:  # noqa: BLE001
        return None
    try:
        if scheme == SCHEME_WIN_DPAPI:
            if os.name != "nt":
                return None
            return _dpapi_decrypt(ciphertext, purpose)
        if scheme == SCHEME_MACOS_KEYCHAIN_AESGCM:
            if sys.platform != "darwin" or len(ciphertext) <= _AESGCM_NONCE_BYTES:
                return None
            key = _macos_master_key()
            nonce, payload = ciphertext[:_AESGCM_NONCE_BYTES], ciphertext[_AESGCM_NONCE_BYTES:]
            aad = f"genesis-workpal-governance-v1|{purpose}".encode()
            return AESGCM(key).decrypt(nonce, payload, aad)
        if scheme == SCHEME_FILE_KEY_AESGCM:
            if len(ciphertext) <= _AESGCM_NONCE_BYTES:
                return None
            key = _file_key()
            nonce, payload = ciphertext[:_AESGCM_NONCE_BYTES], ciphertext[_AESGCM_NONCE_BYTES:]
            aad = f"genesis-workpal-governance-v1|{purpose}".encode()
            return AESGCM(key).decrypt(nonce, payload, aad)
    except Exception:  # noqa: BLE001
        return None
    return None


def seal_json(payload: dict[str, Any], *, purpose: str) -> bytes:
    return seal_bytes(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), purpose=purpose)


def unseal_json(blob: bytes, *, purpose: str) -> dict[str, Any] | None:
    raw = unseal_bytes(blob, purpose=purpose)
    if raw is None:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return parsed if isinstance(parsed, dict) else None


def protection_status(*, refresh: bool = False) -> dict[str, Any]:
    """Probe the active protection backend with a real seal/unseal round trip."""
    global _SELF_CHECK
    with _SEAL_LOCK:
        if _SELF_CHECK is not None and not refresh:
            return dict(_SELF_CHECK)
        scheme = _active_scheme()
        try:
            probe = {"probe": secrets.token_hex(8)}
            blob = seal_json(probe, purpose="self-check")
            readback = unseal_json(blob, purpose="self-check")
            if readback != probe:
                raise SealError("ROUNDTRIP_MISMATCH")
            wrong = unseal_json(blob, purpose="self-check-other")
            if wrong is not None:
                raise SealError("PURPOSE_BINDING_FAILED")
            status = {"available": True, "scheme": scheme, "reason": ""}
        except Exception as exc:  # noqa: BLE001
            reason = str(exc) if isinstance(exc, SealError) else "PROTECTION_UNAVAILABLE"
            status = {"available": False, "scheme": scheme, "reason": reason}
        _SELF_CHECK = status
        return dict(status)


def require_protection() -> dict[str, Any]:
    status = protection_status()
    if not status.get("available"):
        raise SealError(str(status.get("reason") or "OS_PROTECTION_UNAVAILABLE"))
    return status


def reset_protection_cache() -> None:
    global _SELF_CHECK
    with _SEAL_LOCK:
        _SELF_CHECK = None
