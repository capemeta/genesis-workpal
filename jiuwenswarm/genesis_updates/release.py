"""WorkPal release bundle preparation, signing, verification and fixtures.

Build order is fixed: derive the install description from one build input,
sign the description, package the artifact (which embeds that description),
then compute the final artifact digest and the signed outer release manifest.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import shutil
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from jiuwenswarm.genesis_updates.identity import (
    INSTALL_DESCRIPTION_FILENAME,
    INSTALL_DESCRIPTION_SIGNATURE_FILENAME,
    PHASE1_TARGET_KEYS,
    PRODUCT,
    RELEASE_MANIFEST_FILENAME,
    RELEASE_MANIFEST_SIGNATURE_FILENAME,
    TRUST_FILENAME,
    IdentityError,
    derive_install_description,
    target_profile_for,
    validate_install_description,
)
from jiuwenswarm.genesis_updates.signing import (
    SigningError,
    build_trust_material,
    canonical_json_bytes,
    compact_json_bytes,
    generate_ed25519_from_seed,
    load_private_key,
    make_trust_key,
    private_key_pem,
    read_trust_file,
    sha256_hex,
    sign_payload_bytes,
    verify_file_pair,
    verify_payload_bytes,
)

RELEASE_INPUT_FILENAME = "release-input.json"
FIXTURE_TRUST_DOMAIN = "workpal-test"
PRODUCTION_TRUST_DOMAIN = "workpal-production"
TEST_KEY_ID_PREFIX = "test-"
FIXTURE_SEED = hashlib.sha256(b"workpal-update-fixture-key-v1").digest()
FIXTURE_KEY_ID = "test-workpal-update-release-v1"
FIXTURE_SIGNER = "WorkPal Test Fixture (NOT FOR PRODUCTION)"
FIXTURE_DISPLAY_VERSION = "0.2.10"
FIXTURE_BUILDS = (230, 231)
FIXTURE_PROFILE_IDS = ("win-x64-user-exe", "kylin10-la1-deb")


class ReleaseError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class VerificationResult:
    ok: bool
    codes: list[str] = field(default_factory=list)
    manifest: dict[str, Any] | None = None
    identity: dict[str, Any] | None = None
    key_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "codes": list(self.codes),
            "key_id": self.key_id,
            "manifest": self.manifest,
            "identity": self.identity,
        }


def _assert_not_test_key_material(
    *,
    key_path: Path | None,
    key_id: str,
    trust_domain: str,
    fixture: bool,
    allow_test_keys: bool,
) -> None:
    if allow_test_keys:
        return
    lowered = key_id.lower()
    if (
        fixture
        or lowered.startswith(TEST_KEY_ID_PREFIX)
        or trust_domain.endswith("-test")
        or trust_domain == FIXTURE_TRUST_DOMAIN
    ):
        raise ReleaseError("TEST_KEY_NOT_ALLOWED", "test keys and test trust domains cannot build production releases")
    if key_path is not None:
        parts = {part.lower() for part in Path(key_path).resolve().parts}
        if "fixtures" in parts and "tests" in parts:
            raise ReleaseError("TEST_KEY_NOT_ALLOWED", "signing key inside tests/fixtures is test material only")


def prepare_release(
    out_dir: Path | str,
    build_input: Mapping[str, Any],
    *,
    signing_key_path: Path | str | None = None,
    private_key: Ed25519PrivateKey | None = None,
    key_id: str,
    signer: str,
    trust_domain: str = PRODUCTION_TRUST_DOMAIN,
    allow_test_keys: bool = False,
    fixture: bool = False,
    require_phase1: bool = True,
) -> dict[str, Any]:
    """Derive and sign the install description into an isolated directory."""

    _assert_not_test_key_material(
        key_path=Path(signing_key_path) if signing_key_path is not None else None,
        key_id=key_id,
        trust_domain=trust_domain,
        fixture=fixture,
        allow_test_keys=allow_test_keys,
    )
    try:
        description = derive_install_description(
            build_input,
            trust_domain=trust_domain,
            trust_root_ref=TRUST_FILENAME,
        )
    except IdentityError as exc:
        raise ReleaseError(exc.code, str(exc)) from exc
    if require_phase1 and description["target_key"] not in PHASE1_TARGET_KEYS:
        raise ReleaseError(
            "TARGET_NOT_ALLOWED",
            f"target is not enabled for the first release phase: {description['target_key']}",
        )

    if private_key is None:
        if signing_key_path is None:
            raise ReleaseError("SIGNING_KEY_MISSING", "a release signing key is required")
        try:
            private_key = load_private_key(signing_key_path)
        except SigningError as exc:
            raise ReleaseError(exc.code, str(exc)) from exc

    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    description_path = target / INSTALL_DESCRIPTION_FILENAME
    signature_path = target / INSTALL_DESCRIPTION_SIGNATURE_FILENAME
    trust_path = target / TRUST_FILENAME

    description_path.write_bytes(canonical_json_bytes(description))
    trust_material = build_trust_material(
        [make_trust_key(private_key, key_id=key_id, signer=signer)],
        trust_domain=trust_domain,
        test_only=fixture or trust_domain == FIXTURE_TRUST_DOMAIN,
    )
    trust_path.write_bytes(canonical_json_bytes(trust_material))
    signature_path.write_bytes(
        canonical_json_bytes(
            sign_payload_bytes(
                description_path.read_bytes(),
                private_key,
                key_id=key_id,
                signer=signer,
            )
        )
    )
    verification = verify_file_pair(description_path, signature_path, trust_material)
    if not verification.ok:
        raise ReleaseError(verification.code, "signed install description failed verification")

    release_input_path = target / RELEASE_INPUT_FILENAME
    release_input_path.write_bytes(canonical_json_bytes({
        "schema_version": 1,
        "build_input": dict(build_input),
        "description": description,
        "trust_domain": trust_domain,
        "signer": signer,
        "key_id": key_id,
        "fixture": bool(fixture),
    }))
    return {
        "description": description,
        "paths": {
            "description": str(description_path),
            "signature": str(signature_path),
            "trust": str(trust_path),
            "release_input": str(release_input_path),
        },
    }


def _manifest_target_fields(description: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "profile_id",
        "os_profile",
        "package_arch",
        "native_arch_tag",
        "package_type",
        "install_scope",
        "update_method",
        "app_id",
        "deb_arch",
    )
    return {key: description[key] for key in keys if key in description}


def _load_bundle_identity(bundle_dir: Path) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    try:
        description = json.loads((bundle_dir / INSTALL_DESCRIPTION_FILENAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        description = None
    try:
        trust = json.loads((bundle_dir / TRUST_FILENAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        trust = None
    release_input_fixture = False
    try:
        release_input = json.loads((bundle_dir / RELEASE_INPUT_FILENAME).read_text(encoding="utf-8"))
        release_input_fixture = bool(release_input.get("fixture"))
    except (OSError, UnicodeError, ValueError, AttributeError):
        release_input_fixture = False
    return description, trust, release_input_fixture


def finalize_release(
    out_dir: Path | str,
    artifact_path: Path | str,
    *,
    signing_key_path: Path | str | None = None,
    private_key: Ed25519PrivateKey | None = None,
    key_id: str,
    signer: str,
    publisher: Mapping[str, Any] | None = None,
    allow_test_keys: bool = False,
    fixture: bool = False,
    require_phase1: bool = True,
) -> dict[str, Any]:
    """Compute the final artifact digest and write the signed outer manifest."""

    target = Path(out_dir)
    description_path = target / INSTALL_DESCRIPTION_FILENAME
    description_sig_path = target / INSTALL_DESCRIPTION_SIGNATURE_FILENAME
    trust_path = target / TRUST_FILENAME
    if not description_path.is_file() or not description_sig_path.is_file() or not trust_path.is_file():
        raise ReleaseError("PREPARE_REQUIRED", "prepare_release must run before finalize_release")
    try:
        description = json.loads(description_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ReleaseError("INSTALL_DESCRIPTION_INVALID", f"cannot read install description: {exc}") from exc
    trust_domain = str((description.get("update_source") or {}).get("trust_domain") or "")
    _assert_not_test_key_material(
        key_path=Path(signing_key_path) if signing_key_path is not None else None,
        key_id=key_id,
        trust_domain=trust_domain,
        fixture=fixture,
        allow_test_keys=allow_test_keys,
    )
    if private_key is None:
        if signing_key_path is None:
            raise ReleaseError("SIGNING_KEY_MISSING", "a release signing key is required")
        try:
            private_key = load_private_key(signing_key_path)
        except SigningError as exc:
            raise ReleaseError(exc.code, str(exc)) from exc

    source_artifact = Path(artifact_path)
    if not source_artifact.is_file():
        raise ReleaseError("ARTIFACT_MISSING", f"artifact not found: {source_artifact}")
    dest_artifact = target / source_artifact.name
    if source_artifact.resolve() != dest_artifact.resolve():
        shutil.copy2(source_artifact, dest_artifact)

    artifact_bytes = dest_artifact.read_bytes()
    trust_material = read_trust_file(trust_path)
    description_check = verify_file_pair(description_path, description_sig_path, trust_material)
    if not description_check.ok:
        raise ReleaseError(description_check.code, "install description signature is invalid")
    identity = validate_install_description(description, require_phase1=require_phase1)
    if identity.status != "verified":
        raise ReleaseError(identity.reason, "install description is not valid for release")

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "product": PRODUCT,
        "edition": description["edition"],
        "series": description["series"],
        "target_key": description["target_key"],
        "build_no": description["build_no"],
        "display_version": description["display_version"],
        "native_version": description["native_version"],
        "target": _manifest_target_fields(description),
        "artifact": {
            "filename": dest_artifact.name,
            "bytes": len(artifact_bytes),
            "sha256": sha256_hex(artifact_bytes),
            "package_type": description["package_type"],
        },
        "install_description": {
            "filename": INSTALL_DESCRIPTION_FILENAME,
            "bytes": description_path.stat().st_size,
            "sha256": sha256_hex(description_path.read_bytes()),
            "signature_filename": INSTALL_DESCRIPTION_SIGNATURE_FILENAME,
            "signature_sha256": sha256_hex(description_sig_path.read_bytes()),
        },
        "trust": {
            "filename": TRUST_FILENAME,
            "sha256": sha256_hex(trust_path.read_bytes()),
        },
        "fixture": bool(fixture),
    }
    if publisher:
        manifest["publisher"] = dict(publisher)
    manifest_path = target / RELEASE_MANIFEST_FILENAME
    manifest_sig_path = target / RELEASE_MANIFEST_SIGNATURE_FILENAME
    manifest_path.write_bytes(canonical_json_bytes(manifest))
    manifest_sig_path.write_bytes(
        canonical_json_bytes(
            sign_payload_bytes(
                manifest_path.read_bytes(),
                private_key,
                key_id=key_id,
                signer=signer,
            )
        )
    )
    outcome = verify_release_bundle(
        target,
        allow_test=fixture or allow_test_keys,
        require_phase1=require_phase1,
    )
    if not outcome.ok:
        raise ReleaseError(outcome.codes[0] if outcome.codes else "VERIFY_FAILED", f"release bundle verification failed: {outcome.codes}")
    release_input_path = target / RELEASE_INPUT_FILENAME
    if release_input_path.exists():
        release_input_path.unlink()
    return manifest


# ── deterministic fixture package builders ───────────────────────────────────


def _tar_gz_bytes(members: dict[str, bytes]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for name in sorted(members):
            info = tarfile.TarInfo(name=name)
            data = members[name]
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            archive.addfile(info, io.BytesIO(data))
    compressed = io.BytesIO()
    with gzip.GzipFile(fileobj=compressed, mode="wb", mtime=0) as stream:
        stream.write(raw.getvalue())
    return compressed.getvalue()


def _ar_member(name: str, data: bytes) -> bytes:
    header = (
        f"{name:<16}"
        f"{0:<12}"
        f"{0:<6}"
        f"{0:<6}"
        f"{'100644':<8}"
        f"{len(data):<10}"
        "`\n"
    ).encode("ascii")
    if len(header) != 60:
        raise ReleaseError("AR_HEADER_INVALID", "invalid ar member header length")
    payload = data if len(data) % 2 == 0 else data + b"\n"
    return header + payload


def _ar_bytes(members: list[tuple[str, bytes]]) -> bytes:
    return b"!<arch>\n" + b"".join(_ar_member(name, data) for name, data in members)


def build_fixture_package_bytes(
    description: Mapping[str, Any],
    description_bytes: bytes,
    description_signature_bytes: bytes,
    trust_bytes: bytes,
    *,
    fixture: bool = True,
) -> bytes:
    profile = target_profile_for(description["target_key"])
    package_json = compact_json_bytes({
        "name": "workpal-desktop",
        "version": description["display_version"],
        "fixture": bool(fixture),
        "workpal": {
            "product": PRODUCT,
            "edition": description["edition"],
            "target_key": description["target_key"],
            "build_no": description["build_no"],
            "display_version": description["display_version"],
            "native_version": description["native_version"],
            "package_type": description["package_type"],
        },
    })
    update_prefix = "./opt/workpal/resources/app/workpal-update/"
    files = {
        "resources/app/package.json": package_json,
        "resources/app/workpal-update/install-description.json": description_bytes,
        "resources/app/workpal-update/install-description.sig.json": description_signature_bytes,
        "resources/app/workpal-update/trust.json": trust_bytes,
    }
    if profile.package_type == "deb":
        control = (
            "Package: workpal\n"
            f"Version: {description['native_version']}\n"
            "Section: utils\n"
            "Priority: optional\n"
            f"Architecture: {description.get('deb_arch') or profile.deb_arch}\n"
            "Installed-Size: 1\n"
            "Maintainer: WorkPal Fixture <fixture@example.invalid>\n"
            "Description: WorkPal sanitized packaging fixture (test only)\n"
        ).encode("utf-8")
        data_tar = {
            f"{update_prefix}{name}": data
            for name, data in (
                ("install-description.json", description_bytes),
                ("install-description.sig.json", description_signature_bytes),
                ("trust.json", trust_bytes),
            )
        }
        data_tar["./opt/workpal/resources/app/package.json"] = package_json
        return _ar_bytes([
            ("debian-binary", b"2.0\n"),
            ("control.tar.gz", _tar_gz_bytes({"./control": control})),
            ("data.tar.gz", _tar_gz_bytes(data_tar)),
        ])
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, files[name])
    return buffer.getvalue()


def read_deb_control(data: bytes) -> dict[str, str]:
    """Read DEBIAN/control fields from a gzip-compressed .deb (fixture or real)."""

    if not data.startswith(b"!<arch>\n"):
        raise ReleaseError("PACKAGE_FORMAT_INVALID", "not an ar archive")
    offset = 8
    control_gz = None
    while offset + 60 <= len(data):
        header = data[offset:offset + 60]
        offset += 60
        name = header[:16].decode("ascii", errors="replace").strip().rstrip("/")
        size_text = header[48:58].decode("ascii", errors="replace").strip()
        try:
            size = int(size_text)
        except ValueError as exc:
            raise ReleaseError("PACKAGE_FORMAT_INVALID", "invalid ar member size") from exc
        payload = data[offset:offset + size]
        offset += size + (size % 2)
        if name in {"control.tar.gz", "control.tar"}:
            control_gz = payload
            break
    if control_gz is None:
        raise ReleaseError("PACKAGE_FORMAT_INVALID", "control archive missing")
    try:
        raw = gzip.decompress(control_gz)
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for member in archive.getmembers():
                if member.name in {"./control", "control"}:
                    text = archive.extractfile(member).read().decode("utf-8")  # type: ignore[union-attr]
                    break
            else:
                raise ReleaseError("PACKAGE_FORMAT_INVALID", "control file missing")
    except (OSError, tarfile.TarError, UnicodeError) as exc:
        raise ReleaseError("PACKAGE_FORMAT_INVALID", f"cannot read control archive: {exc}") from exc
    fields: dict[str, str] = {}
    last_key = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        if line[:1] in {" ", "\t"} and last_key:
            fields[last_key] += "\n" + line.strip()
            continue
        key, _, value = line.partition(":")
        last_key = key.strip()
        fields[last_key] = value.strip()
    return fields


def _read_fixture_exe_package_json(data: bytes) -> dict[str, Any] | None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            raw = archive.read("resources/app/package.json")
    except (zipfile.BadZipFile, KeyError, OSError):
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


# ── verification ─────────────────────────────────────────────────────────────


def verify_release_bundle(
    bundle_dir: Path | str,
    *,
    trust_path: Path | str | None = None,
    expected_target_key: str | None = None,
    expected_edition: str | None = None,
    allowed_targets: set[str] | frozenset[str] | None = None,
    allow_test: bool = False,
    require_phase1: bool = True,
) -> VerificationResult:
    """Verify an outer manifest, the embedded description and the artifact."""

    base = Path(bundle_dir)
    codes: list[str] = []
    manifest_path = base / RELEASE_MANIFEST_FILENAME
    manifest_sig_path = base / RELEASE_MANIFEST_SIGNATURE_FILENAME
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return VerificationResult(False, ["RELEASE_MANIFEST_UNREADABLE"])
    if not isinstance(manifest, dict):
        return VerificationResult(False, ["RELEASE_MANIFEST_INVALID"])
    try:
        bundle_trust = read_trust_file(trust_path if trust_path is not None else (base / TRUST_FILENAME))
    except SigningError as exc:
        return VerificationResult(False, [exc.code], manifest)

    if not allow_test and (bundle_trust.get("test_only") is True or bundle_trust.get("trust_domain") == FIXTURE_TRUST_DOMAIN):
        codes.append("TEST_TRUST_NOT_ALLOWED")
    manifest_sig = verify_file_pair(manifest_path, manifest_sig_path, bundle_trust)
    if not manifest_sig.ok:
        codes.append(manifest_sig.code)

    description_path = base / INSTALL_DESCRIPTION_FILENAME
    description_sig_path = base / INSTALL_DESCRIPTION_SIGNATURE_FILENAME
    try:
        description = json.loads(description_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        codes.append("INSTALL_DESCRIPTION_INVALID")
        return VerificationResult(False, codes, manifest)
    description_sig = verify_file_pair(description_path, description_sig_path, bundle_trust)
    if not description_sig.ok:
        codes.append(description_sig.code)

    description_fields = manifest.get("install_description")
    if not isinstance(description_fields, Mapping):
        codes.append("MANIFEST_DESCRIPTION_REF_MISSING")
    else:
        desc_bytes = description_path.read_bytes()
        if description_fields.get("sha256") != sha256_hex(desc_bytes):
            codes.append("DESCRIPTION_DIGEST_MISMATCH")
        if description_fields.get("bytes") != len(desc_bytes):
            codes.append("DESCRIPTION_SIZE_MISMATCH")
        try:
            sig_bytes = description_sig_path.read_bytes()
            if description_fields.get("signature_sha256") != sha256_hex(sig_bytes):
                codes.append("DESCRIPTION_SIGNATURE_DIGEST_MISMATCH")
        except OSError:
            codes.append("DESCRIPTION_SIGNATURE_DIGEST_MISMATCH")
    trust_fields = manifest.get("trust")
    if not isinstance(trust_fields, Mapping):
        codes.append("MANIFEST_TRUST_REF_MISSING")
    elif trust_fields.get("sha256") != sha256_hex((base / TRUST_FILENAME).read_bytes()):
        codes.append("TRUST_DIGEST_MISMATCH")

    identity = validate_install_description(description, require_phase1=False, allow_test_domain=allow_test)
    if identity.status != "verified":
        codes.append(identity.reason or "IDENTITY_INVALID")
    else:
        for key in ("product", "edition", "series", "target_key", "build_no", "display_version", "native_version"):
            if manifest.get(key) != description.get(key):
                codes.append("TARGET_MISMATCH" if key in {"edition", "target_key"} else "MANIFEST_IDENTITY_MISMATCH")
                break
        manifest_target = manifest.get("target")
        expected_target_fields = _manifest_target_fields(description)
        if not isinstance(manifest_target, Mapping):
            codes.append("TARGET_MISMATCH")
        else:
            for key, value in expected_target_fields.items():
                if manifest_target.get(key) != value:
                    codes.append("TARGET_MISMATCH")
                    break
        try:
            if identity.native_version != description.get("native_version"):
                codes.append("NATIVE_VERSION_MISMATCH")
        except Exception:  # noqa: BLE001 - defensive; identity already validated
            codes.append("NATIVE_VERSION_MISMATCH")

    if expected_target_key is not None and manifest.get("target_key") != expected_target_key:
        codes.append("TARGET_MISMATCH")
    if expected_edition is not None and manifest.get("edition") != expected_edition:
        codes.append("TARGET_MISMATCH")
    if require_phase1:
        if manifest.get("target_key") not in PHASE1_TARGET_KEYS:
            codes.append("TARGET_NOT_ALLOWED")
    if allowed_targets is not None and manifest.get("target_key") not in allowed_targets:
        codes.append("TARGET_NOT_ALLOWED")

    artifact_fields = manifest.get("artifact")
    if not isinstance(artifact_fields, Mapping):
        codes.append("MANIFEST_ARTIFACT_REF_MISSING")
    else:
        artifact_name = str(artifact_fields.get("filename") or "")
        artifact_path = base / artifact_name
        if not artifact_name or not artifact_path.is_file():
            codes.append("ARTIFACT_MISSING")
        else:
            artifact_bytes = artifact_path.read_bytes()
            if len(artifact_bytes) != artifact_fields.get("bytes"):
                codes.append("ARTIFACT_SIZE_MISMATCH")
            if sha256_hex(artifact_bytes) != artifact_fields.get("sha256"):
                codes.append("ARTIFACT_DIGEST_MISMATCH")
            package_type = description.get("package_type")
            if package_type == "deb":
                try:
                    control = read_deb_control(artifact_bytes)
                except ReleaseError as exc:
                    codes.append(exc.code)
                else:
                    if control.get("Package") != "workpal":
                        codes.append("PACKAGE_METADATA_MISMATCH")
                    if control.get("Version") != description.get("native_version"):
                        codes.append("PACKAGE_METADATA_MISMATCH")
                    if control.get("Architecture") != description.get("deb_arch"):
                        codes.append("PACKAGE_METADATA_MISMATCH")
            elif package_type == "exe" and bool(manifest.get("fixture")):
                package_json = _read_fixture_exe_package_json(artifact_bytes)
                if package_json is None:
                    codes.append("PACKAGE_METADATA_MISMATCH")
                else:
                    workpal = package_json.get("workpal") if isinstance(package_json.get("workpal"), dict) else {}
                    if (
                        package_json.get("version") != description.get("display_version")
                        or workpal.get("build_no") != description.get("build_no")
                        or workpal.get("native_version") != description.get("native_version")
                        or workpal.get("target_key") != description.get("target_key")
                        or workpal.get("edition") != description.get("edition")
                    ):
                        codes.append("PACKAGE_METADATA_MISMATCH")

    return VerificationResult(
        ok=not codes,
        codes=codes,
        manifest=manifest,
        identity=identity.to_dict(),
        key_id=manifest_sig.key_id,
    )


# ── reproducible sanitized fixtures ──────────────────────────────────────────


def _fixture_artifact_filename(description: Mapping[str, Any]) -> str:
    if description["package_type"] == "deb":
        return f"workpal_{description['edition']}_{description['native_version']}_{description['deb_arch']}.deb"
    return (
        f"workpal-{description['edition']}-{description['build_no']}"
        f"-{description['native_arch_tag']}-{description['install_scope']}.exe"
    )


def _create_fixture_bundle(
    case_dir: Path,
    build_input: Mapping[str, Any],
    private_key: Ed25519PrivateKey,
    *,
    require_phase1: bool = True,
    tamper_byte: bool = False,
    corrupt_manifest_signature: bool = False,
    wrong_target_manifest: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if case_dir.exists():
        shutil.rmtree(case_dir)
    case_dir.mkdir(parents=True, exist_ok=True)
    prepared = prepare_release(
        case_dir,
        build_input,
        private_key=private_key,
        key_id=FIXTURE_KEY_ID,
        signer=FIXTURE_SIGNER,
        trust_domain=FIXTURE_TRUST_DOMAIN,
        allow_test_keys=True,
        fixture=True,
        require_phase1=require_phase1,
    )
    description = prepared["description"]
    paths = prepared["paths"]
    artifact_bytes = build_fixture_package_bytes(
        description,
        Path(paths["description"]).read_bytes(),
        Path(paths["signature"]).read_bytes(),
        Path(paths["trust"]).read_bytes(),
        fixture=True,
    )
    artifact_name = _fixture_artifact_filename(description)
    artifact_temp = case_dir / artifact_name
    artifact_temp.write_bytes(artifact_bytes)
    if wrong_target_manifest is not None:
        # Write a manifest whose signed target differs from the embedded,
        # independently signed install description.
        manifest = {
            "schema_version": 1,
            "product": PRODUCT,
            "edition": wrong_target_manifest["edition"],
            "series": wrong_target_manifest["series"],
            "target_key": wrong_target_manifest["target_key"],
            "build_no": wrong_target_manifest["build_no"],
            "display_version": wrong_target_manifest["display_version"],
            "native_version": wrong_target_manifest["native_version"],
            "target": _manifest_target_fields(wrong_target_manifest),
            "artifact": {
                "filename": artifact_name,
                "bytes": len(artifact_bytes),
                "sha256": sha256_hex(artifact_bytes),
                "package_type": description["package_type"],
            },
            "install_description": {
                "filename": INSTALL_DESCRIPTION_FILENAME,
                "bytes": (case_dir / INSTALL_DESCRIPTION_FILENAME).stat().st_size,
                "sha256": sha256_hex((case_dir / INSTALL_DESCRIPTION_FILENAME).read_bytes()),
                "signature_filename": INSTALL_DESCRIPTION_SIGNATURE_FILENAME,
                "signature_sha256": sha256_hex((case_dir / INSTALL_DESCRIPTION_SIGNATURE_FILENAME).read_bytes()),
            },
            "trust": {
                "filename": TRUST_FILENAME,
                "sha256": sha256_hex((case_dir / TRUST_FILENAME).read_bytes()),
            },
            "fixture": True,
        }
        manifest_bytes = canonical_json_bytes(manifest)
        (case_dir / RELEASE_MANIFEST_FILENAME).write_bytes(manifest_bytes)
        signature_document = sign_payload_bytes(
            manifest_bytes,
            private_key,
            key_id=FIXTURE_KEY_ID,
            signer=FIXTURE_SIGNER,
        )
        (case_dir / RELEASE_MANIFEST_SIGNATURE_FILENAME).write_bytes(canonical_json_bytes(signature_document))
        release_input = case_dir / RELEASE_INPUT_FILENAME
        if release_input.exists():
            release_input.unlink()
    else:
        finalize_release(
            case_dir,
            artifact_temp,
            private_key=private_key,
            key_id=FIXTURE_KEY_ID,
            signer=FIXTURE_SIGNER,
            allow_test_keys=True,
            fixture=True,
            require_phase1=require_phase1,
        )
        if corrupt_manifest_signature:
            manifest_sig_path = case_dir / RELEASE_MANIFEST_SIGNATURE_FILENAME
            document = json.loads(manifest_sig_path.read_text(encoding="utf-8"))
            raw = bytearray(base64.b64decode(document["signature"]))
            raw[-1] ^= 0xFF
            document["signature"] = base64.b64encode(bytes(raw)).decode("ascii")
            manifest_sig_path.write_bytes(canonical_json_bytes(document))
        if tamper_byte:
            tamper_path = case_dir / artifact_name
            mutated = bytearray(tamper_path.read_bytes())
            mutated[-1] ^= 0x5A
            tamper_path.write_bytes(bytes(mutated))
    return {
        "description": description,
        "artifact_filename": artifact_name,
        "artifact_bytes": (case_dir / artifact_name).stat().st_size,
        "artifact_sha256": sha256_hex((case_dir / artifact_name).read_bytes()),
        "paths": {key: str(Path(value).relative_to(case_dir)) for key, value in paths.items()},
    }


def generate_fixtures(out_dir: Path | str) -> dict[str, Any]:
    """Regenerate the deterministic, sanitized P0-1 fixtures for P0-2."""

    root = Path(out_dir)
    if root.exists():
        shutil.rmtree(root)
    (root / "cases").mkdir(parents=True)
    private_key = generate_ed25519_from_seed(FIXTURE_SEED)
    key_dir = root / "test_keys"
    key_dir.mkdir(parents=True)
    (key_dir / "test-ONLY-ed25519-private.pem").write_text(private_key_pem(private_key), encoding="ascii")
    trust_material = build_trust_material(
        [make_trust_key(private_key, key_id=FIXTURE_KEY_ID, signer=FIXTURE_SIGNER)],
        trust_domain=FIXTURE_TRUST_DOMAIN,
        test_only=True,
    )
    (key_dir / "trust-test.json").write_bytes(canonical_json_bytes(trust_material))

    cases: list[dict[str, Any]] = []
    valid_build_inputs: dict[str, dict[str, Any]] = {}
    for edition in ("personal", "enterprise"):
        for profile_id in FIXTURE_PROFILE_IDS:
            for build_no in FIXTURE_BUILDS:
                target_key = f"wp-{edition}-{profile_id}"
                build_input = {
                    "product": PRODUCT,
                    "edition": edition,
                    "series": "regular",
                    "build_no": build_no,
                    "display_version": FIXTURE_DISPLAY_VERSION,
                    "target_key": target_key,
                    "app_id": f"workpal-{edition}-example",
                    "source_ref": f"fixture-build-{build_no}",
                }
                case_id = f"valid-{edition}-{profile_id}-{build_no}"
                case_dir = root / "cases" / case_id
                info = _create_fixture_bundle(case_dir, build_input, private_key)
                outcome = verify_release_bundle(case_dir, allow_test=True, require_phase1=True)
                if not outcome.ok:
                    raise ReleaseError("FIXTURE_INVALID", f"generated fixture failed verification: {case_id} {outcome.codes}")
                valid_build_inputs[case_id] = build_input
                cases.append({
                    "id": case_id,
                    "kind": "valid",
                    "directory": f"cases/{case_id}",
                    "expected": {"valid": True, "error_codes": []},
                    "edition": edition,
                    "target_key": target_key,
                    "profile_id": profile_id,
                    "build_no": build_no,
                    "display_version": FIXTURE_DISPLAY_VERSION,
                    "native_version": info["description"]["native_version"],
                    "artifact_filename": info["artifact_filename"],
                    "artifact_bytes": info["artifact_bytes"],
                    "artifact_sha256": info["artifact_sha256"],
                })

    # Tampered artifact bytes (same length, digest no longer matches manifest).
    tampered_input = valid_build_inputs["valid-personal-win-x64-user-exe-230"]
    tampered_dir = root / "cases" / "negative-tampered-byte"
    tampered = _create_fixture_bundle(tampered_dir, tampered_input, private_key, tamper_byte=True)
    tampered_outcome = verify_release_bundle(tampered_dir, allow_test=True, require_phase1=True)
    cases.append({
        "id": "negative-tampered-byte",
        "kind": "tampered_byte",
        "directory": "cases/negative-tampered-byte",
        "expected": {"valid": False, "error_codes": ["ARTIFACT_DIGEST_MISMATCH"]},
        "edition": tampered["description"]["edition"],
        "target_key": tampered["description"]["target_key"],
        "profile_id": tampered["description"]["profile_id"],
        "build_no": tampered["description"]["build_no"],
        "display_version": tampered["description"]["display_version"],
        "native_version": tampered["description"]["native_version"],
        "artifact_filename": tampered["artifact_filename"],
        "artifact_bytes": tampered["artifact_bytes"],
        "artifact_sha256": tampered["artifact_sha256"],
        "verified_error_codes": tampered_outcome.codes,
    })

    # Wrong manifest signature (signature bytes corrupted after signing).
    bad_sig_input = valid_build_inputs["valid-enterprise-kylin10-la1-deb-230"]
    bad_sig_dir = root / "cases" / "negative-bad-signature"
    bad_sig = _create_fixture_bundle(
        bad_sig_dir, bad_sig_input, private_key, corrupt_manifest_signature=True,
    )
    bad_sig_outcome = verify_release_bundle(bad_sig_dir, allow_test=True, require_phase1=True)
    cases.append({
        "id": "negative-bad-signature",
        "kind": "bad_signature",
        "directory": "cases/negative-bad-signature",
        "expected": {"valid": False, "error_codes": ["SIGNATURE_INVALID"]},
        "edition": bad_sig["description"]["edition"],
        "target_key": bad_sig["description"]["target_key"],
        "profile_id": bad_sig["description"]["profile_id"],
        "build_no": bad_sig["description"]["build_no"],
        "display_version": bad_sig["description"]["display_version"],
        "native_version": bad_sig["description"]["native_version"],
        "artifact_filename": bad_sig["artifact_filename"],
        "artifact_bytes": bad_sig["artifact_bytes"],
        "artifact_sha256": bad_sig["artifact_sha256"],
        "verified_error_codes": bad_sig_outcome.codes,
    })

    # Signed manifest points at a different target than the embedded description.
    source_input = valid_build_inputs["valid-enterprise-kylin10-la1-deb-230"]
    wrong_target = derive_install_description(valid_build_inputs["valid-personal-kylin10-la1-deb-230"])
    wrong_target_dir = root / "cases" / "negative-wrong-target"
    wrong = _create_fixture_bundle(
        wrong_target_dir, source_input, private_key, wrong_target_manifest=wrong_target,
    )
    wrong_outcome = verify_release_bundle(wrong_target_dir, allow_test=True, require_phase1=True)
    cases.append({
        "id": "negative-wrong-target",
        "kind": "wrong_target",
        "directory": "cases/negative-wrong-target",
        "expected": {"valid": False, "error_codes": ["TARGET_MISMATCH"]},
        "edition": wrong["description"]["edition"],
        "target_key": wrong["description"]["target_key"],
        "profile_id": wrong["description"]["profile_id"],
        "build_no": wrong["description"]["build_no"],
        "display_version": wrong["description"]["display_version"],
        "native_version": wrong["description"]["native_version"],
        "artifact_filename": wrong["artifact_filename"],
        "artifact_bytes": wrong["artifact_bytes"],
        "artifact_sha256": wrong["artifact_sha256"],
        "verified_error_codes": wrong_outcome.codes,
    })

    # New World ABI 2 counterexample: internally consistent but not allowed in phase 1.
    abi2_input = {
        "product": PRODUCT,
        "edition": "personal",
        "series": "regular",
        "build_no": 230,
        "display_version": FIXTURE_DISPLAY_VERSION,
        "target_key": "wp-personal-kylin10-la2-deb",
        "app_id": "workpal-personal-example",
        "source_ref": "fixture-abi2",
    }
    abi2_dir = root / "cases" / "negative-abi2"
    abi2 = _create_fixture_bundle(abi2_dir, abi2_input, private_key, require_phase1=False)
    abi2_outcome = verify_release_bundle(abi2_dir, allow_test=True, require_phase1=True)
    cases.append({
        "id": "negative-abi2",
        "kind": "abi2",
        "directory": "cases/negative-abi2",
        "expected": {"valid": False, "error_codes": ["TARGET_NOT_ALLOWED"]},
        "edition": abi2["description"]["edition"],
        "target_key": abi2["description"]["target_key"],
        "profile_id": abi2["description"]["profile_id"],
        "build_no": abi2["description"]["build_no"],
        "display_version": abi2["description"]["display_version"],
        "native_version": abi2["description"]["native_version"],
        "artifact_filename": abi2["artifact_filename"],
        "artifact_bytes": abi2["artifact_bytes"],
        "artifact_sha256": abi2["artifact_sha256"],
        "verified_error_codes": abi2_outcome.codes,
    })

    index = {
        "schema_version": 1,
        "fixture_notice": (
            "SANITIZED TEST FIXTURES ONLY. Signed with a public deterministic test key; "
            "never use for production releases or as a trust root."
        ),
        "generated_by": "scripts/workpal_release.py fixtures",
        "regenerate_command": ".venv/Scripts/python.exe scripts/workpal_release.py fixtures --out tests/fixtures/workpal_updates",
        "trust_domain": FIXTURE_TRUST_DOMAIN,
        "test_key_id": FIXTURE_KEY_ID,
        "cases": cases,
    }
    (root / "index.json").write_bytes(canonical_json_bytes(index))
    (root / "README.md").write_text(_fixture_readme(), encoding="utf-8", newline="\n")
    return index


def _fixture_readme() -> str:
    return """# WorkPal 客户端更新 P0-1 脱敏夹具

