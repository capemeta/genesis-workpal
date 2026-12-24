"""WorkPal install identity schema and version derivation.

The install description is the single build identity carried by WorkPal
desktop packages. Display version, native package version, target profile and
update ownership are all derived from one build input so the packaged
description, the version reported by the UI and the release manifest cannot
drift apart.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

PRODUCT = "workpal"
INSTALL_DESCRIPTION_SCHEMA_VERSION = 1
INSTALL_DESCRIPTION_FILENAME = "install-description.json"
INSTALL_DESCRIPTION_SIGNATURE_FILENAME = "install-description.sig.json"
TRUST_FILENAME = "trust.json"
RELEASE_MANIFEST_FILENAME = "release-manifest.json"
RELEASE_MANIFEST_SIGNATURE_FILENAME = "release-manifest.sig.json"

SERIES_REGULAR = "regular"
EDITIONS = ("personal", "enterprise")
UPDATE_SOURCE_ID = "workpal-official"

# Legacy upstream AppId / package identity must not be claimed automatically:
# the historical ownership of that installation identity is not confirmed yet.
LEGACY_WINDOWS_APP_ID = "{A7F3C2D1-8E4B-4F19-9A62-3E8D5B1C4F20}"
LEGACY_DEB_PACKAGE_NAME = "workpal"

_APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,95}$")
_WINDOWS_DISPLAY_VERSION_RE = re.compile(r"^\d+(?:\.\d+){0,2}$")
_DEB_UPSTREAM_VERSION_RE = re.compile(r"^[0-9][A-Za-z0-9.+:~-]*$")


class IdentityError(ValueError):
    """Raised when a build input or install description is not valid."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TargetProfile:
    profile_id: str
    target_suffix: str
    os_profile: str
    package_arch: str
    native_arch_tag: str
    package_type: str
    install_scope: str
    update_method: str
    deb_arch: str | None = None
    phase1: bool = True


TARGET_PROFILES: dict[str, TargetProfile] = {
    "win-x64-user-exe": TargetProfile(
        profile_id="win-x64-user-exe",
        target_suffix="win-x64-user-exe",
        os_profile="windows-x64-desktop",
        package_arch="x86_64",
        native_arch_tag="x64",
        package_type="exe",
        install_scope="user",
        update_method="direct",
    ),
    "kylin10-la1-deb": TargetProfile(
        profile_id="kylin10-la1-deb",
        target_suffix="kylin10-la1-deb",
        os_profile="kylin-desktop-v10-sp1-2403-abi1",
        package_arch="loongarch64",
        native_arch_tag="loongarch64",
        package_type="deb",
        install_scope="machine",
        update_method="package_manager",
        deb_arch="loongarch64",
    ),
    # New World ABI 2 is a separate future target. It exists so release and
    # runtime validation can reject it explicitly instead of conflating ABIs.
    "kylin10-la2-deb": TargetProfile(
        profile_id="kylin10-la2-deb",
        target_suffix="kylin10-la2-deb",
        os_profile="kylin-desktop-v10-sp1-2403-abi2",
        package_arch="loongarch64",
        native_arch_tag="loong64",
        package_type="deb",
        install_scope="machine",
        update_method="package_manager",
        deb_arch="loong64",
        phase1=False,
    ),
}

PROFILE_BY_TARGET_KEY: dict[str, TargetProfile] = {}
for _edition in EDITIONS:
    for _profile in TARGET_PROFILES.values():
        PROFILE_BY_TARGET_KEY[f"wp-{_edition}-{_profile.target_suffix}"] = _profile

PHASE1_TARGET_KEYS: frozenset[str] = frozenset(
    f"wp-{edition}-{profile.target_suffix}"
    for edition in EDITIONS
    for profile in TARGET_PROFILES.values()
    if profile.phase1
)


def target_key_for(edition: str, profile_id: str) -> str:
    """Return the stable installation target key for an edition and profile."""

    _validate_edition(edition)
    try:
        profile = TARGET_PROFILES[profile_id]
    except KeyError as exc:
        raise IdentityError("TARGET_UNKNOWN", f"unknown target profile: {profile_id}") from exc
    return f"wp-{edition}-{profile.target_suffix}"


def target_profile_for(target_key: str) -> TargetProfile:
    try:
        return PROFILE_BY_TARGET_KEY[target_key]
    except KeyError as exc:
        raise IdentityError("TARGET_UNKNOWN", f"unknown target key: {target_key}") from exc


def _validate_edition(edition: Any) -> str:
    if edition not in EDITIONS:
        raise IdentityError("EDITION_INVALID", f"edition must be one of {EDITIONS}: {edition!r}")
    return str(edition)


