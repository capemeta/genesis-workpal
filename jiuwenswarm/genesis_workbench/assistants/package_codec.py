"""WorkPal app_assistant ZIP package codec, scanner, risk verifier, and round-trip exporter (P7.0).

Strictly aligned with Platform ``WorkPal应用助理包格式与往返契约`` and
``contracts/workpal_assist/manifest.schema.json`` v1.0.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
import io
import json
from pathlib import PurePosixPath
import re
import stat
from typing import Any
import zipfile
import zlib

from jsonschema import Draft202012Validator
import yaml

from jiuwenswarm.genesis_workbench.assistants.schema import (
    load_json_resource,
    sha256_canonical,
)
from jiuwenswarm.genesis_workbench.assistants.vocabulary import (
    CapabilityIndex,
    check_export_portability,
    get_capability_index,
)
from jiuwenswarm.genesis_workbench.errors import WorkbenchError

PLATFORM_MANIFEST_SCHEMA_FILE = "manifest.schema.json"
SUPPORTED_MANIFEST_MAJORS = frozenset({1})

_ROOT_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
_BLOCKED_SUFFIXES = frozenset({".exe", ".dll", ".so", ".dylib", ".msi", ".scr", ".com", ".bat", ".cmd"})
_SENSITIVE_NAMES = frozenset({".env", "credentials.json", "id_rsa", "id_ed25519", ".npmrc", ".pypirc"})
_SENSITIVE_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx"})
_BINARY_MAGICS = (b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
_ALLOWED_TOP = frozenset({"manifest.json", "expert", "skills", "tests", "assets", "README.md"})
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)
_OPS_LIMIT = 2000

_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{24,}=*")),
    ("url_credentials", re.compile(r"://[^/\s:@\"']+:[^/\s@\"']+@")),
    (
        "secret_assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|access[_-]?token|password|passwd)\b[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9_\-+/=]{16,}",
        ),
    ),
)
_PATH_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("windows_user_path", re.compile(r"(?i)\b[a-z]:\\(?:users|documents and settings)\\")),
    ("unix_home_path", re.compile(r"(?:^|[\s\"'=(])/(?:Users|home)/[A-Za-z0-9._-]+/")),
)
_EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_ID_CARD_RE = re.compile(r"(?<![\dXx])\d{17}[\dXx](?![\dXx])")
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"

_ERROR_DETAIL_KEYS: dict[str, tuple[int, str]] = {
    "PAYLOAD_TOO_LARGE": (413, "workbenchAssistants.errors.payloadTooLarge"),
    "PACKAGE_SCHEMA_UNSUPPORTED": (422, "workbenchAssistants.errors.packageSchemaUnsupported"),
    "PACKAGE_INVALID": (422, "workbenchAssistants.errors.packageInvalid"),
    "PACKAGE_DIGEST_MISMATCH": (422, "workbenchAssistants.errors.packageDigestMismatch"),
    "PACKAGE_RISK_MISMATCH": (422, "workbenchAssistants.errors.packageRiskMismatch"),
    "PACKAGE_SENSITIVE_CONTENT": (422, "workbenchAssistants.errors.packageSensitiveContent"),
    "PACKAGE_REFERENCE_BROKEN": (422, "workbenchAssistants.errors.packageReferenceBroken"),
    "PACKAGE_EXPORT_BLOCKED": (422, "workbenchAssistants.errors.packageExportBlocked"),
}


class PackageContractError(WorkbenchError):
    """Structured error raised when an app_assistant ZIP violates the round-trip contract."""

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        status, detail_key = _ERROR_DETAIL_KEYS.get(code, (422, "workbenchAssistants.errors.packageInvalid"))
        merged_detail: dict[str, Any] = {"detail_key": detail_key, "reason_code": code}
        if detail:
            merged_detail.update(detail)
        super().__init__(status, code, message, detail=merged_detail)


@dataclass(frozen=True)
class ArchiveLimits:
    """Bounded memory/size limits aligned with Platform package_archive.py."""

    zip_bytes: int = 50 * 1024 * 1024
    file_bytes: int = 32 * 1024 * 1024
    total_bytes: int = 128 * 1024 * 1024
    max_files: int = 10000
    max_depth: int = 32


@dataclass(frozen=True)
class PackageFiles:
    """Safely extracted ZIP files relative to the single top-level package_key root."""

    root: str
    files: dict[str, bytes]


@dataclass(frozen=True)
class ScanFinding:
    """Single scan match recording only rule name and file path (never leaked values)."""

    rule: str
    path: str

    def to_dict(self) -> dict[str, str]:
        return {"rule": self.rule, "path": self.path}


@dataclass
class ScanReport:
    """Sensitive content & PII scan report aligned with Platform ScanReport."""

    blocking: list[ScanFinding] = field(default_factory=list)
    pii: list[ScanFinding] = field(default_factory=list)

    @property
    def pii_found(self) -> bool:
        return bool(self.pii)

    @property
    def status(self) -> str:
        return "warnings" if self.pii else "passed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "pii_found": self.pii_found,
            "blocking": [item.to_dict() for item in self.blocking],
            "pii": [item.to_dict() for item in self.pii],
        }


@dataclass(frozen=True)
class PackageDerivedRisk:
    """Independently recomputed risk declaration for a Platform manifest ZIP."""

    ceiling: int
    egress: tuple[str, ...]
    needs: tuple[str, ...]
    uses_by_flow: dict[str, tuple[str, ...]] = field(default_factory=dict)
    ceiling_by_flow: dict[str, int] = field(default_factory=dict)
    unknown_capabilities: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ceiling": self.ceiling,
            "egress": list(self.egress),
            "requires": list(self.needs),
            "uses_by_flow": {k: list(v) for k, v in self.uses_by_flow.items()},
            "ceiling_by_flow": dict(self.ceiling_by_flow),
            "unknown_capabilities": list(self.unknown_capabilities),
        }


@dataclass(frozen=True)
class InspectedPackage:
    """Validated app_assistant package with independently computed digests, risk, and scan."""

    manifest: dict[str, Any]
    root: str
    files: dict[str, bytes]
    size_bytes: int
    bundle_sha256: str
    content_digest: str
    risk: PackageDerivedRisk
    scan: ScanReport

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "package_key": self.manifest["package_key"],
            "schema_version": self.manifest["schema_version"],
            "scope": self.manifest["scope"],
            "name": self.manifest["name"],
            "description": self.manifest["description"],
            "size_bytes": self.size_bytes,
            "bundle_sha256": self.bundle_sha256,
            "content_digest": self.content_digest,
            "derived": {
                "ceiling": self.risk.ceiling,
                "egress": list(self.risk.egress),
                "requires": list(self.risk.needs),
            },
            "scan": self.scan.to_dict(),
            "file_count": len(self.files),
            "file_paths": sorted(self.files),
            "manifest": self.manifest,
        }


@dataclass(frozen=True)
class ExportedPackage:
    """Exported deterministic app_assistant ZIP verified by local self-round-trip."""

    zip_bytes: bytes
    inspected: InspectedPackage
    roundtrip_verified: bool
    canonical_definition_digest: str


@lru_cache(maxsize=2)
def load_manifest_schema_validator() -> Draft202012Validator:
    """Compile and cache the Platform v1.0 manifest JSON Schema validator."""
    schema = load_json_resource(PLATFORM_MANIFEST_SCHEMA_FILE)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def compute_bundle_sha256(data: bytes) -> str:
    """Compute SHA-256 hex digest of raw ZIP bytes."""
    return hashlib.sha256(data).hexdigest()


def compute_content_digest(files: dict[str, bytes]) -> str:
    """Compute compression-independent content digest matching Platform byte-for-byte.

    Format: for each relative path sorted by UTF-8 bytes,
    feed ``path_utf8 + b"\\x00" + sha256_hex_ascii + b"\\n"`` into SHA-256.
    """
    outer = hashlib.sha256()
    for path in sorted(files, key=lambda item: item.encode("utf-8")):
        outer.update(path.encode("utf-8"))
        outer.update(b"\x00")
        outer.update(hashlib.sha256(files[path]).hexdigest().encode("ascii"))
        outer.update(b"\n")
    return outer.hexdigest()


def build_package_zip(root: str, files: dict[str, bytes]) -> bytes:
    """Build deterministic ZIP archive (sorted entries, 1980-01-01 timestamp, 0644 mode)."""
    if not _ROOT_PATTERN.fullmatch(root):
        raise PackageContractError("PACKAGE_INVALID", "根目录名必须符合 package_key 规范")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(f"{root}/{path}", date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, files[path])
    return buffer.getvalue()


def _check_entry_name(name: str, limits: ArchiveLimits) -> PurePosixPath:
    if not name or "\\" in name or name.startswith("/") or any(ord(ch) < 32 for ch in name):
        raise PackageContractError("PACKAGE_INVALID", "压缩包条目路径不合法")
    posix = PurePosixPath(name)
    if ".." in posix.parts or posix.as_posix() != name.rstrip("/"):
        raise PackageContractError("PACKAGE_INVALID", "压缩包条目路径不合法")
    if len(posix.parts) > limits.max_depth:
        raise PackageContractError("PAYLOAD_TOO_LARGE", "压缩包目录层级过深")
    return posix


def _check_file_policy(rel: PurePosixPath, content: bytes) -> None:
    name = rel.name.lower()
    if name in _SENSITIVE_NAMES or rel.suffix.lower() in _SENSITIVE_SUFFIXES or ".git" in rel.parts:
        raise PackageContractError(
            "PACKAGE_SENSITIVE_CONTENT",
            f"包内含不允许的敏感文件：{rel.as_posix()}",
            detail={"path": rel.as_posix()},
        )
    if rel.suffix.lower() in _BLOCKED_SUFFIXES or content.startswith(_BINARY_MAGICS):
        raise PackageContractError(
            "PACKAGE_INVALID",
            f"包内含可执行文件：{rel.as_posix()}",
            detail={"path": rel.as_posix()},
        )


def read_package_zip(data: bytes, limits: ArchiveLimits | None = None) -> PackageFiles:
    """Safely read an app_assistant ZIP archive with bomb, symlink, and traversal defenses."""
    eff_limits = limits or ArchiveLimits()
    if len(data) > eff_limits.zip_bytes:
        raise PackageContractError("PAYLOAD_TOO_LARGE", "助理包超过压缩包体积上限")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise PackageContractError("PACKAGE_INVALID", "不是有效的 ZIP 文件") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > eff_limits.max_files:
            raise PackageContractError("PAYLOAD_TOO_LARGE", "助理包文件数量过多")
        if sum(item.file_size for item in infos) > eff_limits.total_bytes:
            raise PackageContractError("PAYLOAD_TOO_LARGE", "助理包解压后总量过大")
        files: dict[str, bytes] = {}
        roots: set[str] = set()
        total = 0
        for info in infos:
            posix = _check_entry_name(info.filename, eff_limits)
            roots.add(posix.parts[0])
            if info.is_dir():
                continue
            if stat.S_IFMT(info.external_attr >> 16) == stat.S_IFLNK:
                raise PackageContractError("PACKAGE_INVALID", "压缩包含符号链接")
            if len(posix.parts) < 2:
                raise PackageContractError("PACKAGE_INVALID", "压缩包必须使用单层根目录")
            rel = PurePosixPath(*posix.parts[1:])
            rel_str = rel.as_posix()
            if rel_str in files:
                raise PackageContractError("PACKAGE_INVALID", "压缩包含重复条目")
            if info.file_size > eff_limits.file_bytes:
                raise PackageContractError("PAYLOAD_TOO_LARGE", "助理包内单个文件过大")
            try:
                with archive.open(info) as handle:
                    content = handle.read(eff_limits.file_bytes + 1)
            except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError, ValueError) as exc:
                raise PackageContractError(
                    "PACKAGE_INVALID",
                    "压缩包条目损坏、已加密或使用了不支持的压缩方式",
                ) from exc
            if len(content) > eff_limits.file_bytes:
                raise PackageContractError("PAYLOAD_TOO_LARGE", "助理包内单个文件过大")
            total += len(content)
            if total > eff_limits.total_bytes:
                raise PackageContractError("PAYLOAD_TOO_LARGE", "助理包解压后总量过大")
            _check_file_policy(rel, content)
            files[rel_str] = content
    if len(roots) != 1:
        raise PackageContractError("PACKAGE_INVALID", "压缩包必须使用单层根目录")
    root = next(iter(roots))
    if not _ROOT_PATTERN.fullmatch(root):
        raise PackageContractError("PACKAGE_INVALID", "根目录名不合法")
    for rel_path in files:
        top = rel_path.split("/", 1)[0]
        if top not in _ALLOWED_TOP:
            raise PackageContractError("PACKAGE_INVALID", f"包内含未约定的顶层条目：{top}")
    return PackageFiles(root=root, files=files)


def _valid_id_card(value: str) -> bool:
    """Verify GB 11643 check digit to avoid false positives on plain 18-digit numbers."""
    total = sum(int(ch) * weight for ch, weight in zip(value[:17], _ID_WEIGHTS))
    return _ID_CHECK[total % 11] == value[17].upper()


def scan_package_files(files: dict[str, bytes]) -> ScanReport:
    """Scan all UTF-8 text files in package for secrets, local paths, and PII."""
    report = ScanReport()
    for path in sorted(files):
        try:
            text = files[path].decode("utf-8")
        except UnicodeDecodeError:
            continue
        for rule, pattern in (*_SECRET_RULES, *_PATH_RULES):
            if pattern.search(text):
                report.blocking.append(ScanFinding(rule=rule, path=path))
        if _EMAIL_RE.search(text):
            report.pii.append(ScanFinding(rule="email", path=path))
        if _MOBILE_RE.search(text):
            report.pii.append(ScanFinding(rule="mobile", path=path))
        if any(_valid_id_card(match.group()) for match in _ID_CARD_RE.finditer(text)):
            report.pii.append(ScanFinding(rule="id_card", path=path))
    return report


def _parse_frontmatter(raw: bytes) -> dict[str, Any]:
    text = raw.decode("utf-8", errors="replace")
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    try:
        data = yaml.safe_load(parts[1])
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def parse_manifest(files: dict[str, bytes]) -> dict[str, Any]:
    """Read and validate manifest.json (major version check + Draft202012 schema)."""
    raw = files.get("manifest.json")
    if raw is None:
        raise PackageContractError("PACKAGE_INVALID", "缺少 manifest.json")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PackageContractError("PACKAGE_INVALID", "manifest.json 不是有效的 UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise PackageContractError("PACKAGE_INVALID", "manifest.json 必须是对象")
    version = manifest.get("schema_version")
    major = str(version).split(".", 1)[0] if isinstance(version, str) else ""
    if not major.isdigit() or int(major) not in SUPPORTED_MANIFEST_MAJORS:
        raise PackageContractError("PACKAGE_SCHEMA_UNSUPPORTED", "清单主版本不受支持")
    errors = sorted(
        load_manifest_schema_validator().iter_errors(manifest),
        key=lambda item: list(item.absolute_path),
    )
    if errors:
        shown = "；".join(f"/{'/'.join(map(str, e.absolute_path))}：{e.validator}" for e in errors[:5])
        raise PackageContractError("PACKAGE_INVALID", f"清单未通过 Schema 校验：{shown}")
    return manifest


def check_manifest_references(manifest: dict[str, Any], files: dict[str, bytes], root: str) -> None:
    """Validate internal cross-references across root, expert/, skills/, slots, tasks, and tests."""
    if root != manifest["package_key"]:
        raise PackageContractError("PACKAGE_INVALID", "根目录名必须等于 package_key")
    expert_raw = files.get("expert/manifest.json")
    if expert_raw is None:
        raise PackageContractError("PACKAGE_REFERENCE_BROKEN", "缺少 expert/manifest.json")
    try:
        expert = json.loads(expert_raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PackageContractError("PACKAGE_REFERENCE_BROKEN", "expert/manifest.json 不是有效 JSON") from exc
    if not isinstance(expert, dict) or expert.get("package_type") != "agent_template":
        raise PackageContractError("PACKAGE_REFERENCE_BROKEN", "expert 子包必须是 agent_template")

    capabilities = {item["key"]: item for item in manifest["capabilities"]}
    if len(capabilities) != len(manifest["capabilities"]):
        raise PackageContractError("PACKAGE_REFERENCE_BROKEN", "能力 key 重复")
    slots = {item["slot"]: item for item in manifest.get("slots", [])}
    if len(slots) != len(manifest.get("slots", [])):
        raise PackageContractError("PACKAGE_REFERENCE_BROKEN", "插槽 key 重复")

    embedded_dirs: set[str] = set()
    for key, item in capabilities.items():
        kind = item["kind"]
        if kind in ("embedded_skill", "embedded_flow"):
            if item["path"] != f"skills/{key}/":
                raise PackageContractError("PACKAGE_REFERENCE_BROKEN", f"能力 {key} 的目录必须是 skills/{key}/")
            embedded_dirs.add(key)
            skill_raw = files.get(f"skills/{key}/SKILL.md")
            if skill_raw is None:
                raise PackageContractError("PACKAGE_REFERENCE_BROKEN", f"缺少 skills/{key}/SKILL.md")
            meta = _parse_frontmatter(skill_raw)
            description = meta.get("description")
            if meta.get("name") != key or not isinstance(description, str) or not 10 <= len(description) <= 1000:
                raise PackageContractError(
                    "PACKAGE_REFERENCE_BROKEN",
                    f"skills/{key}/SKILL.md 的 name 须等于技能键，description 须为 10–1000 字",
                )
        elif kind == "mcp_tool":
            if slots.get(item["slot"], {}).get("kind") != "mcp":
                raise PackageContractError("PACKAGE_REFERENCE_BROKEN", f"能力 {key} 引用的插槽不存在或不是 mcp 类型")

    for path in files:
        parts = path.split("/")
        if parts[0] == "skills" and (len(parts) < 3 or parts[1] not in embedded_dirs):
            raise PackageContractError("PACKAGE_REFERENCE_BROKEN", "skills/ 下存在未登记的技能目录")

    # Enforce single source of truth when expert/manifest.json lists explicit skills.
    expert_skills = expert.get("skills")
    if isinstance(expert_skills, list):
        manifest_skill_keys = {
            item["key"]
            for item in manifest["capabilities"]
            if item["kind"] in ("embedded_skill", "embedded_flow", "org_skill")
        }
        unknown_expert_skills = [str(s) for s in expert_skills if str(s) not in manifest_skill_keys]
        if unknown_expert_skills:
            raise PackageContractError(
                "PACKAGE_REFERENCE_BROKEN",
                f"expert/manifest.json 声明了未在主清单登记的技能：{', '.join(unknown_expert_skills)}",
            )

    for task in manifest["tasks"]:
        entry = task["entry"]
        if "flow" in entry and capabilities.get(entry["flow"], {}).get("kind") != "embedded_flow":
            raise PackageContractError("PACKAGE_REFERENCE_BROKEN", f"任务 {task['task_key']} 的 flow 必须引用内嵌流程")
        if "skill" in entry and capabilities.get(entry["skill"], {}).get("kind") not in ("embedded_skill", "org_skill"):
            raise PackageContractError("PACKAGE_REFERENCE_BROKEN", f"任务 {task['task_key']} 的 skill 必须引用技能")

    task_keys = [task["task_key"] for task in manifest["tasks"]]
    if len(set(task_keys)) != len(task_keys):
        raise PackageContractError("PACKAGE_REFERENCE_BROKEN", "任务 key 重复")

    tests = manifest.get("tests")
    if tests is not None and "tests/cases.json" not in files:
        raise PackageContractError("PACKAGE_REFERENCE_BROKEN", "清单声明了 tests 但缺少 tests/cases.json")


def _extract_flow_ops(files: dict[str, bytes], key: str) -> tuple[list[str], bool]:
    raw = files.get(f"skills/{key}/workflow/steps.json")
    if raw is None:
        raise PackageContractError("PACKAGE_REFERENCE_BROKEN", f"流程 {key} 缺少 workflow/steps.json")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PackageContractError("PACKAGE_REFERENCE_BROKEN", f"流程 {key} 的 steps.json 不是有效 JSON") from exc
    steps = doc.get("steps") if isinstance(doc, dict) else None
    if not isinstance(steps, list) or not steps or len(steps) > _OPS_LIMIT:
        raise PackageContractError("PACKAGE_REFERENCE_BROKEN", f"流程 {key} 的 steps 必须是 1–{_OPS_LIMIT} 个步骤")
    ops: list[str] = []
    high_risk = False
    for step in steps:
        if not isinstance(step, dict):
            raise PackageContractError("PACKAGE_REFERENCE_BROKEN", f"流程 {key} 含非法步骤")
        ops.append(str(step.get("op") or "").strip().lower())
        high_risk = high_risk or step.get("high_risk") is True
    return ops, high_risk


def derive_package_risk(
    manifest: dict[str, Any],
    files: dict[str, bytes],
    *,
    index: CapabilityIndex | None = None,
) -> PackageDerivedRisk:
    """Recompute ceiling, egress, needs, and per-flow uses independently from capability vocabulary."""
    idx = index if index is not None else get_capability_index()
    used: set[str] = set()
    unknown_caps: set[str] = set()
    uses_by_flow: dict[str, tuple[str, ...]] = {}
    ceiling_by_flow: dict[str, int] = {}

    for item in manifest["capabilities"]:
        kind = item["kind"]
        if kind == "builtin_tool":
            tool_id = str(item["id"])
            mapped = idx.builtin_to_id.get(tool_id)
            if mapped is None:
                unknown_caps.add(f"builtin:{tool_id}")
            else:
                used.add(mapped)
        elif kind == "mcp_tool":
            used.add("connector.call")
        elif kind == "embedded_flow":
            ops, high_risk = _extract_flow_ops(files, item["key"])
            actual: set[str] = set()
            flow_unknown = False
            for op in ops:
                mapped = idx.flow_v2_to_id.get(op) or idx.legacy_flow_to_id.get(op)
                if mapped is None:
                    flow_unknown = True
                    unknown_caps.add(f"flow_op:{op}")
                else:
                    actual.add(mapped)
            if high_risk:
                actual.add("business.write")
            if set(item["uses"]) != actual:
                raise PackageContractError(
                    "PACKAGE_RISK_MISMATCH",
                    f"流程 {item['key']} 声明的 uses 与步骤原语不一致",
                )
            used |= actual
            uses_by_flow[item["key"]] = tuple(sorted(actual))
            ceiling_by_flow[item["key"]] = max(
                [int(idx.by_id[cap]["ceiling"]) for cap in actual] + [idx.unknown_ceiling if flow_unknown else 0],
            )

    ceiling = max(
        [int(idx.by_id[cap]["ceiling"]) for cap in used] + [idx.unknown_ceiling if unknown_caps else 0],
    )
    egress = tuple(sorted(cap for cap in used if idx.by_id[cap].get("egress")))
    needs = tuple(sorted({need for cap in used for need in idx.by_id[cap].get("needs", [])}))
    return PackageDerivedRisk(
        ceiling=ceiling,
        egress=egress,
        needs=needs,
        uses_by_flow=uses_by_flow,
        ceiling_by_flow=ceiling_by_flow,
        unknown_capabilities=tuple(sorted(unknown_caps)),
    )


def check_declared_risk_matches(manifest: dict[str, Any], risk: PackageDerivedRisk) -> None:
    """Reject any package whose declared derived/requires/confirm deviates from recomputed risk."""
    declared = manifest["derived"]
    if declared["ceiling"] != risk.ceiling or set(declared["egress"]) != set(risk.egress):
        raise PackageContractError("PACKAGE_RISK_MISMATCH", "derived 与本地重算的上限或外发项不一致")
    if set(manifest["requires"]["capabilities"]) != set(risk.needs):
        raise PackageContractError("PACKAGE_RISK_MISMATCH", "requires.capabilities 与本地重算的客户端要求不一致")
    for task in manifest["tasks"]:
        entry = task["entry"]
        task_ceiling = risk.ceiling_by_flow[entry["flow"]] if "flow" in entry else risk.ceiling
        if task_ceiling == 2 and task["confirm"] != "required":
            raise PackageContractError(
                "PACKAGE_RISK_MISMATCH",
                f"任务 {task['task_key']} 含写入能力，confirm 必须为 required",
            )


def inspect_package_zip(
    data: bytes,
    *,
    max_bytes: int | None = None,
    declared_bundle_sha256: str | None = None,
    declared_content_digest: str | None = None,
    limits: ArchiveLimits | None = None,
    index: CapabilityIndex | None = None,
) -> InspectedPackage:
    """Run full 7-step inspection pipeline on an app_assistant ZIP archive."""
    eff_limits = limits or ArchiveLimits()
    byte_cap = min(max_bytes, eff_limits.zip_bytes) if max_bytes is not None else eff_limits.zip_bytes
    if len(data) > byte_cap:
        raise PackageContractError("PAYLOAD_TOO_LARGE", "助理包超过体积上限")
    package = read_package_zip(data, eff_limits)
    actual_bundle = compute_bundle_sha256(data)
    actual_content = compute_content_digest(package.files)
    if declared_bundle_sha256 is not None and declared_bundle_sha256.lower() != actual_bundle:
        raise PackageContractError("PACKAGE_DIGEST_MISMATCH", "bundle_sha256 与压缩包字节不一致")
    if declared_content_digest is not None and declared_content_digest.lower() != actual_content:
        raise PackageContractError("PACKAGE_DIGEST_MISMATCH", "content_digest 与包内容不一致")

    try:
        manifest = parse_manifest(package.files)
        check_manifest_references(manifest, package.files, package.root)
        risk = derive_package_risk(manifest, package.files, index=index)
        check_declared_risk_matches(manifest, risk)
    except RecursionError as exc:
        raise PackageContractError("PACKAGE_INVALID", "清单或流程文件的嵌套层级过深") from exc

    scan = scan_package_files(package.files)
    if scan.blocking:
        rules = sorted({item.rule for item in scan.blocking})
        raise PackageContractError(
            "PACKAGE_SENSITIVE_CONTENT",
            f"包内含密钥或本机路径：{'、'.join(rules)}",
            detail={"rules": rules, "findings": [item.to_dict() for item in scan.blocking]},
        )
    return InspectedPackage(
        manifest=manifest,
        root=package.root,
        files=package.files,
        size_bytes=len(data),
        bundle_sha256=actual_bundle,
        content_digest=actual_content,
        risk=risk,
        scan=scan,
    )


def _canonical_definition_projection(manifest: dict[str, Any]) -> dict[str, Any]:
    """Extract canonical semantic projection used for export/re-import equivalence verification."""
    return {
        "package_type": manifest.get("package_type"),
        "schema_version": manifest.get("schema_version"),
        "package_key": manifest.get("package_key"),
        "scope": manifest.get("scope"),
        "targets": manifest.get("targets", []),
        "capabilities": manifest.get("capabilities", []),
        "tasks": manifest.get("tasks", []),
        "slots": manifest.get("slots", []),
        "requires": manifest.get("requires", {}),
        "derived": manifest.get("derived", {}),
    }


def _project_input_schema_for_platform(schema: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(schema, dict):
        return None
    raw_props = schema.get("properties")
    if not isinstance(raw_props, dict):
        return None
    projected_props: dict[str, Any] = {}
    for field_name, spec in raw_props.items():
        if not isinstance(spec, dict):
            continue
        ftype = spec.get("type")
        if ftype not in {"string", "number", "integer", "boolean"}:
            raise PackageContractError(
                "PACKAGE_EXPORT_BLOCKED",
                f"字段 {field_name} 使用了平台 v1.0 暂不支持的类型 {ftype}，禁止静默降级导出",
                detail={"field": field_name, "field_type": ftype},
            )
        clean_spec: dict[str, Any] = {"type": ftype}
        for allowed_key in ("title", "description", "enum", "default", "format", "maxLength"):
            if allowed_key in spec and spec[allowed_key] is not None:
                clean_spec[allowed_key] = spec[allowed_key]
        projected_props[str(field_name)] = clean_spec
    out: dict[str, Any] = {"type": "object", "properties": projected_props}
    required = schema.get("required")
    if isinstance(required, list) and required:
        out["required"] = [str(item) for item in required]
    return out


def _render_skill_markdown(key: str, title: str, description: str, *, trigger_policy: str = "auto") -> bytes:
    desc = description.strip()
    if len(desc) < 10:
        desc = f"{title}：{desc or '用于应用助理任务的受控能力说明与执行指引。'}"
    if len(desc) < 10:
        desc = f"{desc}（应用助理能力说明）"
    desc = desc[:1000]
    front = yaml.safe_dump(
        {
            "name": key,
            "description": desc,
            "trigger_policy": trigger_policy,
        },
        allow_unicode=True,
        sort_keys=False,
    ).strip()
    body = f"---\n{front}\n---\n\n# {title or key}\n\n{desc}\n"
    return body.encode("utf-8")


def export_frozen_revision_to_zip(
    workspace_record: dict[str, Any],
    frozen_revision: dict[str, Any],
    *,
    test_cases: list[dict[str, Any]] | None = None,
    skill_files_by_key: dict[str, dict[str, bytes]] | None = None,
    flow_steps_by_key: dict[str, dict[str, Any]] | None = None,
    expert_manifest: dict[str, Any] | None = None,
    client_min_version: str = "0.9.0",
    max_bytes: int = 20 * 1024 * 1024,
    index: CapabilityIndex | None = None,
) -> ExportedPackage:
    """Export a frozen local WorkPal assistant revision to a verified Platform v1.0 ZIP package.

    Enforces portability preflight (blocking local_own apps, unsupported input types,
    unsynced flow ops, and sensitive content), builds deterministic ZIP entries, and
    executes a full re-import self-check before returning.
    """
    body = frozen_revision.get("body")
    derived_local = frozen_revision.get("derived")
    if not isinstance(body, dict) or not isinstance(derived_local, dict):
        raise PackageContractError("PACKAGE_INVALID", "冻结修订缺少有效 body 或 derived 信息")

    idx = index if index is not None else get_capability_index()
    portability = check_export_portability(
        body,
        derived_local,
        local_target_bindings=workspace_record.get("local_target_bindings"),
        index=idx,
    )
    if not portability["exportable_to_platform"]:
        blocking_codes = [item["code"] for item in portability["issues"] if item.get("severity") == "blocking"]
        raise PackageContractError(
            "PACKAGE_EXPORT_BLOCKED",
            f"当前助理未通过跨机导出预检：{', '.join(blocking_codes)}",
            detail={"issues": portability["issues"]},
        )

    package_key = str(body["package_key"])
    files: dict[str, bytes] = {}
    platform_caps: list[dict[str, Any]] = []
    skill_keys_for_expert: list[str] = []
    tool_allowlist: list[str] = []

    raw_skill_files = skill_files_by_key or {}
    raw_flow_steps = flow_steps_by_key or {}

    for cap in body.get("capabilities", []):
        kind = cap["kind"]
        key = cap["key"]
        if kind == "embedded_skill":
            skill_keys_for_expert.append(key)
            platform_caps.append({
                "key": key,
                "kind": "embedded_skill",
                "path": f"skills/{key}/",
            })
            provided = raw_skill_files.get(key)
            if provided:
                for rel_name, content in provided.items():
                    files[f"skills/{key}/{rel_name.lstrip('/')}"] = content
            if f"skills/{key}/SKILL.md" not in files:
                files[f"skills/{key}/SKILL.md"] = _render_skill_markdown(
                    key,
                    str(cap.get("title") or key),
                    str(cap.get("description") or f"应用助理内嵌技能 {key} 的触发说明与使用指引。"),
                    trigger_policy=str(cap.get("trigger_policy") or "auto"),
                )
        elif kind == "embedded_flow":
            # Block Platform export when flow uses unsynced WorkPal-only vocabulary IDs.
            unsynced = [
                cid for cid in cap.get("uses", [])
                if not (idx.by_id.get(cid) or {}).get("platform_synced", False)
            ]
            if unsynced:
                raise PackageContractError(
                    "PACKAGE_EXPORT_BLOCKED",
                    f"流程 {key} 包含尚未与平台同步的能力词汇：{', '.join(unsynced)}",
                    detail={"unsynced_capabilities": unsynced},
                )
            skill_keys_for_expert.append(key)
            platform_caps.append({
                "key": key,
                "kind": "embedded_flow",
                "path": f"skills/{key}/",
                "uses": sorted(set(str(u) for u in cap.get("uses", []))),
            })
            provided = raw_skill_files.get(key)
            if provided:
                for rel_name, content in provided.items():
                    files[f"skills/{key}/{rel_name.lstrip('/')}"] = content
            if f"skills/{key}/SKILL.md" not in files:
                files[f"skills/{key}/SKILL.md"] = _render_skill_markdown(
                    key,
                    str(cap.get("title") or key),
                    str(cap.get("description") or f"应用助理固定流程技能 {key}，按已核验步骤执行任务。"),
                    trigger_policy=str(cap.get("trigger_policy") or "manual_only"),
                )
            if f"skills/{key}/workflow/steps.json" not in files:
                steps_doc = raw_flow_steps.get(key)
                if steps_doc is None:
                    raise PackageContractError(
                        "PACKAGE_EXPORT_BLOCKED",
                        f"流程 {key} 缺少可导出的步骤定义（workflow/steps.json），无法保证无损往返",
                        detail={"capability_key": key},
                    )
                files[f"skills/{key}/workflow/steps.json"] = (
                    json.dumps(steps_doc, ensure_ascii=False, indent=2) + "\n"
                ).encode("utf-8")
        elif kind == "org_skill":
            skill_keys_for_expert.append(key)
            platform_caps.append({
                "key": key,
                "kind": "org_skill",
                "ref": cap["ref"],
            })
        elif kind == "builtin_tool":
            tool_allowlist.append(str(cap["id"]))
            platform_caps.append({
                "key": key,
                "kind": "builtin_tool",
                "id": cap["id"],
            })
        elif kind == "mcp_tool":
            platform_caps.append({
                "key": key,
                "kind": "mcp_tool",
                "slot": cap["slot"],
                "tool": cap["tool"],
            })

    # Expert sub-package (agent_template), consistent with manifest skill list.
    expert_doc = dict(expert_manifest) if isinstance(expert_manifest, dict) else {}
    expert_doc["package_type"] = "agent_template"
    expert_doc.setdefault("name", str((body.get("name") or {}).get("zh") or package_key))
    expert_doc["skills"] = sorted(set(skill_keys_for_expert))
    expert_doc["tool_allowlist"] = sorted(set(tool_allowlist))
    files["expert/manifest.json"] = (json.dumps(expert_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    # Project tasks with strict scalar input_schema subset.
    platform_tasks: list[dict[str, Any]] = []
    for task in body.get("tasks", []):
        ptask: dict[str, Any] = {
            "task_key": task["task_key"],
            "title": task["title"],
            "entry": task["entry"],
            "confirm": task["confirm"],
        }
        if task.get("description"):
            ptask["description"] = task["description"]
        projected_schema = _project_input_schema_for_platform(task.get("input_schema"))
        if projected_schema is not None:
            ptask["input_schema"] = projected_schema
        if task.get("outputs"):
            ptask["outputs"] = [
                {"kind": out["kind"], "title": out["title"]}
                for out in task["outputs"]
            ]
        platform_tasks.append(ptask)

    # Preliminary manifest to derive exact Platform-side ceiling/egress/needs (without model-local tags).
    preliminary_manifest: dict[str, Any] = {
        "package_type": "app_assistant",
        "schema_version": "1.0",
        "package_key": package_key,
        "name": body["name"],
        "description": body["description"],
        "scope": body["scope"],
        "targets": list(body.get("targets") or []) if body["scope"] == "page_bound" else [],
        "expert": {"path": "expert/"},
        "capabilities": platform_caps,
        "tasks": platform_tasks,
        "requires": {
            "client": {"min_version": client_min_version},
            "capabilities": [],
            "hosts": list(body.get("hosts") or ["workpal_local"]),
        },
        "derived": {"ceiling": 0, "egress": []},
    }
    if body.get("slots"):
        preliminary_manifest["slots"] = list(body["slots"])
    if body.get("os"):
        preliminary_manifest["requires"]["os"] = list(body["os"])
    if body.get("provenance"):
        preliminary_manifest["provenance"] = body["provenance"]

    # Recompute risk strictly via Platform package contract rules.
    pkg_risk = derive_package_risk(preliminary_manifest, files, index=idx)
    preliminary_manifest["derived"] = {
        "ceiling": pkg_risk.ceiling,
        "egress": list(pkg_risk.egress),
    }
    preliminary_manifest["requires"]["capabilities"] = list(pkg_risk.needs)

    # Enforce write-task confirm requirement on export rather than silently shipping invalid confirm.
    for task in preliminary_manifest["tasks"]:
        entry = task["entry"]
        task_ceiling = pkg_risk.ceiling_by_flow[entry["flow"]] if "flow" in entry else pkg_risk.ceiling
        if task_ceiling == 2 and task["confirm"] != "required":
            raise PackageContractError(
                "PACKAGE_RISK_MISMATCH",
                f"任务 {task['task_key']} 含写入能力，confirm 必须为 required 后才可导出",
            )

    if test_cases is not None:
        sanitized_cases = {
            "schema_version": "1.0",
            "cases": test_cases,
        }
        files["tests/cases.json"] = (
            json.dumps(sanitized_cases, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        preliminary_manifest["tests"] = {
            "path": "tests/cases.json",
            "count": len(test_cases),
        }

    files["manifest.json"] = (
        json.dumps(preliminary_manifest, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")

    expected_canonical = sha256_canonical(_canonical_definition_projection(preliminary_manifest))
    zip_bytes = build_package_zip(package_key, files)

    # Mandatory re-import self-check before leaving the machine.
    inspected = inspect_package_zip(
        zip_bytes,
        max_bytes=max_bytes,
        declared_bundle_sha256=compute_bundle_sha256(zip_bytes),
        declared_content_digest=compute_content_digest(files),
        index=idx,
    )
    reimported_canonical = sha256_canonical(_canonical_definition_projection(inspected.manifest))
    if reimported_canonical != expected_canonical:
        raise PackageContractError("PACKAGE_DIGEST_MISMATCH", "导出包自检往返规范化定义不一致")

    return ExportedPackage(
        zip_bytes=zip_bytes,
        inspected=inspected,
        roundtrip_verified=True,
        canonical_definition_digest=reimported_canonical,
    )
