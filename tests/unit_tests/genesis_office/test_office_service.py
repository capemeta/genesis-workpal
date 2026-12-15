"""Unit tests for framework-agnostic OfficeCollaborationService covering core acceptance gates."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.genesis_office.contract import (
    OfficeContractError,
    compute_content_digest,
)
from jiuwenswarm.genesis_office.service import (
    LocalFilesystemStorageAdapter,
    OfficeCollaborationService,
)


class _MutableClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


def _setup_service(
    tmp_path: Path,
    initial_bytes: bytes = b"initial-xlsx-payload",
) -> tuple[OfficeCollaborationService, LocalFilesystemStorageAdapter, _MutableClock]:
    clock = _MutableClock(datetime(2026, 12, 13, 3, 0, 0, tzinfo=timezone.utc))
    storage = LocalFilesystemStorageAdapter(tmp_path / "data", tmp_path / "snapshots")
    storage.write_atomic("workspace_1", "reports/east_q3.xlsx", initial_bytes)
    service = OfficeCollaborationService(storage=storage, clock=clock)
    return service, storage, clock


def _open_default_session(service: OfficeCollaborationService) -> dict[str, Any]:
    return service.open_session(
        storage_domain="workspace_1",
        canonical_locator="reports/east_q3.xlsx",
        principal_id="user_1",
        association_id="chat_link_1",
        doc_format="xlsx",
        scopes=["read", "propose", "apply", "save", "save_copy", "undo"],
        actions=["xlsx.set_values", "xlsx.set_formula"],
        authorized_read_ranges=[
            {"sheetId": "s_east", "rowStart": 3, "rowEnd": 7, "colStart": 2, "colEnd": 5},
        ],
        authorized_write_ranges=[
            {"sheetId": "s_east", "rowStart": 3, "rowEnd": 7, "colStart": 3, "colEnd": 5},
        ],
    )


def test_hero_e4_end_to_end_lifecycle_and_version_history(tmp_path: Path) -> None:
    """A01/A03: Full propose -> inspect -> HTTP grant -> ack -> atomic save -> version history."""
    service, storage, _ = _setup_service(tmp_path)
    session = _open_default_session(service)
    binding = session["binding"]
    assert session["fileVersion"] == "v1"
    assert session["revision"] == 0

    proposed = service.register_proposal(
        {
            "schemaVersion": 1,
            "type": "office.propose",
            "binding": binding,
            "operationId": "op_propose_1",
            "expectedRevision": 0,
            "changes": [
                {
                    "action": "xlsx.set_formula",
                    "range": {
                        "sheetId": "s_east",
                        "rowStart": 3,
                        "rowEnd": 4,
                        "colStart": 4,
                        "colEnd": 5,
                    },
                    "formula": '=IF(C4=0,"",(D4-C4)/C4)',
                }
            ],
        },
        principal_id="user_1",
    )
    assert proposed["type"] == "office.proposed"

    # Proposal query endpoint for user inspection before confirm
    detail = service.get_proposal(proposed["proposalId"], principal_id="user_1")
    assert detail["status"] == "pending"
    assert detail["proposalDigest"] == proposed["proposalDigest"]

    # HTTP grant -> returns one-time ticket
    granted = service.grant_apply(
        {
            "schemaVersion": 1,
            "type": "office.apply",
            "binding": binding,
            "operationId": "op_apply_1",
            "expectedRevision": 0,
            "proposalId": proposed["proposalId"],
            "proposalDigest": proposed["proposalDigest"],
        },
        principal_id="user_1",
    )
    assert granted["type"] == "office.granted"
    assert len(granted["ticket"]) >= 24

    # Frontend executes and acknowledges with ticket
    applied = service.ack_apply(
        proposal_id=proposed["proposalId"],
        ticket=granted["ticket"],
        receipt={
            "schemaVersion": 1,
            "type": "office.applied",
            "binding": binding,
            "operationId": "op_apply_1",
            "revision": 1,
            "undoable": True,
        },
        principal_id="user_1",
    )
    assert applied["revision"] == 1
    assert service.get_proposal(proposed["proposalId"], principal_id="user_1")["status"] == "applied"

    # Replaying consumed ticket must be rejected
    with pytest.raises(OfficeContractError) as replay_exc:
        service.ack_apply(
            proposal_id=proposed["proposalId"],
            ticket=granted["ticket"],
            receipt=applied,
            principal_id="user_1",
        )
    assert replay_exc.value.problem.code == "NOT_ALLOWED"

    # Save atomically with strong ETag / If-Match
    new_bytes = b"updated-xlsx-v2-bytes"
    saved, etag = service.save_document(
        message={
            "schemaVersion": 1,
            "type": "office.save",
            "binding": binding,
            "operationId": "op_save_1",
            "snapshotRevision": 1,
            "baseFileVersion": "v1",
            "contentDigest": compute_content_digest(new_bytes),
        },
        content_bytes=new_bytes,
        principal_id="user_1",
        if_match='"v1"',
    )
    assert saved["fileVersion"] == "v2"
    assert etag == '"v2"'
    assert storage.read_bytes("workspace_1", "reports/east_q3.xlsx") == new_bytes

    # Version history preserves immutable v1 and v2 snapshots
    versions = service.list_versions(binding["documentId"])
    assert [v["fileVersion"] for v in versions] == ["v1", "v2"]
    assert service.read_version_bytes(binding["documentId"], "v1") == b"initial-xlsx-payload"
    assert service.read_version_bytes(binding["documentId"], "v2") == new_bytes


def test_stale_revision_after_manual_edit_a02(tmp_path: Path) -> None:
    """A02: Manual edit advancing revision invalidates pending proposal grant."""
    service, _, _ = _setup_service(tmp_path)
    session = _open_default_session(service)
    binding = session["binding"]

    proposed = service.register_proposal(
        {
            "schemaVersion": 1,
            "type": "office.propose",
            "binding": binding,
            "operationId": "op_p",
            "expectedRevision": 0,
            "changes": [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": "s_east", "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
                    "values": [[440]],
                }
            ],
        },
        principal_id="user_1",
    )

    service.advance_manual_revision(binding, principal_id="user_1", new_revision=1)

    with pytest.raises(OfficeContractError) as exc_info:
        service.grant_apply(
            {
                "schemaVersion": 1,
                "type": "office.apply",
                "binding": binding,
                "operationId": "op_a",
                "expectedRevision": 0,
                "proposalId": proposed["proposalId"],
                "proposalDigest": proposed["proposalDigest"],
            },
            principal_id="user_1",
        )
    assert exc_info.value.problem.code == "STALE_REVISION"


def test_stale_binding_when_new_writer_takes_lease_a04_a06(tmp_path: Path) -> None:
    """A04/A06: Re-opening document increments bindingEpoch and blocks old session."""
    service, _, _ = _setup_service(tmp_path)
    session_1 = _open_default_session(service)
    session_2 = _open_default_session(service)
    assert session_2["binding"]["bindingEpoch"] == session_1["binding"]["bindingEpoch"] + 1

    with pytest.raises(OfficeContractError) as exc_info:
        service.register_proposal(
            {
                "schemaVersion": 1,
                "type": "office.propose",
                "binding": session_1["binding"],
                "operationId": "op_old_epoch",
                "expectedRevision": 0,
                "changes": [
                    {
                        "action": "xlsx.set_values",
                        "range": {"sheetId": "s_east", "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
                        "values": [[440]],
                    }
                ],
            },
            principal_id="user_1",
        )
    assert exc_info.value.problem.code == "STALE_BINDING"


def test_source_changed_on_external_disk_edit_a05(tmp_path: Path) -> None:
    """A05: External on-disk modification triggers SOURCE_CHANGED and protects the file."""
    service, storage, _ = _setup_service(tmp_path)
    session = _open_default_session(service)
    binding = session["binding"]

    # Simulate external process modifying file on disk
    external_bytes = b"externally-edited-by-excel-desktop"
    storage.write_atomic("workspace_1", "reports/east_q3.xlsx", external_bytes)

    attempted = b"web-editor-overwrite-attempt"
    with pytest.raises(OfficeContractError) as exc_info:
        service.save_document(
            message={
                "schemaVersion": 1,
                "type": "office.save",
                "binding": binding,
                "operationId": "op_save_conflict",
                "snapshotRevision": 1,
                "baseFileVersion": "v1",
                "contentDigest": compute_content_digest(attempted),
            },
            content_bytes=attempted,
            principal_id="user_1",
            if_match='"v1"',
        )
    assert exc_info.value.problem.code == "SOURCE_CHANGED"
    assert storage.read_bytes("workspace_1", "reports/east_q3.xlsx") == external_bytes

    # Reloading latest via open_session syncs tracked digest as v2, so subsequent edits save cleanly as v3
    reloaded = _open_default_session(service)
    assert reloaded["fileVersion"] == "v2"
    new_after_reload = b"user-edit-after-reload"
    saved_v3, etag_v3 = service.save_document(
        message={
            "schemaVersion": 1,
            "type": "office.save",
            "binding": reloaded["binding"],
            "operationId": "op_save_after_reload",
            "snapshotRevision": 1,
            "baseFileVersion": "v2",
            "contentDigest": compute_content_digest(new_after_reload),
        },
        content_bytes=new_after_reload,
        principal_id="user_1",
        if_match='"v2"',
    )
    assert saved_v3["fileVersion"] == "v3"
    assert etag_v3 == '"v3"'
    assert [v["fileVersion"] for v in service.list_versions(reloaded["binding"]["documentId"], principal_id="user_1")] == [
        "v1",
        "v2",
        "v3",
    ]


def test_save_idempotency_checked_before_if_match_a17(tmp_path: Path) -> None:
    """A17: Retrying succeeded save returns cached v2 instead of false SOURCE_CHANGED."""
    service, _, _ = _setup_service(tmp_path)
    session = _open_default_session(service)
    binding = session["binding"]

    new_bytes = b"saved-once-bytes"
    save_msg = {
        "schemaVersion": 1,
        "type": "office.save",
        "binding": binding,
        "operationId": "op_save_retry",
        "snapshotRevision": 1,
        "baseFileVersion": "v1",
        "contentDigest": compute_content_digest(new_bytes),
    }
    first_saved, first_etag = service.save_document(
        message=save_msg,
        content_bytes=new_bytes,
        principal_id="user_1",
        if_match='"v1"',
    )
    assert first_saved["fileVersion"] == "v2"

    # Client retries the exact same save request after network timeout (still passing old If-Match "v1")
    retry_saved, retry_etag = service.save_document(
        message=save_msg,
        content_bytes=new_bytes,
        principal_id="user_1",
        if_match='"v1"',
    )
    assert retry_saved == first_saved
    assert retry_etag == first_etag

    # Reusing the same operationId with different content must return OPERATION_MISMATCH
    other_bytes = b"different-payload"
    with pytest.raises(OfficeContractError) as mismatch_exc:
        service.save_document(
            message={
                **save_msg,
                "contentDigest": compute_content_digest(other_bytes),
            },
            content_bytes=other_bytes,
            principal_id="user_1",
            if_match='"v1"',
        )
    assert mismatch_exc.value.problem.code == "OPERATION_MISMATCH"


def test_proposal_unauthorized_write_and_formula_read_a15(tmp_path: Path) -> None:
    """A15: Proposal writing outside write scope or reading outside read scope is blocked."""
    service, _, _ = _setup_service(tmp_path)
    session = _open_default_session(service)
    binding = session["binding"]

    # Formula tries to read unauthorized cell Z99
    with pytest.raises(OfficeContractError) as exc_read:
        service.register_proposal(
            {
                "schemaVersion": 1,
                "type": "office.propose",
                "binding": binding,
                "operationId": "op_unauth_read",
                "expectedRevision": 0,
                "changes": [
                    {
                        "action": "xlsx.set_formula",
                        "range": {"sheetId": "s_east", "rowStart": 3, "rowEnd": 4, "colStart": 4, "colEnd": 5},
                        "formula": "=IF(Z99>0,1,0)",
                    }
                ],
            },
            principal_id="user_1",
        )
    assert exc_read.value.problem.code == "NOT_ALLOWED"

    # Value edit tries to write unauthorized column C (only D..E authorized for write)
    with pytest.raises(OfficeContractError) as exc_write:
        service.register_proposal(
            {
                "schemaVersion": 1,
                "type": "office.propose",
                "binding": binding,
                "operationId": "op_unauth_write",
                "expectedRevision": 0,
                "changes": [
                    {
                        "action": "xlsx.set_values",
                        "range": {"sheetId": "s_east", "rowStart": 3, "rowEnd": 4, "colStart": 2, "colEnd": 3},
                        "values": [[999]],
                    }
                ],
            },
            principal_id="user_1",
        )
    assert exc_write.value.problem.code == "NOT_ALLOWED"


def test_approval_expiry_and_ticket_timeout_unknown_outcome(tmp_path: Path) -> None:
    """Expired proposal -> APPROVAL_EXPIRED; expired execution ticket -> UNKNOWN_OUTCOME."""
    service, _, clock = _setup_service(tmp_path)
    session = _open_default_session(service)
    binding = session["binding"]

    proposed_1 = service.register_proposal(
        {
            "schemaVersion": 1,
            "type": "office.propose",
            "binding": binding,
            "operationId": "op_exp_1",
            "expectedRevision": 0,
            "changes": [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": "s_east", "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
                    "values": [[440]],
                }
            ],
        },
        principal_id="user_1",
    )
    clock.advance(601)
    with pytest.raises(OfficeContractError) as exp_exc:
        service.grant_apply(
            {
                "schemaVersion": 1,
                "type": "office.apply",
                "binding": binding,
                "operationId": "op_apply_exp",
                "expectedRevision": 0,
                "proposalId": proposed_1["proposalId"],
                "proposalDigest": proposed_1["proposalDigest"],
            },
            principal_id="user_1",
        )
    assert exp_exc.value.problem.code == "APPROVAL_EXPIRED"

    # Register fresh proposal, grant ticket, then let ticket expire before ack -> UNKNOWN_OUTCOME
    proposed_2 = service.register_proposal(
        {
            "schemaVersion": 1,
            "type": "office.propose",
            "binding": binding,
            "operationId": "op_exp_2",
            "expectedRevision": 0,
            "changes": [
                {
                    "action": "xlsx.set_values",
                    "range": {"sheetId": "s_east", "rowStart": 3, "rowEnd": 4, "colStart": 3, "colEnd": 4},
                    "values": [[440]],
                }
            ],
        },
        principal_id="user_1",
    )
    granted = service.grant_apply(
        {
            "schemaVersion": 1,
            "type": "office.apply",
            "binding": binding,
            "operationId": "op_apply_timeout",
            "expectedRevision": 0,
            "proposalId": proposed_2["proposalId"],
            "proposalDigest": proposed_2["proposalDigest"],
        },
        principal_id="user_1",
    )
    clock.advance(80)
    with pytest.raises(OfficeContractError) as timeout_exc:
        service.ack_apply(
            proposal_id=proposed_2["proposalId"],
            ticket=granted["ticket"],
            receipt={
                "schemaVersion": 1,
                "type": "office.applied",
                "binding": binding,
                "operationId": "op_apply_timeout",
                "revision": 1,
                "undoable": True,
            },
            principal_id="user_1",
        )
    assert timeout_exc.value.problem.code == "UNKNOWN_OUTCOME"
    assert service.get_proposal(proposed_2["proposalId"], principal_id="user_1")["status"] == "unknown_outcome"


def test_idempotent_save_copy_a21_and_recovery_draft_a20(tmp_path: Path) -> None:
    """A21 save_copy avoids duplicate copies on retry; A20 recovery draft enforces monotonicity."""
    service, storage, _ = _setup_service(tmp_path)
    session = _open_default_session(service)
    binding = session["binding"]

    copy_bytes = b"copy-snapshot-bytes"
    first_copy = service.save_copy(
        binding=binding,
        operation_id="op_copy_1",
        suggested_name="east_q3-副本.xlsx",
        content_bytes=copy_bytes,
        principal_id="user_1",
    )
    retry_copy = service.save_copy(
        binding=binding,
        operation_id="op_copy_1",
        suggested_name="east_q3-副本.xlsx",
        content_bytes=copy_bytes,
        principal_id="user_1",
    )
    assert retry_copy == first_copy
    assert first_copy["locator"] == "reports/east_q3-副本.xlsx"
    assert not storage.exists("workspace_1", "reports/east_q3-副本(1).xlsx")

    # A20: Recovery draft monotonicity & drift detection
    draft_v1 = b"draft-rev-2-bytes"
    service.save_recovery_draft(
        binding=binding,
        revision=2,
        base_file_version="v1",
        snapshot_bytes=draft_v1,
        principal_id="user_1",
    )
    with pytest.raises(OfficeContractError) as rev_exc:
        service.save_recovery_draft(
            binding=binding,
            revision=1,
            base_file_version="v1",
            snapshot_bytes=b"older-draft",
            principal_id="user_1",
        )
    assert rev_exc.value.problem.code == "STALE_REVISION"

    loaded = service.load_recovery_draft(binding["documentId"], binding["editSessionId"])
    assert loaded is not None
    draft, restored_bytes, drifted = loaded
    assert draft.revision == 2
    assert restored_bytes == draft_v1
    assert drifted is False


def test_version_manifest_survives_restart_and_detects_offline_external_edit(tmp_path: Path) -> None:
    """Persisted manifest.json restores full v1/v2 history after process restart and logs offline external edits as v3."""
    service_1, storage, clock = _setup_service(tmp_path, initial_bytes=b"v1-original-content")
    s1 = _open_default_session(service_1)
    binding = s1["binding"]

    v2_bytes = b"v2-saved-content"
    service_1.save_document(
        message={
            "schemaVersion": 1,
            "type": "office.save",
            "binding": binding,
            "operationId": "op_persist_v2",
            "snapshotRevision": 1,
            "baseFileVersion": "v1",
            "contentDigest": compute_content_digest(v2_bytes),
        },
        content_bytes=v2_bytes,
        principal_id="user_1",
        if_match='"v1"',
    )

    # Simulate full server process restart with a brand-new OfficeCollaborationService instance
    service_2 = OfficeCollaborationService(storage=storage, clock=clock)
    s2 = _open_default_session(service_2)
    assert s2["fileVersion"] == "v2"
    versions_after_restart = service_2.list_versions(s2["binding"]["documentId"], principal_id="user_1")
    assert [v["fileVersion"] for v in versions_after_restart] == ["v1", "v2"]
    assert service_2.read_version_bytes(s2["binding"]["documentId"], "v1", principal_id="user_1") == b"v1-original-content"

    # Simulate offline external edit in desktop Excel followed by another server restart -> auto-recorded as v3
    storage.write_atomic("workspace_1", "reports/east_q3.xlsx", b"v3-edited-in-excel")
    service_3 = OfficeCollaborationService(storage=storage, clock=clock)
    s3 = _open_default_session(service_3)
    assert s3["fileVersion"] == "v3"
    assert [v["fileVersion"] for v in service_3.list_versions(s3["binding"]["documentId"], principal_id="user_1")] == [
        "v1",
        "v2",
        "v3",
    ]

