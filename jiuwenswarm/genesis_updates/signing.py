"""Detached Ed25519 signing helpers for install descriptions and release manifests."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from jiuwenswarm.genesis_updates.identity import PRODUCT, TRUST_FILENAME

SIGNATURE_SCHEMA_VERSION = 1
SIGNATURE_ALGORITHM = "ed25519"


class SigningError(ValueError):
    """Raised when signing material is missing or invalid."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class VerificationResult:
    ok: bool
    code: str = ""
    key_id: str = ""


def canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    """Stable JSON encoding used when a metadata file is generated."""

    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def compact_json_bytes(payload: Mapping[str, Any]) -> bytes:
    """Deterministic byte stream used inside fixture package payloads."""

    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def generate_ed25519_from_seed(seed: bytes) -> Ed25519PrivateKey:
    if len(seed) != 32:
        raise SigningError("SEED_INVALID", "Ed25519 seed must be exactly 32 bytes")
    return Ed25519PrivateKey.from_private_bytes(seed)


def load_private_key(path: Path | str, password: bytes | None = None) -> Ed25519PrivateKey:
    key_path = Path(path)
    if not key_path.is_file():
        raise SigningError("SIGNING_KEY_MISSING", f"signing key file not found: {key_path}")
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=password)
    except (OSError, ValueError, TypeError) as exc:
        raise SigningError("SIGNING_KEY_INVALID", f"cannot load signing key: {exc}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise SigningError("SIGNING_KEY_INVALID", "release signing key must be Ed25519")
    return key


def public_key_pem(private_key: Ed25519PrivateKey) -> str:
    return private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")


def private_key_pem(private_key: Ed25519PrivateKey) -> str:
    return private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


def load_public_key(pem: str) -> Ed25519PublicKey:
    key = serialization.load_pem_public_key(pem.encode("ascii"))
    if not isinstance(key, Ed25519PublicKey):
        raise SigningError("TRUST_KEY_INVALID", "trusted key must be Ed25519")
    return key


def build_trust_material(
    keys: list[dict[str, Any]],
    *,
    trust_domain: str,
    test_only: bool = False,
    revoked_key_ids: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "product": PRODUCT,
        "trust_domain": trust_domain,
        "test_only": bool(test_only),
        "keys": list(keys),
        "revoked_key_ids": list(revoked_key_ids or []),
    }


def make_trust_key(
    private_key: Ed25519PrivateKey,
    *,
    key_id: str,
    signer: str,
) -> dict[str, Any]:
    return {
        "key_id": key_id,
        "algorithm": SIGNATURE_ALGORITHM,
        "signer": signer,
        "public_key_pem": public_key_pem(private_key),
    }


def sign_payload_bytes(
    payload: bytes,
    private_key: Ed25519PrivateKey,
    *,
    key_id: str,
    signer: str,
) -> dict[str, Any]:
    signature = private_key.sign(payload)
    return {
        "schema_version": SIGNATURE_SCHEMA_VERSION,
        "algorithm": SIGNATURE_ALGORITHM,
        "key_id": key_id,
        "signer": signer,
        "payload_sha256": sha256_hex(payload),
        "signature": base64.b64encode(signature).decode("ascii"),
    }


def verify_payload_bytes(
    payload: bytes,
    signature_document: Any,
    trust_material: Any,
) -> VerificationResult:
    if not isinstance(signature_document, Mapping) or not isinstance(trust_material, Mapping):
        return VerificationResult(False, "SIGNATURE_DOCUMENT_INVALID")
    if signature_document.get("schema_version") != SIGNATURE_SCHEMA_VERSION:
        return VerificationResult(False, "SIGNATURE_SCHEMA_UNSUPPORTED")
    if signature_document.get("algorithm") != SIGNATURE_ALGORITHM:
        return VerificationResult(False, "SIGNATURE_ALGORITHM_UNSUPPORTED")
    key_id = str(signature_document.get("key_id") or "")
    if not key_id:
        return VerificationResult(False, "SIGNATURE_KEY_ID_MISSING")
    if trust_material.get("product") != PRODUCT:
        return VerificationResult(False, "TRUST_PRODUCT_MISMATCH", key_id)
    revoked = trust_material.get("revoked_key_ids")
    if isinstance(revoked, list) and key_id in revoked:
        return VerificationResult(False, "SIGNATURE_KEY_REVOKED", key_id)
    key_entry = None
    keys = trust_material.get("keys")
    if isinstance(keys, list):
        for candidate in keys:
            if isinstance(candidate, Mapping) and candidate.get("key_id") == key_id:
                key_entry = candidate
                break
    if key_entry is None:
        return VerificationResult(False, "SIGNATURE_KEY_UNKNOWN", key_id)
    if key_entry.get("algorithm") != SIGNATURE_ALGORITHM:
        return VerificationResult(False, "SIGNATURE_ALGORITHM_UNSUPPORTED", key_id)
    expected_signer = str(key_entry.get("signer") or "")
    actual_signer = str(signature_document.get("signer") or "")
    if expected_signer and actual_signer and expected_signer != actual_signer:
        return VerificationResult(False, "SIGNATURE_SIGNER_MISMATCH", key_id)
    if signature_document.get("payload_sha256") != sha256_hex(payload):
        return VerificationResult(False, "SIGNATURE_PAYLOAD_DIGEST_MISMATCH", key_id)
    try:
        signature = base64.b64decode(str(signature_document.get("signature") or ""), validate=True)
    except (ValueError, TypeError):
        return VerificationResult(False, "SIGNATURE_INVALID", key_id)
    if len(signature) != 64:
        return VerificationResult(False, "SIGNATURE_INVALID", key_id)
    try:
        public_key = load_public_key(str(key_entry.get("public_key_pem") or ""))
    except SigningError:
        return VerificationResult(False, "TRUST_KEY_INVALID", key_id)
    try:
        public_key.verify(signature, payload)
    except InvalidSignature:
        return VerificationResult(False, "SIGNATURE_INVALID", key_id)
    return VerificationResult(True, "", key_id)


def write_signature_file(
    payload_path: Path,
    signature_path: Path,
    private_key: Ed25519PrivateKey,
    *,
    key_id: str,
    signer: str,
) -> dict[str, Any]:
    signature_document = sign_payload_bytes(
        payload_path.read_bytes(),
        private_key,
        key_id=key_id,
        signer=signer,
    )
    signature_path.write_bytes(canonical_json_bytes(signature_document))
    return signature_document


def verify_file_pair(
    payload_path: Path,
    signature_path: Path,
    trust_material: Mapping[str, Any],
) -> VerificationResult:
    try:
        payload = payload_path.read_bytes()
    except OSError:
        return VerificationResult(False, "PAYLOAD_MISSING")
    try:
        signature_document = json.loads(signature_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return VerificationResult(False, "SIGNATURE_FILE_UNREADABLE")
    return verify_payload_bytes(payload, signature_document, trust_material)


def read_trust_file(path: Path | str) -> dict[str, Any]:
    trust_path = Path(path)
    if not trust_path.is_file():
        raise SigningError("TRUST_FILE_MISSING", f"trust material not found: {trust_path}")
    try:
        data = json.loads(trust_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise SigningError("TRUST_FILE_INVALID", f"cannot read trust material: {exc}") from exc
    if not isinstance(data, dict):
        raise SigningError("TRUST_FILE_INVALID", "trust material must be an object")
    return data


def default_trust_filename() -> str:
    return TRUST_FILENAME