def _validate_build_no(build_no: Any) -> int:
    if isinstance(build_no, bool) or not isinstance(build_no, int) or build_no <= 0:
        raise IdentityError("BUILD_NO_INVALID", f"build_no must be a positive integer: {build_no!r}")
    return build_no


def _validate_app_id(app_id: Any) -> str:
    if isinstance(app_id, str) and (
        app_id == LEGACY_WINDOWS_APP_ID or app_id.strip("{}") == LEGACY_WINDOWS_APP_ID.strip("{}")
    ):
        raise IdentityError(
            "APP_ID_LEGACY_UNCONFIRMED",
            "the historical desktop AppId ownership is unconfirmed; old installs stay on manual recovery",
        )
    if not isinstance(app_id, str) or not _APP_ID_RE.match(app_id):
        raise IdentityError("APP_ID_INVALID", f"app_id is not a stable ASCII identifier: {app_id!r}")
    return app_id


def derive_native_version(profile: TargetProfile, display_version: str, build_no: int) -> str:
    """Map display version + build number into the package-native version."""

    _validate_build_no(build_no)
    if not isinstance(display_version, str) or not display_version.strip():
        raise IdentityError("DISPLAY_VERSION_INVALID", "display_version must be non-empty text")
    display_version = display_version.strip()
    if profile.package_type == "exe":
        if not _WINDOWS_DISPLAY_VERSION_RE.match(display_version):
            raise IdentityError(
                "DISPLAY_VERSION_INVALID",
                f"Windows native version needs numeric display_version: {display_version!r}",
            )
        if build_no > 65535:
            raise IdentityError("BUILD_NO_INVALID", "Windows PE resource build number must be <= 65535")
        parts = [int(part) for part in display_version.split(".")]
        while len(parts) < 3:
            parts.append(0)
        parts.append(build_no)
        if any(part < 0 or part > 65535 for part in parts):
            raise IdentityError("NATIVE_VERSION_INVALID", "Windows native version components must be 0..65535")
        return ".".join(str(part) for part in parts)
    if profile.package_type == "deb":
        if not _DEB_UPSTREAM_VERSION_RE.match(display_version):
            raise IdentityError(
                "DISPLAY_VERSION_INVALID",
                f"invalid Debian upstream version: {display_version!r}",
            )
        return f"{display_version}-{build_no}"
    raise IdentityError("TARGET_UNKNOWN", f"unsupported package type: {profile.package_type}")