> 仅用于测试与联调。签名密钥是公开、确定性的测试密钥，位于 `test_keys/`。
> 夹具包是脱敏的模拟安装包格式，不可执行、不可用于生产发布或作为信任根。

- 重建：`.venv/Scripts/python.exe scripts/workpal_release.py fixtures --out tests/fixtures/workpal_updates`
- 校验单个夹具：`.venv/Scripts/python.exe scripts/workpal_release.py verify --bundle <bundle_dir> --allow-test`
- 索引：`index.json` 列出全部 case、目标、版本、摘要与预期校验结果；`cases/<id>/` 内包含
  `install-description.json`、`install-description.sig.json`、`trust.json`、`release-manifest.json`、
  `release-manifest.sig.json` 以及最终制品（`.exe` 或 `.deb`）。

覆盖范围：
- 双版别（`personal` / `enterprise`）× 两个首批目标（`win-x64-user-exe` / `kylin10-la1-deb`）×
  两个连续构建号（230 / 231），展示版本均为 `0.2.10`，原生版本随构建号递增。
- 负例：换字节（`ARTIFACT_DIGEST_MISMATCH`）、错签名（`SIGNATURE_INVALID`）、
  错目标（`TARGET_MISMATCH`）、龙芯 abi2 反例（`TARGET_NOT_ALLOWED`）。

