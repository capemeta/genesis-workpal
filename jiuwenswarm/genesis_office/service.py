"""Framework-agnostic Office document, proposal, authorization, and persistence service.

Decouples business rules (identity, strong ETag/If-Match, idempotency, scoped read/write
authorization, proposal lifecycle, one-time execution tickets, atomic save, copy reservation,
and draft recovery) from HTTP transport and storage backend implementations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
from typing import Any, Callable, Protocol

from jiuwenswarm.genesis_office.contract import (
    OfficeContractError,
    OfficeProblem,
    canonical_json_bytes,
    compute_content_digest,
    compute_proposal_digest,
    validate_office_message,
)
from jiuwenswarm.genesis_office.formula_guard import (
    CellRect,
    analyze_restricted_formula,
    check_formula_read_authorization,
    is_rect_within_authorized,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _problem_error(
    message: str,
    code: str,
    detail_key: str,
    retryable: bool = False,
) -> OfficeContractError:
    return OfficeContractError(
        message,
        OfficeProblem(code=code, detail_key=detail_key, retryable=retryable),
    )


class OfficeStorageAdapter(Protocol):
    """Storage abstraction enabling local filesystem, PVC/NFS, or object storage."""

    def exists(self, storage_domain: str, locator: str) -> bool:
        """Return True if the file exists in the given storage domain."""

    def read_bytes(self, storage_domain: str, locator: str) -> bytes:
        """Read full bytes of a document."""

    def write_atomic(self, storage_domain: str, locator: str, data: bytes) -> None:
        """Persist bytes atomically (temp + fsync + replace)."""

    def save_snapshot(
        self,
        storage_domain: str,
        document_id: str,
        snapshot_id: str,
        data: bytes,
    ) -> str:
        """Store an immutable version or recovery snapshot and return its locator."""

    def read_snapshot(self, storage_domain: str, snapshot_locator: str) -> bytes:
        """Read a previously stored snapshot."""

    def save_manifest(self, storage_domain: str, document_id: str, manifest: dict[str, Any]) -> None:
        """Persist document version manifest metadata atomically."""

    def load_manifest(self, storage_domain: str, document_id: str) -> dict[str, Any] | None:
        """Load persisted document version manifest metadata if present."""

    def delete_snapshot(self, storage_domain: str, snapshot_locator: str) -> None:
        """Remove an expired snapshot when enforcing version retention cap."""


class LocalFilesystemStorageAdapter:
    """Atomic local-disk storage adapter with strict root path containment."""

    def __init__(self, root_dir: Path, snapshot_dir: Path | None = None) -> None:
        self._root_dir = root_dir.resolve()
        self._snapshot_dir = (snapshot_dir or (self._root_dir / ".office_snapshots")).resolve()
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._snapshot_dir.mkdir(parents=True, exist_ok=True)

    def _resolve_doc_path(self, storage_domain: str, locator: str) -> Path:
        if not storage_domain or "/" in storage_domain or "\\" in storage_domain or ".." in storage_domain:
            raise _problem_error(
                "Invalid storage domain",
                "INVALID_REQUEST",
                "office.error.invalidStorageDomain",
            )
        candidate = (self._root_dir / storage_domain / locator).resolve()
        domain_root = (self._root_dir / storage_domain).resolve()
        try:
            candidate.relative_to(domain_root)
        except ValueError as exc:
            raise _problem_error(
                "Document locator escapes storage domain root",
                "NOT_ALLOWED",
                "office.error.pathOutOfBounds",
            ) from exc
        return candidate

    def exists(self, storage_domain: str, locator: str) -> bool:
        return self._resolve_doc_path(storage_domain, locator).is_file()

    def read_bytes(self, storage_domain: str, locator: str) -> bytes:
        path = self._resolve_doc_path(storage_domain, locator)
        if not path.is_file():
            raise _problem_error(
                "Target document not found",
                "INVALID_REQUEST",
                "office.error.documentNotFound",
            )
        return path.read_bytes()

    def write_atomic(self, storage_domain: str, locator: str, data: bytes) -> None:
        path = self._resolve_doc_path(storage_domain, locator)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_name = f".{path.name}.{secrets.token_hex(8)}.tmp"
        tmp_path = path.parent / tmp_name
        try:
            with tmp_path.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        except BaseException:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def save_snapshot(
        self,
        storage_domain: str,
        document_id: str,
        snapshot_id: str,
        data: bytes,
    ) -> str:
        rel = f"{storage_domain}/{document_id}/{snapshot_id}.bin"
        path = (self._snapshot_dir / rel).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.parent / f".{snapshot_id}.{secrets.token_hex(6)}.tmp"
        try:
            with tmp_path.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        except BaseException:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        return rel

    def read_snapshot(self, storage_domain: str, snapshot_locator: str) -> bytes:
        path = (self._snapshot_dir / snapshot_locator).resolve()
        try:
            path.relative_to(self._snapshot_dir)
        except ValueError as exc:
            raise _problem_error(
                "Snapshot locator out of bounds",
                "NOT_ALLOWED",
                "office.error.pathOutOfBounds",
            ) from exc
        if not path.is_file():
            raise _problem_error(
                "Snapshot not found",
                "INVALID_REQUEST",
                "office.error.snapshotNotFound",
            )
        return path.read_bytes()

    def save_manifest(self, storage_domain: str, document_id: str, manifest: dict[str, Any]) -> None:
        rel = f"{storage_domain}/{document_id}/manifest.json"
        path = (self._snapshot_dir / rel).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.parent / f".manifest.{secrets.token_hex(6)}.tmp"
        raw = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        try:
            with tmp_path.open("wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        except BaseException:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def load_manifest(self, storage_domain: str, document_id: str) -> dict[str, Any] | None:
        rel = f"{storage_domain}/{document_id}/manifest.json"
        path = (self._snapshot_dir / rel).resolve()
        try:
            path.relative_to(self._snapshot_dir)
        except ValueError:
            return None
        if not path.is_file():
            return None
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None

    def delete_snapshot(self, storage_domain: str, snapshot_locator: str) -> None:
        path = (self._snapshot_dir / snapshot_locator).resolve()
        try:
            path.relative_to(self._snapshot_dir)
        except ValueError:
            return
        path.unlink(missing_ok=True)


@dataclass
class VersionRecord:
    """Metadata for a persisted historical version snapshot."""

    file_version: str
    content_digest: str
    snapshot_locator: str
    saved_revision: int
    saved_at: str
    principal_id: str
    restored_from: str | None = None


@dataclass
class DraftSnapshot:
    """Isolated recovery draft stored per (documentId, editSessionId)."""

    document_id: str
    edit_session_id: str
    binding_epoch: int
    revision: int
    base_file_version: str
    content_digest: str
    snapshot_locator: str
    saved_at: str


@dataclass
class DocumentRecord:
    """Canonical server-side document identity and version metadata."""

    storage_domain: str
    canonical_locator: str
    document_id: str
    format: str
    version_counter: int
    file_version: str
    content_digest: str
    active_epoch: int = 0
    active_edit_session_id: str | None = None
    active_principal_id: str | None = None
    versions: list[VersionRecord] = field(default_factory=list)

    @property
    def etag(self) -> str:
        return f'"{self.file_version}"'


@dataclass
class SessionRecord:
    """Active editing session lease and scoped read/write authorizations."""

    storage_domain: str
    document_id: str
    edit_session_id: str
    binding_epoch: int
    principal_id: str
    association_id: str
    format: str
    revision: int
    saved_revision: int
    file_version: str
    scopes: list[str]
    actions: list[str]
    authorized_read_ranges: list[dict[str, int | str]]
    authorized_write_ranges: list[dict[str, int | str]]
    lease_expires_at: datetime | None = None

    def binding_dict(self) -> dict[str, Any]:
        return {
            "documentId": self.document_id,
            "editSessionId": self.edit_session_id,
            "bindingEpoch": self.binding_epoch,
        }


@dataclass
class ProposalRecord:
    """Registered AI change proposal and its one-time execution grant state."""

    proposal_id: str
    proposal_digest: str
    storage_domain: str
    document_id: str
    edit_session_id: str
    binding_epoch: int
    principal_id: str
    association_id: str
    operation_id: str
    expected_revision: int
    changes: list[dict[str, Any]]
    expires_at: datetime
    status: str = "pending"  # pending | granted | applied | rejected | failed | unknown_outcome | expired
    summary: str = ""
    created_at: str = ""
    grant_operation_id: str | None = None
    ticket: str | None = None
    execute_before: datetime | None = None
    ticket_consumed: bool = False


@dataclass
class IdempotencyEntry:
    """Cached idempotent operation result keyed by (storage_domain, document_id, operation_id)."""

    operation_kind: str
    payload_digest: str
    response: dict[str, Any]
    extra: dict[str, Any] = field(default_factory=dict)


MAX_RETAINED_VERSIONS = 20


class OfficeCollaborationService:
    """Core domain service coordinating Office sessions, proposals, grants, and saves."""

    def __init__(
        self,
        storage: OfficeStorageAdapter,
        clock: Callable[[], datetime] = _utc_now,
        proposal_ttl_seconds: int = 600,
        ticket_ttl_seconds: int = 75,
        lease_ttl_seconds: int = 1800,
    ) -> None:
        self._storage = storage
        self._clock = clock
        self._proposal_ttl = timedelta(seconds=proposal_ttl_seconds)
        self._ticket_ttl = timedelta(seconds=ticket_ttl_seconds)
        self._lease_ttl = timedelta(seconds=lease_ttl_seconds)

        self._locator_to_doc_id: dict[tuple[str, str], str] = {}
        self._documents: dict[str, DocumentRecord] = {}
        self._sessions: dict[tuple[str, str, int], SessionRecord] = {}
        self._sessions_by_id: dict[str, SessionRecord] = {}
        self._association_to_session_id: dict[str, str] = {}
        self._proposals: dict[str, ProposalRecord] = {}
        self._idempotency: dict[tuple[str, str, str], IdempotencyEntry] = {}
        self._drafts: dict[tuple[str, str], DraftSnapshot] = {}

    def _stable_document_id(self, storage_domain: str, canonical_locator: str) -> str:
        digest = hashlib.sha256(f"{storage_domain}\0{canonical_locator}".encode("utf-8")).hexdigest()[:16]
        return f"doc_{digest}"

    def _persist_document_manifest(self, doc: DocumentRecord) -> None:
        """Persist document version manifest and enforce per-document retention cap."""
        while len(doc.versions) > MAX_RETAINED_VERSIONS:
            evicted = doc.versions.pop(0)
            self._storage.delete_snapshot(doc.storage_domain, evicted.snapshot_locator)
        self._storage.save_manifest(
            doc.storage_domain,
            doc.document_id,
            {
                "documentId": doc.document_id,
                "storageDomain": doc.storage_domain,
                "canonicalLocator": doc.canonical_locator,
                "format": doc.format,
                "versionCounter": doc.version_counter,
                "fileVersion": doc.file_version,
                "contentDigest": doc.content_digest,
                "versions": [
                    {
                        "fileVersion": ver.file_version,
                        "contentDigest": ver.content_digest,
                        "snapshotLocator": ver.snapshot_locator,
                        "savedRevision": ver.saved_revision,
                        "savedAt": ver.saved_at,
                        "principalId": ver.principal_id,
                        "restoredFrom": ver.restored_from,
                    }
                    for ver in doc.versions
                ],
            },
        )

    def _get_or_register_document(
        self,
        storage_domain: str,
        canonical_locator: str,
        doc_format: str,
        principal_id: str,
    ) -> DocumentRecord:
        key = (storage_domain, canonical_locator)
        if key in self._locator_to_doc_id:
            doc = self._documents[self._locator_to_doc_id[key]]
            # Refresh tracked version when reloading after an external/AI on-disk modification.
            disk_bytes = self._storage.read_bytes(storage_domain, canonical_locator)
            disk_digest = compute_content_digest(disk_bytes)
            if disk_digest != doc.content_digest:
                doc.version_counter += 1
                next_ver = f"v{doc.version_counter}"
                snap_locator = self._storage.save_snapshot(storage_domain, doc.document_id, next_ver, disk_bytes)
                doc.file_version = next_ver
                doc.content_digest = disk_digest
                doc.versions.append(
                    VersionRecord(
                        file_version=next_ver,
                        content_digest=disk_digest,
                        snapshot_locator=snap_locator,
                        saved_revision=0,
                        saved_at=_format_utc(self._clock()),
                        principal_id=principal_id,
                    )
                )
                self._persist_document_manifest(doc)
            return doc

        raw = self._storage.read_bytes(storage_domain, canonical_locator)
        content_digest = compute_content_digest(raw)
        doc_id = self._stable_document_id(storage_domain, canonical_locator)
        now_str = _format_utc(self._clock())

        # Rehydrate persisted version history across process restarts if manifest exists.
        manifest = self._storage.load_manifest(storage_domain, doc_id)
        if manifest is not None and isinstance(manifest.get("versions"), list) and manifest["versions"]:
            restored_versions: list[VersionRecord] = []
            for item in manifest["versions"]:
                if not isinstance(item, dict):
                    continue
                loc = str(item.get("snapshotLocator") or "")
                if not loc:
                    continue
                try:
                    self._storage.read_snapshot(storage_domain, loc)
                except OfficeContractError:
                    continue
                restored_versions.append(
                    VersionRecord(
                        file_version=str(item.get("fileVersion") or "v1"),
                        content_digest=str(item.get("contentDigest") or ""),
                        snapshot_locator=loc,
                        saved_revision=int(item.get("savedRevision") or 0),
                        saved_at=str(item.get("savedAt") or now_str),
                        principal_id=str(item.get("principalId") or principal_id),
                        restored_from=str(item["restoredFrom"]) if item.get("restoredFrom") else None,
                    )
                )
            if restored_versions:
                counter = max(int(manifest.get("versionCounter") or len(restored_versions)), len(restored_versions))
                latest = restored_versions[-1]
                # If file changed externally while server was offline, record it as a new snapshot version.
                if latest.content_digest != content_digest:
                    counter += 1
                    next_ver = f"v{counter}"
                    snap_locator = self._storage.save_snapshot(storage_domain, doc_id, next_ver, raw)
                    restored_versions.append(
                        VersionRecord(
                            file_version=next_ver,
                            content_digest=content_digest,
                            snapshot_locator=snap_locator,
                            saved_revision=0,
                            saved_at=now_str,
                            principal_id=principal_id,
                        )
                    )
                doc = DocumentRecord(
                    storage_domain=storage_domain,
                    canonical_locator=canonical_locator,
                    document_id=doc_id,
                    format=doc_format,
                    version_counter=counter,
                    file_version=restored_versions[-1].file_version,
                    content_digest=content_digest,
                    versions=restored_versions,
                )
                self._persist_document_manifest(doc)
                self._locator_to_doc_id[key] = doc_id
                self._documents[doc_id] = doc
                return doc

        snap_locator = self._storage.save_snapshot(storage_domain, doc_id, "v1", raw)
        doc = DocumentRecord(
            storage_domain=storage_domain,
            canonical_locator=canonical_locator,
            document_id=doc_id,
            format=doc_format,
            version_counter=1,
            file_version="v1",
            content_digest=content_digest,
            versions=[
                VersionRecord(
                    file_version="v1",
                    content_digest=content_digest,
                    snapshot_locator=snap_locator,
                    saved_revision=0,
                    saved_at=now_str,
                    principal_id=principal_id,
                )
            ],
        )
        self._persist_document_manifest(doc)
        self._locator_to_doc_id[key] = doc_id
        self._documents[doc_id] = doc
        return doc

    def open_session(
        self,
        *,
        storage_domain: str,
        canonical_locator: str,
        principal_id: str,
        association_id: str,
        doc_format: str,
        scopes: list[str],
        actions: list[str],
        authorized_read_ranges: list[dict[str, int | str]] | None = None,
        authorized_write_ranges: list[dict[str, int | str]] | None = None,
        edit_session_id: str | None = None,
    ) -> dict[str, Any]:
        """Bind a document to an editing session and acquire the active writer epoch."""
        doc = self._get_or_register_document(storage_domain, canonical_locator, doc_format, principal_id)
        doc.active_epoch += 1
        session_id = edit_session_id or f"ed_{secrets.token_hex(8)}"
        doc.active_edit_session_id = session_id
        doc.active_principal_id = principal_id

        session = SessionRecord(
            storage_domain=storage_domain,
            document_id=doc.document_id,
            edit_session_id=session_id,
            binding_epoch=doc.active_epoch,
            principal_id=principal_id,
            association_id=association_id,
            format=doc_format,
            revision=0,
            saved_revision=0,
            file_version=doc.file_version,
            scopes=list(scopes),
            actions=list(actions),
            authorized_read_ranges=list(authorized_read_ranges or []),
            authorized_write_ranges=list(authorized_write_ranges or []),
            lease_expires_at=self._clock() + self._lease_ttl,
        )
        self._sessions[(doc.document_id, session_id, doc.active_epoch)] = session
        self._sessions_by_id[session_id] = session
        if association_id and doc_format != "pdf":
            self._association_to_session_id[association_id] = session_id

        msg = {
            "schemaVersion": 1,
            "type": "office.session",
            "binding": session.binding_dict(),
            "format": session.format,
            "revision": session.revision,
            "fileVersion": session.file_version,
            "scopes": session.scopes,
            "actions": session.actions,
            "savedRevision": session.saved_revision,
        }
        return validate_office_message(msg)

    def _require_document_owner(self, document_id: str, principal_id: str) -> DocumentRecord:
        """Verify document exists and belongs to the requesting principal."""
        doc = self._documents.get(document_id)
        if doc is None:
            raise _problem_error(
                "Unknown documentId",
                "INVALID_REQUEST",
                "office.error.documentNotFound",
            )
        if doc.active_principal_id is not None and doc.active_principal_id != principal_id:
            raise _problem_error(
                "Principal is not authorized to access this document",
                "NOT_ALLOWED",
                "office.error.notAllowed",
            )
        return doc

    def get_document_record(self, document_id: str, principal_id: str) -> DocumentRecord:
        """Return document metadata after enforcing principal ownership."""
        return self._require_document_owner(document_id, principal_id)

    def read_document_bytes(self, document_id: str, principal_id: str) -> tuple[bytes, str]:
        """Read current document bytes and strong ETag after enforcing ownership."""
        doc = self._require_document_owner(document_id, principal_id)
        data = self._storage.read_bytes(doc.storage_domain, doc.canonical_locator)
        return data, doc.etag

    def lookup_idempotent_operation(
        self,
        *,
        document_id: str,
        operation_id: str,
        operation_kind: str,
        payload_digest: str,
        principal_id: str,
    ) -> IdempotencyEntry | None:
        """Check idempotency cache for a caller-scoped operation before heavy work."""
        doc = self._require_document_owner(document_id, principal_id)
        return self._check_idempotency(
            doc.storage_domain,
            doc.document_id,
            operation_id,
            operation_kind,
            payload_digest,
        )

    def record_idempotent_operation(
        self,
        *,
        document_id: str,
        operation_id: str,
        operation_kind: str,
        payload_digest: str,
        response: dict[str, Any],
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Store an idempotent response entry for a document-scoped operation."""
        doc = self._documents[document_id]
        self._store_idempotency(
            doc.storage_domain,
            doc.document_id,
            operation_id,
            operation_kind,
            payload_digest,
            response,
            extra=extra,
        )

    def _require_active_session(
        self,
        binding: dict[str, Any],
        principal_id: str,
        required_scope: str | None = None,
    ) -> tuple[DocumentRecord, SessionRecord]:
        doc_id = binding["documentId"]
        session_id = binding["editSessionId"]
        epoch = binding["bindingEpoch"]

        doc = self._documents.get(doc_id)
        if doc is None:
            raise _problem_error(
                "Unknown documentId",
                "STALE_BINDING",
                "office.error.staleBinding",
            )

        session = self._sessions.get((doc_id, session_id, epoch))
        if (
            session is None
            or doc.active_epoch != epoch
            or doc.active_edit_session_id != session_id
        ):
            raise _problem_error(
                "Binding epoch or editSessionId is no longer the active writer",
                "STALE_BINDING",
                "office.error.staleBinding",
            )

        if session.lease_expires_at is not None and self._clock() >= session.lease_expires_at:
            raise _problem_error(
                "Editing session lease has expired",
                "STALE_BINDING",
                "office.error.staleBinding",
            )

        if session.principal_id != principal_id:
            raise _problem_error(
                "Principal mismatch for editing session",
                "NOT_ALLOWED",
                "office.error.notAllowed",
            )

        if required_scope is not None and required_scope not in session.scopes:
            raise _problem_error(
                f"Session lacks required scope: {required_scope}",
                "NOT_ALLOWED",
                "office.error.scopeNotAllowed",
            )

        return doc, session

    def _check_idempotency(
        self,
        storage_domain: str,
        document_id: str,
        operation_id: str,
        operation_kind: str,
        payload_digest: str,
    ) -> IdempotencyEntry | None:
        key = (storage_domain, document_id, operation_id)
        existing = self._idempotency.get(key)
        if existing is None:
            return None
        if existing.operation_kind != operation_kind or existing.payload_digest != payload_digest:
            raise _problem_error(
                "operationId was previously used with a different request payload",
                "OPERATION_MISMATCH",
                "office.error.operationMismatch",
            )
        return existing

    def _store_idempotency(
        self,
        storage_domain: str,
        document_id: str,
        operation_id: str,
        operation_kind: str,
        payload_digest: str,
        response: dict[str, Any],
        extra: dict[str, Any] | None = None,
    ) -> None:
        key = (storage_domain, document_id, operation_id)
        self._idempotency[key] = IdempotencyEntry(
            operation_kind=operation_kind,
            payload_digest=payload_digest,
            response=response,
            extra=dict(extra or {}),
        )

    def renew_lease(
        self,
        *,
        edit_session_id: str,
        binding: dict[str, Any],
        principal_id: str,
    ) -> dict[str, Any]:
        """Renew write lease for the current active session holder without implicit preemption."""
        if binding.get("editSessionId") != edit_session_id:
            raise _problem_error(
                "editSessionId mismatch on lease renewal",
                "STALE_BINDING",
                "office.error.staleBinding",
            )
        _, session = self._require_active_session(binding, principal_id)
        session.lease_expires_at = self._clock() + self._lease_ttl
        renew_interval = max(15, int(self._lease_ttl.total_seconds() // 4))
        return {
            "editSessionId": session.edit_session_id,
            "bindingEpoch": session.binding_epoch,
            "leaseExpiresAt": _format_utc(session.lease_expires_at),
            "renewIntervalSeconds": renew_interval,
        }

    def close_session(
        self,
        *,
        edit_session_id: str,
        binding: dict[str, Any],
        principal_id: str,
    ) -> dict[str, Any]:
        """Release active session binding and expire any unapplied pending proposals."""
        if binding.get("editSessionId") != edit_session_id:
            raise _problem_error(
                "editSessionId mismatch on session close",
                "STALE_BINDING",
                "office.error.staleBinding",
            )
        doc, session = self._require_active_session(binding, principal_id)
        doc.active_edit_session_id = None
        if self._association_to_session_id.get(session.association_id) == edit_session_id:
            del self._association_to_session_id[session.association_id]
        for prop in self._proposals.values():
            if prop.edit_session_id == edit_session_id and prop.status == "pending":
                prop.status = "expired"
        return {"closed": True, "editSessionId": edit_session_id}

    def get_active_binding(
        self,
        *,
        association_id: str,
        principal_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Return currently bound active document metadata for a chat association (no guessing)."""
        session_id = self._association_to_session_id.get(association_id)
        if not session_id:
            return None
        session = self._sessions_by_id.get(session_id)
        if session is None:
            return None
        doc = self._documents.get(session.document_id)
        if (
            doc is None
            or doc.active_edit_session_id != session.edit_session_id
            or doc.active_epoch != session.binding_epoch
        ):
            return None
        if session.lease_expires_at is not None and self._clock() >= session.lease_expires_at:
            return None
        if principal_id is not None and session.principal_id != principal_id:
            return None

        now = self._clock()
        pending_count = 0
        recent_decisions: list[dict[str, Any]] = []
        for prop in self._proposals.values():
            if prop.edit_session_id != session.edit_session_id:
                continue
            if prop.status == "pending" and now >= prop.expires_at:
                prop.status = "expired"
            if prop.status == "pending":
                pending_count += 1
            elif prop.status in {"applied", "rejected", "failed"}:
                recent_decisions.append(
                    {
                        "proposalId": prop.proposal_id,
                        "status": prop.status,
                        "expectedRevision": prop.expected_revision,
                        "changeCount": len(prop.changes),
                    }
                )

        return {
            "binding": session.binding_dict(),
            "principalId": session.principal_id,
            "associationId": session.association_id,
            "storageDomain": doc.storage_domain,
            "locator": doc.canonical_locator,
            "fileName": Path(doc.canonical_locator).name,
            "format": session.format,
            "fileVersion": doc.file_version,
            "etag": doc.etag,
            "revision": session.revision,
            "savedRevision": session.saved_revision,
            "scopes": list(session.scopes),
            "actions": list(session.actions),
            "authorizedReadRanges": list(session.authorized_read_ranges),
            "authorizedWriteRanges": list(session.authorized_write_ranges),
            "leaseExpiresAt": _format_utc(session.lease_expires_at) if session.lease_expires_at else None,
            "pendingProposalCount": pending_count,
            "recentDecisions": recent_decisions[-5:],
        }

    def list_proposals(
        self,
        *,
        edit_session_id: str,
        principal_id: str,
        status: str | None = None,
        cursor: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Paginated proposal summaries visible to principal for an edit session (no cell bodies or tickets)."""
        session = self._sessions_by_id.get(edit_session_id)
        if session is None:
            raise _problem_error(
                "Unknown editSessionId",
                "STALE_BINDING",
                "office.error.staleBinding",
            )
        if session.principal_id != principal_id:
            raise _problem_error(
                "Principal mismatch for editing session",
                "NOT_ALLOWED",
                "office.error.notAllowed",
            )

        now = self._clock()
        matched: list[ProposalRecord] = []
        for prop in self._proposals.values():
            if prop.edit_session_id != edit_session_id or prop.principal_id != principal_id:
                continue
            if prop.status == "pending" and now >= prop.expires_at:
                prop.status = "expired"
            if status and prop.status != status:
                continue
            matched.append(prop)

        # Newest first so active pending proposal appears at index 0.
        matched.reverse()

        safe_limit = max(1, min(int(limit), 50))
        start_idx = 0
        if cursor:
            try:
                start_idx = max(0, int(cursor))
            except ValueError as exc:
                raise _problem_error(
                    "Invalid pagination cursor",
                    "INVALID_REQUEST",
                    "office.error.invalidRequest",
                ) from exc

        page = matched[start_idx : start_idx + safe_limit]
        next_cursor = str(start_idx + safe_limit) if (start_idx + safe_limit) < len(matched) else None
        items = [
            {
                "proposalId": prop.proposal_id,
                "proposalDigest": prop.proposal_digest,
                "expectedRevision": prop.expected_revision,
                "status": prop.status,
                "changeCount": len(prop.changes),
                "summary": prop.summary,
                "createdAt": prop.created_at,
                "expiresAt": _format_utc(prop.expires_at),
            }
            for prop in page
        ]
        return {"items": items, "nextCursor": next_cursor}

    def reject_proposal(self, proposal_id: str, principal_id: str) -> dict[str, Any]:
        """Explicitly reject a pending proposal so AI can read the user's decision on next turn."""
        record = self._proposals.get(proposal_id)
        if record is None or record.principal_id != principal_id:
            raise _problem_error(
                "Proposal not found",
                "INVALID_REQUEST",
                "office.error.proposalNotFound",
            )
        if record.status == "pending" and self._clock() >= record.expires_at:
            record.status = "expired"
            raise _problem_error(
                "Proposal has expired",
                "APPROVAL_EXPIRED",
                "office.error.approvalExpired",
            )
        if record.status != "pending":
            raise _problem_error(
                f"Proposal cannot be rejected in state '{record.status}'",
                "INVALID_REQUEST",
                "office.error.proposalNotPending",
            )
        record.status = "rejected"
        return {
            "proposalId": record.proposal_id,
            "status": record.status,
            "proposalDigest": record.proposal_digest,
        }

    def advance_manual_revision(
        self,
        binding: dict[str, Any],
        principal_id: str,
        new_revision: int,
    ) -> int:
        """Advance session revision when user performs manual edits in the editor."""
        _, session = self._require_active_session(binding, principal_id)
        if new_revision <= session.revision:
            raise _problem_error(
                "Revision must advance monotonically",
                "STALE_REVISION",
                "office.error.staleRevision",
            )
        session.revision = new_revision
        return session.revision

    def update_authorized_ranges(
        self,
        binding: dict[str, Any],
        principal_id: str,
        read_ranges: list[dict[str, int | str]] | None = None,
        write_ranges: list[dict[str, int | str]] | None = None,
    ) -> None:
        """Update explicit scoped read/write authorizations for an active session."""
        _, session = self._require_active_session(binding, principal_id)
        if read_ranges is not None:
            session.authorized_read_ranges = list(read_ranges)
        if write_ranges is not None:
            session.authorized_write_ranges = list(write_ranges)

    def register_proposal(
        self,
        message: dict[str, Any],
        principal_id: str,
        *,
        summary: str = "",
    ) -> dict[str, Any]:
        """Validate and register an office.propose request, returning office.proposed."""
        validated = validate_office_message(message)
        if validated["type"] != "office.propose":
            raise _problem_error(
                "Expected office.propose message",
                "INVALID_REQUEST",
                "office.error.invalidMessage",
            )

        binding = validated["binding"]
        doc, session = self._require_active_session(binding, principal_id, required_scope="propose")

        payload_digest = compute_content_digest(canonical_json_bytes(validated))
        cached = self._check_idempotency(
            doc.storage_domain,
            doc.document_id,
            validated["operationId"],
            "office.propose",
            payload_digest,
        )
        if cached is not None:
            return cached.response

        if validated["expectedRevision"] != session.revision:
            raise _problem_error(
                "Document revision changed since proposal was prepared",
                "STALE_REVISION",
                "office.error.staleRevision",
            )

        changes = validated["changes"]
        for change in changes:
            action = change["action"]
            if action not in session.actions:
                raise _problem_error(
                    f"Action {action!r} is not enabled for this session",
                    "NOT_ALLOWED",
                    "office.error.actionNotAllowed",
                )
            if action in ("xlsx.set_values", "xlsx.set_formula"):
                rect_dict = change["range"]
                target_rect = CellRect(
                    row_start=int(rect_dict["rowStart"]),
                    row_end=int(rect_dict["rowEnd"]),
                    col_start=int(rect_dict["colStart"]),
                    col_end=int(rect_dict["colEnd"]),
                )
                if not is_rect_within_authorized(
                    str(rect_dict["sheetId"]),
                    target_rect,
                    session.authorized_write_ranges,
                ):
                    raise _problem_error(
                        "Target write range falls outside authorized write scope",
                        "NOT_ALLOWED",
                        "office.error.writeRangeNotAuthorized",
                    )
                if action == "xlsx.set_formula":
                    analysis = analyze_restricted_formula(change["formula"])
                    check_formula_read_authorization(
                        analysis,
                        str(rect_dict["sheetId"]),
                        session.authorized_read_ranges,
                    )

        proposal_id = f"pr_{secrets.token_hex(8)}"
        proposal_digest = compute_proposal_digest(
            binding,
            validated["expectedRevision"],
            changes,
        )
        now = self._clock()
        expires_at = now + self._proposal_ttl
        if session.lease_expires_at is not None and session.lease_expires_at < expires_at:
            expires_at = session.lease_expires_at

        record = ProposalRecord(
            proposal_id=proposal_id,
            proposal_digest=proposal_digest,
            storage_domain=doc.storage_domain,
            document_id=doc.document_id,
            edit_session_id=session.edit_session_id,
            binding_epoch=session.binding_epoch,
            principal_id=principal_id,
            association_id=session.association_id,
            operation_id=validated["operationId"],
            expected_revision=validated["expectedRevision"],
            changes=changes,
            expires_at=expires_at,
            summary=str(summary or "").strip()[:300],
            created_at=_format_utc(now),
        )
        self._proposals[proposal_id] = record

        response = validate_office_message(
            {
                "schemaVersion": 1,
                "type": "office.proposed",
                "binding": binding,
                "operationId": validated["operationId"],
                "expectedRevision": validated["expectedRevision"],
                "proposalId": proposal_id,
                "proposalDigest": proposal_digest,
                "expiresAt": _format_utc(expires_at),
            }
        )
        self._store_idempotency(
            doc.storage_domain,
            doc.document_id,
            validated["operationId"],
            "office.propose",
            payload_digest,
            response,
        )
        return response

    def get_proposal(self, proposal_id: str, principal_id: str) -> dict[str, Any]:
        """Query registered proposal details for user inspection before confirmation."""
        record = self._proposals.get(proposal_id)
        if record is None or record.principal_id != principal_id:
            raise _problem_error(
                "Proposal not found",
                "INVALID_REQUEST",
                "office.error.proposalNotFound",
            )
        status = record.status
        if status == "pending" and self._clock() >= record.expires_at:
            status = "expired"
            record.status = "expired"
        return {
            "proposalId": record.proposal_id,
            "proposalDigest": record.proposal_digest,
            "binding": {
                "documentId": record.document_id,
                "editSessionId": record.edit_session_id,
                "bindingEpoch": record.binding_epoch,
            },
            "expectedRevision": record.expected_revision,
            "changes": record.changes,
            "summary": record.summary,
            "createdAt": record.created_at,
            "expiresAt": _format_utc(record.expires_at),
            "status": status,
        }

    def grant_apply(
        self,
        message: dict[str, Any],
        principal_id: str,
    ) -> dict[str, Any]:
        """Authorize an office.apply request via HTTP and issue a one-time office.granted ticket."""
        validated = validate_office_message(message)
        if validated["type"] != "office.apply":
            raise _problem_error(
                "Expected office.apply message",
                "INVALID_REQUEST",
                "office.error.invalidMessage",
            )

        binding = validated["binding"]
        doc = self._documents.get(binding["documentId"])
        if doc is None:
            raise _problem_error(
                "Unknown documentId",
                "STALE_BINDING",
                "office.error.staleBinding",
            )

        # Idempotency lookup runs before proposal consumption check.
        payload_digest = compute_content_digest(canonical_json_bytes(validated))
        cached = self._check_idempotency(
            doc.storage_domain,
            doc.document_id,
            validated["operationId"],
            "office.apply",
            payload_digest,
        )
        if cached is not None:
            return cached.response

        _, session = self._require_active_session(binding, principal_id, required_scope="apply")

        proposal = self._proposals.get(validated["proposalId"])
        if proposal is None or proposal.principal_id != principal_id:
            raise _problem_error(
                "Proposal not found",
                "INVALID_REQUEST",
                "office.error.proposalNotFound",
            )
        if (
            proposal.document_id != binding["documentId"]
            or proposal.edit_session_id != binding["editSessionId"]
            or proposal.binding_epoch != binding["bindingEpoch"]
        ):
            raise _problem_error(
                "Proposal does not match active binding",
                "STALE_BINDING",
                "office.error.staleBinding",
            )
        if proposal.proposal_digest != validated["proposalDigest"]:
            raise _problem_error(
                "Proposal digest mismatch",
                "OPERATION_MISMATCH",
                "office.error.proposalDigestMismatch",
            )

        now = self._clock()
        if proposal.status != "pending":
            raise _problem_error(
                f"Proposal cannot be granted in status {proposal.status!r}",
                "STALE_REVISION",
                "office.error.proposalAlreadyConsumed",
            )
        if now >= proposal.expires_at:
            proposal.status = "expired"
            raise _problem_error(
                "Proposal approval window has expired",
                "APPROVAL_EXPIRED",
                "office.error.approvalExpired",
            )
        if validated["expectedRevision"] != session.revision or proposal.expected_revision != session.revision:
            raise _problem_error(
                "Document revision advanced before apply grant",
                "STALE_REVISION",
                "office.error.staleRevision",
            )

        ticket = secrets.token_urlsafe(32)
        execute_before = min(now + self._ticket_ttl, proposal.expires_at)
        if session.lease_expires_at is not None and session.lease_expires_at < execute_before:
            execute_before = session.lease_expires_at
        if execute_before <= now:
            proposal.status = "expired"
            raise _problem_error(
                "Proposal approval window has expired",
                "APPROVAL_EXPIRED",
                "office.error.approvalExpired",
            )
        proposal.status = "granted"
        proposal.grant_operation_id = validated["operationId"]
        proposal.ticket = ticket
        proposal.execute_before = execute_before

        granted = validate_office_message(
            {
                "schemaVersion": 1,
                "type": "office.granted",
                "binding": binding,
                "operationId": validated["operationId"],
                "expectedRevision": validated["expectedRevision"],
                "proposalId": proposal.proposal_id,
                "proposalDigest": proposal.proposal_digest,
                "associationId": session.association_id,
                "changes": proposal.changes,
                "ticket": ticket,
                "executeBefore": _format_utc(execute_before),
            }
        )
        self._store_idempotency(
            doc.storage_domain,
            doc.document_id,
            validated["operationId"],
            "office.apply",
            payload_digest,
            granted,
        )
        return granted

    def ack_apply(
        self,
        *,
        proposal_id: str,
        ticket: str,
        receipt: dict[str, Any],
        principal_id: str,
    ) -> dict[str, Any]:
        """Verify one-time execution ticket and record office.applied or office.failed."""
        validated = validate_office_message(receipt)
        if validated["type"] not in ("office.applied", "office.failed"):
            raise _problem_error(
                "Expected office.applied or office.failed receipt",
                "INVALID_REQUEST",
                "office.error.invalidMessage",
            )

        proposal = self._proposals.get(proposal_id)
        if proposal is None or proposal.principal_id != principal_id:
            raise _problem_error(
                "Proposal not found for receipt",
                "INVALID_REQUEST",
                "office.error.proposalNotFound",
            )
        if proposal.ticket != ticket or proposal.ticket_consumed:
            raise _problem_error(
                "Execution ticket is invalid or already consumed",
                "NOT_ALLOWED",
                "office.error.invalidExecutionTicket",
            )
        if proposal.grant_operation_id != validated["operationId"]:
            raise _problem_error(
                "Receipt operationId does not match granted operation",
                "OPERATION_MISMATCH",
                "office.error.operationMismatch",
            )

        binding = validated["binding"]
        _, session = self._require_active_session(binding, principal_id, required_scope="apply")

        now = self._clock()
        if proposal.execute_before is not None and now > proposal.execute_before:
            proposal.ticket_consumed = True
            proposal.status = "unknown_outcome"
            raise _problem_error(
                "Execution ticket expired before acknowledgement; outcome unknown",
                "UNKNOWN_OUTCOME",
                "office.error.unknownOutcome",
                retryable=False,
            )

        proposal.ticket_consumed = True
        if validated["type"] == "office.applied":
            if validated["revision"] != session.revision + 1:
                proposal.status = "unknown_outcome"
                raise _problem_error(
                    "Applied revision does not advance session revision by 1",
                    "STALE_REVISION",
                    "office.error.staleRevision",
                )
            session.revision = validated["revision"]
            proposal.status = "applied"
            return validated

        proposal.status = "failed"
        return validated

    def save_document(
        self,
        *,
        message: dict[str, Any],
        content_bytes: bytes,
        principal_id: str,
        if_match: str | None = None,
        restored_from: str | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Atomically save document content with strong ETag/If-Match and idempotency.

        Note (Acceptance A17):
            Idempotency lookup runs BEFORE If-Match / baseFileVersion checks so retrying a
            previously succeeded save after a response timeout returns the original office.saved
            result instead of a false SOURCE_CHANGED conflict.
        """
        validated = validate_office_message(message)
        if validated["type"] != "office.save":
            raise _problem_error(
                "Expected office.save message",
                "INVALID_REQUEST",
                "office.error.invalidMessage",
            )

        binding = validated["binding"]
        doc = self._documents.get(binding["documentId"])
        if doc is None:
            raise _problem_error(
                "Unknown documentId",
                "STALE_BINDING",
                "office.error.staleBinding",
            )

        actual_digest = compute_content_digest(content_bytes)
        if actual_digest != validated["contentDigest"]:
            raise _problem_error(
                "Uploaded bytes digest does not match contentDigest",
                "INVALID_REQUEST",
                "office.error.contentDigestMismatch",
            )

        # Idempotency check BEFORE If-Match / version conflict check (A17).
        payload_digest = compute_content_digest(canonical_json_bytes(validated))
        cached = self._check_idempotency(
            doc.storage_domain,
            doc.document_id,
            validated["operationId"],
            "office.save",
            payload_digest,
        )
        if cached is not None:
            return cached.response, str(cached.extra["etag"])

        _, session = self._require_active_session(binding, principal_id, required_scope="save")

        # Validate If-Match header (if supplied) and baseFileVersion against tracked version.
        expected_etag = doc.etag
        if if_match is not None and if_match.strip() != expected_etag:
            raise _problem_error(
                "If-Match ETag does not match current document version",
                "SOURCE_CHANGED",
                "office.error.sourceChanged",
            )
        if validated["baseFileVersion"] != doc.file_version:
            raise _problem_error(
                "baseFileVersion is stale; source file has changed",
                "SOURCE_CHANGED",
                "office.error.sourceChanged",
            )

        # Also detect out-of-band external edits on disk before overwriting.
        disk_bytes = self._storage.read_bytes(doc.storage_domain, doc.canonical_locator)
        disk_digest = compute_content_digest(disk_bytes)
        if disk_digest != doc.content_digest:
            raise _problem_error(
                "Source file was modified externally on disk",
                "SOURCE_CHANGED",
                "office.error.sourceChanged",
            )

        next_counter = doc.version_counter + 1
        next_version = f"v{next_counter}"
        snap_locator = self._storage.save_snapshot(
            doc.storage_domain,
            doc.document_id,
            next_version,
            content_bytes,
        )
        self._storage.write_atomic(doc.storage_domain, doc.canonical_locator, content_bytes)

        doc.version_counter = next_counter
        doc.file_version = next_version
        doc.content_digest = actual_digest
        doc.versions.append(
            VersionRecord(
                file_version=next_version,
                content_digest=actual_digest,
                snapshot_locator=snap_locator,
                saved_revision=validated["snapshotRevision"],
                saved_at=_format_utc(self._clock()),
                principal_id=principal_id,
                restored_from=restored_from,
            )
        )
        self._persist_document_manifest(doc)
        session.saved_revision = validated["snapshotRevision"]
        if validated["snapshotRevision"] > session.revision:
            session.revision = validated["snapshotRevision"]
        session.file_version = next_version

        # Clear any persisted recovery drafts for this document once safely saved.
        stale_draft_keys = [key for key in self._drafts if key[0] == doc.document_id]
        for key in stale_draft_keys:
            del self._drafts[key]

        saved = validate_office_message(
            {
                "schemaVersion": 1,
                "type": "office.saved",
                "binding": binding,
                "operationId": validated["operationId"],
                "savedRevision": validated["snapshotRevision"],
                "fileVersion": next_version,
            }
        )
        self._store_idempotency(
            doc.storage_domain,
            doc.document_id,
            validated["operationId"],
            "office.save",
            payload_digest,
            saved,
            extra={"etag": doc.etag},
        )
        return saved, doc.etag

    def save_copy(
        self,
        *,
        binding: dict[str, Any],
        operation_id: str,
        suggested_name: str,
        content_bytes: bytes,
        principal_id: str,
    ) -> dict[str, Any]:
        """Create an idempotent sibling copy without generating duplicate copies on retry (A21)."""
        doc, _ = self._require_active_session(binding, principal_id, required_scope="save_copy")
        content_digest = compute_content_digest(content_bytes)
        payload_digest = compute_content_digest(
            canonical_json_bytes(
                {
                    "binding": binding,
                    "suggestedName": suggested_name,
                    "contentDigest": content_digest,
                }
            )
        )
        cached = self._check_idempotency(
            doc.storage_domain,
            doc.document_id,
            operation_id,
            "office.save_copy",
            payload_digest,
        )
        if cached is not None:
            return cached.response

        if "/" in suggested_name or "\\" in suggested_name or ".." in suggested_name or not suggested_name.strip():
            raise _problem_error(
                "Invalid copy filename",
                "INVALID_REQUEST",
                "office.error.invalidFilename",
            )

        parent = Path(doc.canonical_locator).parent
        stem = Path(suggested_name).stem
        suffix = Path(suggested_name).suffix
        candidate_name = suggested_name
        index = 1
        while True:
            rel = str(parent / candidate_name) if str(parent) != "." else candidate_name
            rel_posix = rel.replace("\\", "/")
            if not self._storage.exists(doc.storage_domain, rel_posix):
                target_locator = rel_posix
                break
            candidate_name = f"{stem}({index}){suffix}"
            index += 1

        self._storage.write_atomic(doc.storage_domain, target_locator, content_bytes)
        copy_doc = self._get_or_register_document(
            doc.storage_domain,
            target_locator,
            doc.format,
            principal_id,
        )
        result = {
            "documentId": copy_doc.document_id,
            "locator": target_locator,
            "fileVersion": copy_doc.file_version,
            "etag": copy_doc.etag,
            "contentDigest": copy_doc.content_digest,
        }
        self._store_idempotency(
            doc.storage_domain,
            doc.document_id,
            operation_id,
            "office.save_copy",
            payload_digest,
            result,
        )
        return result

    def list_versions(self, document_id: str, principal_id: str | None = None) -> list[dict[str, Any]]:
        """Return historical version metadata for the Version & Recovery panel."""
        doc = (
            self._require_document_owner(document_id, principal_id)
            if principal_id is not None
            else self._documents.get(document_id)
        )
        if doc is None:
            raise _problem_error(
                "Unknown documentId",
                "INVALID_REQUEST",
                "office.error.documentNotFound",
            )
        return [
            {
                "fileVersion": ver.file_version,
                "contentDigest": ver.content_digest,
                "savedRevision": ver.saved_revision,
                "savedAt": ver.saved_at,
                "principalId": ver.principal_id,
                "restoredFrom": ver.restored_from,
            }
            for ver in doc.versions
        ]

    def read_version_bytes(
        self,
        document_id: str,
        file_version: str,
        principal_id: str | None = None,
    ) -> bytes:
        """Read immutable snapshot bytes for a historical version."""
        doc = (
            self._require_document_owner(document_id, principal_id)
            if principal_id is not None
            else self._documents.get(document_id)
        )
        if doc is None:
            raise _problem_error(
                "Unknown documentId",
                "INVALID_REQUEST",
                "office.error.documentNotFound",
            )
        for ver in doc.versions:
            if ver.file_version == file_version:
                return self._storage.read_snapshot(doc.storage_domain, ver.snapshot_locator)
        raise _problem_error(
            "Requested fileVersion not found",
            "INVALID_REQUEST",
            "office.error.versionNotFound",
        )

    def save_recovery_draft(
        self,
        *,
        binding: dict[str, Any],
        revision: int,
        base_file_version: str,
        snapshot_bytes: bytes,
        principal_id: str,
    ) -> DraftSnapshot:
        """Persist an isolated full-snapshot recovery draft without overwriting source file."""
        doc, _ = self._require_active_session(binding, principal_id)
        key = (doc.document_id, binding["editSessionId"])
        existing = self._drafts.get(key)
        if existing is not None and revision < existing.revision:
            raise _problem_error(
                "Recovery draft revision must not move backward",
                "STALE_REVISION",
                "office.error.staleRevision",
            )

        digest = compute_content_digest(snapshot_bytes)
        snap_id = f"draft_{binding['editSessionId']}_r{revision}"
        snap_locator = self._storage.save_snapshot(doc.storage_domain, doc.document_id, snap_id, snapshot_bytes)
        draft = DraftSnapshot(
            document_id=doc.document_id,
            edit_session_id=binding["editSessionId"],
            binding_epoch=binding["bindingEpoch"],
            revision=revision,
            base_file_version=base_file_version,
            content_digest=digest,
            snapshot_locator=snap_locator,
            saved_at=_format_utc(self._clock()),
        )
        self._drafts[key] = draft
        return draft

    def load_recovery_draft(
        self,
        document_id: str,
        edit_session_id: str,
        principal_id: str | None = None,
    ) -> tuple[DraftSnapshot, bytes, bool] | None:
        """Load the latest recovery draft for a specific session and report source drift."""
        doc = (
            self._require_document_owner(document_id, principal_id)
            if principal_id is not None
            else self._documents.get(document_id)
        )
        if doc is None:
            return None
        draft = self._drafts.get((document_id, edit_session_id))
        if draft is None:
            return None
        data = self._storage.read_snapshot(doc.storage_domain, draft.snapshot_locator)
        source_drifted = draft.base_file_version != doc.file_version
        return draft, data, source_drifted

    def load_latest_recovery_draft(
        self,
        document_id: str,
        principal_id: str,
    ) -> tuple[DraftSnapshot, bytes, bool] | None:
        """Load the most recent recovery draft across sessions for a document (A20 reload)."""
        doc = self._require_document_owner(document_id, principal_id)
        candidates = [draft for (doc_key, _), draft in self._drafts.items() if doc_key == doc.document_id]
        if not candidates:
            return None
        latest = max(candidates, key=lambda d: (d.binding_epoch, d.revision, d.saved_at))
        data = self._storage.read_snapshot(doc.storage_domain, latest.snapshot_locator)
        source_drifted = latest.base_file_version != doc.file_version
        return latest, data, source_drifted

    def clear_recovery_drafts(self, document_id: str, principal_id: str) -> None:
        """Discard all isolated recovery drafts for a document."""
        doc = self._require_document_owner(document_id, principal_id)
        keys = [key for key in self._drafts if key[0] == doc.document_id]
        for key in keys:
            del self._drafts[key]