def _validate_optional_https_url(value: Any, code: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise IdentityError(code, "configured URL must be a string")
    text = value.strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise IdentityError(code, f"configured URL must be a clean https origin/path: {text!r}")
    return text.rstrip("/")


def _extract_update_source_config(source: Mapping[str, Any]) -> dict[str, Any]:
    config: dict[str, Any] = {}
    for key in ("api_base_url", "portal_url", "tuf_metadata_base_url", "apt_source_uri"):
        cleaned = _validate_optional_https_url(source.get(key), "UPDATE_SOURCE_INVALID")
        if cleaned:
            config[key] = cleaned
    expected_publisher = source.get("expected_publisher")
    if isinstance(expected_publisher, str) and expected_publisher.strip():
        config["expected_publisher"] = expected_publisher.strip()
    code_signing_mode = source.get("code_signing_mode")
    if isinstance(code_signing_mode, str) and code_signing_mode.strip():
        mode = code_signing_mode.strip().lower()
        if mode not in {"strict", "advisory"}:
            raise IdentityError("UPDATE_SOURCE_INVALID", f"unsupported code_signing_mode: {code_signing_mode!r}")
        config["code_signing_mode"] = mode
    if isinstance(source.get("auto_update_enabled"), bool):
        config["auto_update_enabled"] = source["auto_update_enabled"]
    return config


def derive_install_description(
    build_input: Mapping[str, Any],
    *,
    trust_domain: str = "workpal-production",
    trust_root_ref: str = TRUST_FILENAME,
) -> dict[str, Any]:
    """Derive the signed install description from one release build input."""

    if not isinstance(build_input, Mapping):
        raise IdentityError("BUILD_INPUT_INVALID", "build input must be an object")
    product = build_input.get("product", PRODUCT)
    if product != PRODUCT:
        raise IdentityError("PRODUCT_INVALID", f"product must be {PRODUCT!r}: {product!r}")
    edition = _validate_edition(build_input.get("edition"))
    series = build_input.get("series", SERIES_REGULAR)
    if series != SERIES_REGULAR:
        raise IdentityError("SERIES_INVALID", f"unsupported series: {series!r}")
    target_key = build_input.get("target_key")
    if not isinstance(target_key, str) or not target_key:
        raise IdentityError("TARGET_UNKNOWN", "target_key is required")
    profile = target_profile_for(target_key)
    if not target_key.startswith(f"wp-{edition}-"):
        raise IdentityError("TARGET_EDITION_MISMATCH", "target_key does not belong to the declared edition")
    build_no = _validate_build_no(build_input.get("build_no"))
    display_version = build_input.get("display_version")
    if not isinstance(display_version, str) or not display_version.strip():
        raise IdentityError("DISPLAY_VERSION_INVALID", "display_version is required")
    display_version = display_version.strip()
    app_id = _validate_app_id(build_input.get("app_id"))
    native_version = derive_native_version(profile, display_version, build_no)

    update_source: dict[str, Any] = {
        "source_id": UPDATE_SOURCE_ID,
        "trust_domain": str(trust_domain),
        "trust_root_ref": str(trust_root_ref),
    }
    extra_source = build_input.get("update_source")
    if isinstance(extra_source, Mapping):
        update_source.update(_extract_update_source_config(extra_source))
    else:
        update_source.update(_extract_update_source_config(build_input))

    description: dict[str, Any] = {
        "schema_version": INSTALL_DESCRIPTION_SCHEMA_VERSION,
        "product": PRODUCT,
        "edition": edition,
        "series": series,
        "target_key": target_key,
        "profile_id": profile.profile_id,
        "os_profile": profile.os_profile,
        "package_arch": profile.package_arch,
        "native_arch_tag": profile.native_arch_tag,
        "package_type": profile.package_type,
        "install_scope": profile.install_scope,
        "update_method": profile.update_method,
        "app_id": app_id,
        "build_no": build_no,
        "display_version": display_version,
        "native_version": native_version,
        "update_source": update_source,
    }
    if profile.deb_arch:
        description["deb_arch"] = profile.deb_arch
    if isinstance(build_input.get("source_ref"), str) and build_input["source_ref"].strip():
        description["source_ref"] = build_input["source_ref"].strip()
    return description


@dataclass(frozen=True)
class InstallIdentity:
    status: str
    product: str = PRODUCT
    is_workpal: bool = True
    reason: str = ""
    edition: str = ""
    series: str = ""
    target_key: str = ""
    app_id: str = ""
    build_no: int = 0
    display_version: str = ""
    native_version: str = ""
    package_type: str = ""
    package_arch: str = ""
    native_arch_tag: str = ""
    install_scope: str = ""
    update_method: str = ""
    source_id: str = ""
    trust_domain: str = ""
    fixture: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "product": self.product,
            "is_workpal": self.is_workpal,
            "reason": self.reason,
            "edition": self.edition,
            "series": self.series,
            "target_key": self.target_key,
            "app_id": self.app_id,
            "build_no": self.build_no,
            "display_version": self.display_version,
            "native_version": self.native_version,
            "package_type": self.package_type,
            "package_arch": self.package_arch,
            "native_arch_tag": self.native_arch_tag,
            "install_scope": self.install_scope,
            "update_method": self.update_method,
            "source_id": self.source_id,
            "trust_domain": self.trust_domain,
            "fixture": self.fixture,
        }