签名顺序：构建输入 → 派生并签名安装描述 → 封装制品（内嵌安装描述与信任材料）→
计算成品长度与 SHA-256 → 外层清单 → 外层清单签名（`release-manifest.sig.json`）。
"""


def run_fixture_verification(index_path: Path | str, *, bundle_root: Path | str | None = None) -> list[str]:
    """Verify every fixture case against its expected outcome; return failures."""

    index = json.loads(Path(index_path).read_text(encoding="utf-8"))
    root = Path(bundle_root) if bundle_root is not None else Path(index_path).parent
    failures: list[str] = []
    for case in index.get("cases", []):
        bundle = root / case["directory"]
        require_phase1 = case["kind"] != "abi2"
        outcome = verify_release_bundle(bundle, allow_test=True, require_phase1=require_phase1)
        if case["kind"] == "abi2":
            outcome = verify_release_bundle(bundle, allow_test=True, require_phase1=True)
        if bool(case["expected"]["valid"]) != outcome.ok:
            failures.append(f"{case['id']}: expected valid={case['expected']['valid']} got {outcome.codes}")
            continue
        missing = [code for code in case["expected"]["error_codes"] if code not in outcome.codes]
        if missing:
            failures.append(f"{case['id']}: missing expected codes {missing} got {outcome.codes}")
    return failures


def build_input_from_args(args: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "product": PRODUCT,
        "edition": args.edition,
        "series": "regular",
        "build_no": int(args.build_no),
        "display_version": args.display_version,
        "target_key": args.target_key,
        "app_id": args.app_id,
        "source_ref": getattr(args, "source_ref", "") or "",
    }
    for attr in ("api_base_url", "portal_url", "tuf_metadata_base_url", "expected_publisher", "apt_source_uri", "code_signing_mode"):
        value = getattr(args, attr, "") or ""
        if value:
            payload[attr] = value
    if getattr(args, "auto_update_enabled", False):
        payload["auto_update_enabled"] = True
    return payload
