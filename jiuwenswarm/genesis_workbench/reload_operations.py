"""Durable reload admission for explicitly managed, single-desktop workspaces.

The desktop lease serializes processes. The shorter journal lock serializes
workers of one turn. Never acquire a desktop, task or browser lock inside it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import stat
import threading
import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from jiuwenswarm.common.config_persistence import atomic_write

from .errors import WorkbenchError
from .history_store import claim_desktop, claim_execution, validate_session_id

_JOURNAL = threading.Lock()
_INDEX = ".reload-pending.json"
_MARKER = ".reload-managed"
MAX_REQUEST_OPERATIONS = 16
_LIMIT = 256 * 1024
UNVERIFIED = "WORKBENCH_PAGE_READ_UNVERIFIED"
_HEX = re.compile("[a-f0-9]{64}")
Id = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Key = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Target = Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}$")]


def _require(condition: bool) -> None:
    if not condition:
        raise WorkbenchError(409, UNVERIFIED, "Reload outcome unavailable")


class ReloadIncomplete(WorkbenchError):
    """A trusted current-list reader stopped without producing a deliverable."""

    def __init__(self, state: str) -> None:
        code, self.detail_key = {
            "blocked": ("RELOAD_REQUEST_BLOCKED", "workbenchPlan.readOnlyRequestBlocked"),
            "completed": ("RELOAD_SOURCE_MISSING", "workbenchPlan.reloadSourceMissing"),
            "delivery_failed": ("RELOAD_DELIVERY_FAILED", "workbenchPlan.reloadDeliveryFailed"),
            "timeout": ("PLAN_READ_TIMEOUT", "workbenchPlan.readTimeout"),
            "skipped": ("RELOAD_NOT_DISPATCHED", "workbenchPlan.manualRefreshRequired"),
        }.get(state, (UNVERIFIED, "workbenchRuntime.outcomeUnverified"))
        super().__init__(409, code, "Current list unavailable")


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    operation_id: Id
    tab_id: Target
    app_id: Target


class Locator(_Record):
    wb_session_id: str
    request_stem: Id
    turn_id: Target


class _Operation(_Record):
    scope_key: Key
    state: Literal["pending", "skipped", "blocked", "completed", "reviewed"]
    reason: str
    reviewed_at: int | None = Field(default=None, gt=0)
    reviewer: Key | None = None


_REASONS = {
    "pending": {"registered", "registration_interrupted"},
    "skipped": {"not_dispatched", "cancelled_before_send"},
    "blocked": {"request_blocked"},
    "completed": {"verified"},
    "reviewed": {"checked_no_issue"},
}


@contextmanager
def _storage() -> Iterator[None]:
    try:
        yield
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise WorkbenchError(409, UNVERIFIED, "Cannot verify reload records") from exc


def _unique(pairs: list) -> dict:
    data = dict(pairs)
    _require(len(data) == len(pairs))
    return data


def _exists(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    _require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return True


def _read(path: Path) -> dict:
    _require(_exists(path) and path.is_file())
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    _require(len(raw) <= _LIMIT)
    data = json.loads(raw, object_pairs_hook=_unique)
    _require(isinstance(data, dict))
    return data


def _serialize(data: dict) -> bytes:
    raw = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
    _require(len(raw) <= _LIMIT)
    return raw


def _write(path: Path, data: dict) -> None:
    raw = _serialize(data)
    try:
        atomic_write(path, raw)
    except OSError:
        # Replacement can precede a failed directory sync. Even a matching
        # readback here is insufficient authority to dispatch.
        if _exists(path):
            _read(path)
        raise
    _require(_read(path) == data)


def _operations(request: dict) -> list[_Operation]:
    raw = request.get("reload_operations", [])
    _require(isinstance(raw, list) and len(raw) <= MAX_REQUEST_OPERATIONS)
    items = [_Operation.model_validate(item) for item in raw]
    for item in items:
        expected = {"reviewed_at", "reviewer"} if item.state == "reviewed" else set()
        _require(item.model_fields_set & {"reviewed_at", "reviewer"} == expected)
        _require(not expected or bool(item.reviewed_at and item.reviewer))
        _require(item.reason in _REASONS[item.state])
    _require(len({item.operation_id for item in items}) == len({item.tab_id for item in items}) == len(items))
    return items


def request_exists(path: Path) -> bool:
    """Reject linked parents and dangling links before creating a new request."""
    with _storage():
        _require(_exists(path.parent.parent))
        path.parent.mkdir(exist_ok=True)
        _require(_exists(path.parent) and path.parent.is_dir())
        return _exists(path)


def read_request(path: Path) -> dict:
    with _storage():
        _require(_exists(path.parent.parent) and _exists(path.parent))
        data = _read(path)
        _require(isinstance(data.get("turn_id"), str) and bool(data["turn_id"]))
        _require(bool(_HEX.fullmatch(data.get("fingerprint", ""))))
        if "tabs_fingerprint" in data or "reload_operations" in data:
            _require(bool(_HEX.fullmatch(data.get("tabs_fingerprint", ""))))
        _operations(data)
        return data


@contextmanager
def update_request(path: Path, turn_id: str) -> Iterator[dict]:
    """Merge against the latest admission, including trial and direct run IDs."""
    with _storage(), _JOURNAL:
        request = read_request(path)
        _require(request.get("turn_id") == turn_id)
        yield request
        _operations(request)
        _write(path, request)


def _managed(root: Path, domain_digest: str | None = None) -> bool:
    marker = _exists(root / _MARKER)
    index = _exists(root / _INDEX)
    _require(marker == index)
    if marker:
        data = _read(root / _MARKER)
        _require(data.keys() == {"schema", "domain_digest"} and type(data["schema"]) is int and data["schema"] == 1)
        _require(bool(_HEX.fullmatch(data["domain_digest"])))
        _require(domain_digest is None or data["domain_digest"] == domain_digest)
    return marker


def _entries(root: Path, domain_digest: str | None = None) -> dict[str, Locator]:
    _require(_managed(root, domain_digest))
    data = _read(root / _INDEX)
    _require(data.keys() == {"schema", "entries"} and type(data["schema"]) is int and data["schema"] == 1)
    entries = data["entries"]
    _require(isinstance(entries, dict) and len(entries) <= 256)
    result = {}
    for key, raw in entries.items():
        item = Locator.model_validate(raw)
        _require(bool(_HEX.fullmatch(key)) and validate_session_id(item.wb_session_id) == item.wb_session_id)
        result[key] = item
    _require(len({ref.operation_id for ref in result.values()}) == len(result))
    return result


def _index_data(entries: dict[str, Locator]) -> dict:
    _require(len(entries) <= 256)
    return {"schema": 1, "entries": {key: ref.model_dump() for key, ref in entries.items()}}


def _save(root: Path, entries: dict[str, Locator]) -> None:
    _write(root / _INDEX, _index_data(entries))


def _requests(directory: Path) -> Iterator[tuple[Path, dict]]:
    folder = directory / "turn_requests"
    if _exists(folder):
        _require(_exists(directory) and folder.is_dir())
        for path in folder.iterdir():
            if path.suffix == ".json":
                _require(bool(re.fullmatch("[0-9a-f]{32}", path.stem)))
                yield path, read_request(path)


def check_delete(directory: Path) -> None:
    """Called with the session activity, desktop and asset leases held."""
    with _storage():
        if _managed(directory.parent):
            _require(all(directory.parent / ref.wb_session_id != directory for ref in _entries(directory.parent).values()))
            for _, request in _requests(directory):
                _require(all(item.state != "pending" for item in _operations(request)))


def require_available(root: Path, service: ReloadOperations | None, owner: str, apps: set[str]) -> None:
    """A disabled dispatcher cannot silently bypass an existing managed workspace."""
    with _storage():
        if service is not None:
            _require(service.root == root.resolve())
            service.check(owner, apps)
        else:
            _require(not _managed(root))


def run_automation(
    root: Path, service: ReloadOperations | None, scope: dict, operation: Callable[[], dict],
) -> dict:
    """Independent draft actions run in a worker that owns its own desktop lease."""
    if service is None:
        with _storage():
            _require(not _managed(root))
        return operation()
    with claim_desktop(root):
        require_available(root, service, scope["owner"], {scope["app_id"]})
        return operation()


@dataclass(frozen=True)
class ReloadPolicy:
    """Trusted assembly only. None of these decisions are request parameters."""

    owner: Callable[[], str]
    domains: Mapping[str, str]
    authorize: Callable[[Locator], bool]
    stopped: Callable[[Locator], bool]


class ReloadOperations:
    """Use register, finish and check only inside an existing execution lease."""

    def __init__(self, root: Path, policy: ReloadPolicy) -> None:
        self.root = root.resolve()
        self.policy = policy
        self._domains = dict(policy.domains)
        self._domain_digest = sha256(json.dumps(self._domains, sort_keys=True).encode()).hexdigest()
        self._issued: dict[str, Locator] = {}
        self._known: dict[str, Locator] = {}
        self._ready = False

    def _entries(self) -> dict[str, Locator]:
        entries = _entries(self.root, self._domain_digest)
        # Another process may have settled an operation, or an older but
        # syntactically valid index may have replaced the current one.
        if self._ready and entries != self._known:
            self._audit(entries)
            for key, ref in entries.items():
                path = self._path(ref)
                _require(self._key(self._owner(path.parent.parent), ref.app_id) == key)
                self._match(read_request(path), key, ref)
            self._known = entries.copy()
        return entries

    def _save_entries(self, entries: dict[str, Locator]) -> None:
        _save(self.root, entries)
        self._known = entries.copy()

    def _key(self, owner: str, app: str) -> str:
        domain = self._domains.get(app)
        _require(bool(_HEX.fullmatch(owner)) and isinstance(domain, str) and bool(domain.strip()))
        return sha256(json.dumps([owner, domain], separators=(",", ":")).encode()).hexdigest()

    def _path(self, ref: Locator) -> Path:
        _require(validate_session_id(ref.wb_session_id) == ref.wb_session_id)
        return self.root / ref.wb_session_id / "turn_requests" / (ref.request_stem + ".json")

    def _owner(self, directory: Path) -> str:
        _require(_exists(directory))
        owner = _read(directory / "binding.json").get("owner")
        _require(isinstance(owner, str) and bool(_HEX.fullmatch(owner)))
        return owner

    def _authorized_key(self, ref: Locator) -> str:
        owner = self._owner(self._path(ref).parent.parent)
        _require(owner == self.policy.owner() and self.policy.authorize(ref) is True and owner == self.policy.owner())
        return self._key(owner, ref.app_id)

    @staticmethod
    def _match(request: dict, key: str, ref: Locator) -> _Operation | None:
        _require(request.get("turn_id") == ref.turn_id and bool(_HEX.fullmatch(request.get("fingerprint", ""))))
        _require(bool(_HEX.fullmatch(request.get("tabs_fingerprint", ""))))
        for item in _operations(request):
            if item.operation_id == ref.operation_id or item.tab_id == ref.tab_id:
                _require((item.operation_id, item.tab_id, item.app_id, item.scope_key)
                         == (ref.operation_id, ref.tab_id, ref.app_id, key))
                return item
        return None

    def initialize(self) -> None:
        """Explicit one-time migration. Never rebuild a lost index at startup."""
        with claim_desktop(self.root), _storage():
            _require(not _managed(self.root))
            self._audit({}, initial=True)
            _write(self.root / _MARKER, {"schema": 1, "domain_digest": self._domain_digest})
            self._save_entries({})
            self._ready = True

    def _audit(self, entries: dict[str, Locator], *, initial: bool = False) -> None:
        for directory in self.root.iterdir():
            if directory.name.startswith(".") or not directory.is_dir():
                continue
            for path, request in _requests(directory):
                if "reload_operations" not in request:
                    continue
                _require(not initial)
                owner = self._owner(directory)
                for item in _operations(request):
                    _require(self._key(owner, item.app_id) == item.scope_key)
                    _require(item.reviewer is None or item.reviewer == owner)
                    if item.state == "pending":
                        ref = entries.get(item.scope_key)
                        _require(ref is not None and path == self._path(ref))
                        _require(self._match(request, item.scope_key, ref) == item)

    def recover(self) -> None:
        """Exclusive startup reconciliation. No recovered record grants permission to send."""
        with claim_desktop(self.root), _storage():
            self._ready = False
            self._issued.clear()
            entries = self._entries()
            self._audit(entries)
            for key, ref in list(entries.items()):
                path = self._path(ref)
                _require(self._key(self._owner(path.parent.parent), ref.app_id) == key)
                item = self._match(read_request(path), key, ref)
                if item is None:
                    with update_request(path, ref.turn_id) as request:
                        self._append(request, key, ref, "registration_interrupted")
                elif item.state != "pending":
                    del entries[key]
            if entries != self._entries():
                self._save_entries(entries)
            else:
                self._known = entries
            self._ready = True

    def check(self, owner: str, apps: set[str]) -> None:
        _require(bool(apps) and self.available(owner, apps) == apps)

    def available(self, owner: str, apps: set[str]) -> set[str]:
        """Exclude unrelated pending tabs from discovery without blocking the active domain."""
        with _storage():
            _require(self._ready and owner == self.policy.owner())
            entries = self._entries()
            return {app for app in apps if app in self._domains and self._key(owner, app) not in entries}

    def replay_pending(self, path: Path, request: dict) -> bool:
        if any(item.state == "pending" for item in _operations(request)):
            return True
        with _storage():
            return any(self._path(ref) == path for ref in self._entries().values())

    def pending_reference(self, owner: str, app: str, request_path: Path | None = None) -> Locator | None:
        """Return a candidate for history reauthorization, never a public locator."""
        with _storage():
            entries = self._entries()
            if request_path is None:
                ref = entries.get(self._key(owner, app))
            else:
                ref = next((item for item in entries.values() if self._path(item) == request_path), None)
            if ref is None:
                return None
            key = self._authorized_key(ref)
            _require(self._ready and self.policy.owner() == owner and entries.get(key) == ref)
            item = self._match(read_request(self._path(ref)), key, ref)
            return ref if item and item.state == "pending" else None

    @staticmethod
    def _append(request: dict, key: str, ref: Locator, reason: str) -> None:
        request.setdefault("reload_operations", []).append({
            "scope_key": key, "operation_id": ref.operation_id, "tab_id": ref.tab_id, "app_id": ref.app_id,
            "state": "pending", "reason": reason,
        })
        _operations(request)

    def _registration(self, request: dict, key: str, ref: Locator) -> dict[str, Locator]:
        entries = self._entries()
        _require(self._ready and key not in entries and all(r.operation_id != ref.operation_id for r in entries.values()))
        _require(not any(item.state == "pending" for item in _operations(request)))
        _require(not any(self._path(item) == self._path(ref) for item in entries.values()))
        _require(self._match(request, key, ref) is None)
        self._append(request, key, ref, "registered")
        entries[key] = ref
        _serialize(request)
        _serialize(_index_data(entries))
        return entries

    def preflight(self, ref: Locator, owner: str) -> None:
        """Try both encodings on private copies. Only register can issue an operation."""
        with _storage(), _JOURNAL:
            _require(owner == self.policy.owner())
            key = self._authorized_key(ref)
            request = read_request(self._path(ref))
            self._registration(request, key, ref)

    def register(self, ref: Locator) -> None:
        with _storage():
            key = self._authorized_key(ref)
        with update_request(self._path(ref), ref.turn_id) as request:
            entries = self._registration(request, key, ref)
            self._save_entries(entries)
        with _storage():
            _require(self._authorized_key(ref) == key)
            self._issued[key] = ref

    def finish(self, ref: Locator, outcome: str) -> None:
        """Only the trusted receipt consumer may finalize after release and reauthorization."""
        reasons = {"completed": "verified", "blocked": "request_blocked", "skipped": "not_dispatched"}
        _require(outcome in reasons)
        self._settle(ref, outcome, reasons[outcome])

    def check_delivery(self, ref: Locator) -> None:
        """Recheck durable completion and current authority under the turn lease."""
        with _storage():
            key = self._authorized_key(ref)
            item = self._match(read_request(self._path(ref)), key, ref)
            _require(item is not None and item.state == "completed" and item.reason == "verified")
            _require(self._ready and key not in self._entries() and self._authorized_key(ref) == key)

    def cancelled_before_send(self, ref: Locator) -> None:
        """Only after the sender has stopped and the matching host confirmed revocation."""
        self._settle(ref, "skipped", "cancelled_before_send")

    def _settle(self, ref: Locator, state: str, reason: str) -> None:
        with _storage():
            key = self._authorized_key(ref)
            owner = self._owner(self._path(ref).parent.parent)
            _require(self._key(owner, ref.app_id) == key)
        with update_request(self._path(ref), ref.turn_id) as request:
            entries = self._entries()
            _require(self._ready and entries.get(key) == ref)
            item = self._match(request, key, ref)
            _require(item is not None and item.state == "pending")
            _require(state == "reviewed" or self._issued.get(key) == ref)
            self._issued.pop(key, None)
            for raw in request["reload_operations"]:
                if raw["operation_id"] == ref.operation_id:
                    raw.update(state=state, reason=reason)
                    if state == "reviewed":
                        raw.update(reviewed_at=time.time_ns() // 1_000_000, reviewer=owner)
        self._remove(key, ref)

    def _remove(self, key: str, ref: Locator) -> None:
        # Re-read under the same desktop lease. Do not delete a replacement.
        with _JOURNAL, _storage():
            entries = self._entries()
            _require(entries.get(key) == ref)
            del entries[key]
            self._save_entries(entries)

    def inspect(
        self, session_id: str, turn_id: str, operation_id: str, *, review: bool,
    ) -> dict:
        """Resolve only the original session. A review does not produce a successful turn."""
        with claim_execution(session_id, base_dir=self.root), _storage():
            directory = self.root / session_id
            _require(self._ready and self._owner(directory) == self.policy.owner())
            entries = self._entries()
            matches = []
            for path, request in _requests(directory):
                if request.get("turn_id") != turn_id:
                    continue
                for item in _operations(request):
                    if item.operation_id == operation_id:
                        ref = Locator(
                            wb_session_id=session_id, request_stem=path.stem, turn_id=turn_id,
                            operation_id=operation_id, tab_id=item.tab_id, app_id=item.app_id,
                        )
                        _require(self._authorized_key(ref) == item.scope_key)
                        _require(self._match(request, item.scope_key, ref) == item)
                        matches.append((ref, item))
            _require(len(matches) == 1)
            ref, item = matches[0]
            state = item.state
            can_review = False
            if state == "pending":
                _require(entries.get(item.scope_key) == ref)
                try:
                    can_review = self.policy.stopped(ref) is True
                except Exception:
                    # Failure of the independent verifier never grants clearance.
                    can_review = False
                if review:
                    _require(can_review)
                    self._settle(ref, "reviewed", "checked_no_issue")
                    state = "reviewed"
                    can_review = False
            elif review:
                _require(state == "reviewed" and item.reviewer == self.policy.owner())
                if entries.get(item.scope_key) == ref:
                    self._remove(item.scope_key, ref)
            self._authorized_key(ref)
            return {
                "app_id": ref.app_id, "tab_id": ref.tab_id, "state": state, "can_review": can_review,
                "detail_key": "workbenchRuntime.outcomeUnverified",
            }