def validate_install_description(
    data: Any,
    *,
    require_phase1: bool = True,
    allow_test_domain: bool = True,
) -> InstallIdentity:
    """Validate a parsed install description without trusting its source."""

    if not isinstance(data, Mapping):
        return InstallIdentity(status="invalid", reason="INSTALL_DESCRIPTION_INVALID")
    if data.get("schema_version") != INSTALL_DESCRIPTION_SCHEMA_VERSION:
        return InstallIdentity(status="invalid", reason="INSTALL_DESCRIPTION_SCHEMA_UNSUPPORTED")
    if data.get("product") != PRODUCT:
        return InstallIdentity(status="invalid", reason="PRODUCT_INVALID", is_workpal=False)
    try:
        edition = _validate_edition(data.get("edition"))
        series = str(data.get("series") or "")
        if series != SERIES_REGULAR:
            raise IdentityError("SERIES_INVALID", "unsupported series")
        target_key = str(data.get("target_key") or "")
        profile = target_profile_for(target_key)
        if not target_key.startswith(f"wp-{edition}-"):
            raise IdentityError("TARGET_EDITION_MISMATCH", "target_key edition mismatch")
        build_no = _validate_build_no(data.get("build_no"))
        display_version = str(data.get("display_version") or "")
        app_id = _validate_app_id(data.get("app_id"))
        native_version = derive_native_version(profile, display_version, build_no)
        if str(data.get("native_version") or "") != native_version:
            raise IdentityError("NATIVE_VERSION_MISMATCH", "native_version is not derived from build input")
        expected_fields = {
            "profile_id": profile.profile_id,
            "os_profile": profile.os_profile,
            "package_arch": profile.package_arch,
            "native_arch_tag": profile.native_arch_tag,
            "package_type": profile.package_type,
            "install_scope": profile.install_scope,
            "update_method": profile.update_method,
        }
        if profile.deb_arch:
            expected_fields["deb_arch"] = profile.deb_arch
        for key, expected in expected_fields.items():
            if data.get(key) != expected:
                raise IdentityError("TARGET_PROFILE_MISMATCH", f"field {key} does not match target profile")
        update_source = data.get("update_source")
        if not isinstance(update_source, Mapping):
            raise IdentityError("UPDATE_SOURCE_INVALID", "update_source is required")
        if update_source.get("source_id") != UPDATE_SOURCE_ID:
            raise IdentityError("UPDATE_SOURCE_INVALID", "unsupported update source")
        trust_domain = str(update_source.get("trust_domain") or "")
        if not trust_domain:
            raise IdentityError("UPDATE_SOURCE_INVALID", "trust_domain is required")
        # Validate optional signed endpoint URLs when present.
        _extract_update_source_config(update_source)
        fixture = trust_domain.endswith("-test") or "test" in trust_domain
        if (not allow_test_domain) and fixture:
            raise IdentityError("TEST_TRUST_NOT_ALLOWED", "test trust domains are not allowed in production")
        if require_phase1 and target_key not in PHASE1_TARGET_KEYS:
            raise IdentityError("TARGET_NOT_ALLOWED", f"target is not enabled for the first phase: {target_key}")
    except IdentityError as exc:
        return InstallIdentity(status="invalid", reason=exc.code)

    return InstallIdentity(
        status="verified",
        edition=edition,
        series=series,
        target_key=target_key,
        app_id=app_id,
        build_no=build_no,
        display_version=display_version,
        native_version=native_version,
        package_type=profile.package_type,
        package_arch=profile.package_arch,
        native_arch_tag=profile.native_arch_tag,
        install_scope=profile.install_scope,
        update_method=profile.update_method,
        source_id=UPDATE_SOURCE_ID,
        trust_domain=trust_domain,
        fixture=fixture,
    )


def _candidate_description_dirs() -> list[Path]:
    candidates: list[Path] = []
    explicit = os.environ.get("WORKPAL_UPDATE_DESCRIPTION_DIR", "").strip()
    if explicit:
        candidates.append(Path(explicit))
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        # resources/backend/workswarm(.exe) -> resources/app/workpal-update
        resources = exe.parent.parent
        candidates.append(resources / "app" / "workpal-update")
        candidates.append(exe.parent / "workpal-update")
    return candidates


def load_installed_identity(
    directory: Path | str | None = None,
    *,
    require_phase1: bool = True,
) -> InstallIdentity:
    """Read the installed WorkPal identity.

    Missing or damaged descriptions still identify the surface as WorkPal
    (the product marker lives outside the description) and return a recovery
    state instead of falling back to upstream updates.
    """

    candidate_dirs = [Path(directory)] if directory is not None else _candidate_description_dirs()
    for base in candidate_dirs:
        path = base / INSTALL_DESCRIPTION_FILENAME
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return InstallIdentity(status="invalid", reason="INSTALL_DESCRIPTION_UNREADABLE")
        identity = validate_install_description(data, require_phase1=require_phase1)
        if identity.status != "verified":
            return InstallIdentity(
                status=identity.status,
                reason=identity.reason,
                is_workpal=identity.is_workpal,
            )
        from jiuwenswarm.genesis_updates.signing import (
            SigningError,
            read_trust_file,
            verify_file_pair,
        )

        trust_path = base / TRUST_FILENAME
        sig_path = base / INSTALL_DESCRIPTION_SIGNATURE_FILENAME
        if not trust_path.is_file() or not sig_path.is_file():
            return InstallIdentity(status="invalid", reason="INSTALL_SIGNATURE_MISSING")
        try:
            trust_material = read_trust_file(trust_path)
        except SigningError as exc:
            return InstallIdentity(status="invalid", reason=exc.code)
        verification = verify_file_pair(path, sig_path, trust_material)
        if not verification.ok:
            return InstallIdentity(status="invalid", reason=verification.code)
        trust_domain = trust_material.get("trust_domain")
        if isinstance(trust_domain, str) and trust_domain and trust_domain != identity.trust_domain:
            return InstallIdentity(status="invalid", reason="TRUST_DOMAIN_MISMATCH")
        if trust_material.get("test_only") is True:
            identity = replace(identity, fixture=True)
        return identity
    return InstallIdentity(status="missing", reason="INSTALL_DESCRIPTION_MISSING")
