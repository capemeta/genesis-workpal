"""HTTP router for /api/genesis/office/* integrated with app_web.py.

Thin transport adapter delegating all business logic to OfficeCollaborationService
and OOXML differential patching to xlsx_package.py.
"""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import ParseResult, parse_qs, unquote, urlparse

from jiuwenswarm.genesis_office.ai_bridge import (
    propose_docx_changes,
    propose_pptx_changes,
    propose_xlsx_changes,
    read_authorized_docx_paragraphs,
    read_authorized_pptx_slides,
    read_authorized_xlsx_range,
    verify_applied_proposal,
)
from jiuwenswarm.genesis_office.contract import (
    OfficeContractError,
    OfficeProblem,
    canonical_json_bytes,
    compute_content_digest,
    validate_change_batch_domain,
)
from jiuwenswarm.genesis_office.docx_package import (
    compare_docx_versions,
    hydrate_docx_document,
    inspect_docx_package,
    patch_docx_bytes,
)
from jiuwenswarm.genesis_office.feature_flags import get_office_feature_flags, is_office_flag_enabled
from jiuwenswarm.genesis_office.pdf_package import (
    DEFAULT_RENDER_SCALE,
    extract_pdf_page_text_spans,
    extract_pdf_region,
    inspect_pdf_document,
    render_pdf_page_png,
    search_pdf_document,
)
from jiuwenswarm.genesis_office.pptx_package import (
    compare_pptx_versions,
    hydrate_pptx_presentation,
    inspect_pptx_package,
    patch_pptx_bytes,
)
from jiuwenswarm.genesis_office.service import (
    LocalFilesystemStorageAdapter,
    OfficeCollaborationService,
)
from jiuwenswarm.genesis_office.telemetry import get_office_telemetry
from jiuwenswarm.genesis_office.templates import (
    create_blank_office_file,
    normalize_template_format,
)
from jiuwenswarm.genesis_office.workbook_model import (
    compare_hydrated_workbooks,
    hydrate_xlsx_workbook,
)
from jiuwenswarm.genesis_office.xlsx_package import inspect_xlsx_package, patch_xlsx_bytes

logger = logging.getLogger(__name__)

GENESIS_OFFICE_PREFIX = "/api/genesis/office"
_MAX_JSON_BODY_BYTES = 20 * 1024 * 1024  # Allow base64-encoded workbooks up to ~14 MiB

_SERVICE_LOCK = threading.RLock()
_SERVICES_BY_ROOT: dict[Path, OfficeCollaborationService] = {}


def get_registered_office_services() -> list[OfficeCollaborationService]:
    """Return active in-process OfficeCollaborationService instances for trusted internal tools."""
    with _SERVICE_LOCK:
        return list(_SERVICES_BY_ROOT.values())


def _safe_binding_filename(association_id: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in {"-", "_"}) else "_" for ch in association_id.strip())
    return (cleaned or "chat_default")[:96] + ".json"


def _resolve_handler_api_base(handler: Any) -> str:
    server = getattr(handler, "server", None)
    server_address = getattr(server, "server_address", None)
    if isinstance(server_address, tuple) and len(server_address) >= 2:
        bind_host, port = server_address[0], server_address[1]
        safe_host = "127.0.0.1" if bind_host in {"", "0.0.0.0", "::"} else str(bind_host)
        return f"http://{safe_host}:{port}"
    headers = getattr(handler, "headers", None)
    host = ""
    if headers is not None:
        host = str(headers.get("Host") or "").strip()
    if host:
        if host.startswith(("http://", "https://")):
            return host.rstrip("/")
        return f"http://{host}"
    return "http://127.0.0.1:19199"


def _resolve_active_bindings_dir(project_root: Path) -> Path:
    try:
        from jiuwenswarm.common.paths import get_workspace_root_dir

        return Path(get_workspace_root_dir()) / ".office_collab" / "active_bindings"
    except Exception:
        return project_root / ".office_collab" / "active_bindings"


def _content_type_for_format(doc_format: str) -> str:
    if doc_format == "docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if doc_format == "pptx":
        return "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    if doc_format == "pdf":
        return "application/pdf"
    return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _write_active_binding_pointer(
    project_root: Path,
    *,
    association_id: str,
    principal_id: str,
    edit_session_id: str,
    document_id: str,
    api_base: str,
    doc_format: str = "xlsx",
) -> None:
    """Persist lightweight loopback endpoint pointer for cross-process AgentServer discovery."""
    base_dir = _resolve_active_bindings_dir(project_root)
    try:
        base_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "associationId": association_id,
                "principalId": principal_id,
                "editSessionId": edit_session_id,
                "documentId": document_id,
                "format": doc_format,
                "apiBase": api_base,
            },
            ensure_ascii=False,
        )
        target = base_dir / _safe_binding_filename(association_id)
        tmp = base_dir / f".{target.name}.tmp"
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(target)
    except Exception:
        logger.debug("Failed to persist active binding pointer for %s", association_id, exc_info=True)


def _ai_collab_pref_path(project_root: Path, association_id: str) -> Path:
    base_dir = _resolve_active_bindings_dir(project_root)
    return base_dir / f"ai_collab_{_safe_binding_filename(association_id)}"


def read_ai_collab_preference(project_root: Path, association_id: str) -> bool:
    """Read per-session (or global fallback) AI office collaboration toggle; defaults to True."""
    for candidate in (
        _ai_collab_pref_path(project_root, association_id),
        _ai_collab_pref_path(project_root, "__global__"),
    ):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("enabled"), bool):
                    return bool(data["enabled"])
            except Exception:
                continue
    return True


def write_ai_collab_preference(project_root: Path, association_id: str, enabled: bool) -> None:
    """Persist per-session and global AI office collaboration toggle for cross-process AgentServer."""
    base_dir = _resolve_active_bindings_dir(project_root)
    try:
        base_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"associationId": association_id, "enabled": bool(enabled)}, ensure_ascii=False)
        for target in (
            _ai_collab_pref_path(project_root, association_id),
            _ai_collab_pref_path(project_root, "__global__"),
        ):
            tmp = base_dir / f".{target.name}.tmp"
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(target)
    except Exception:
        logger.debug("Failed to persist AI collab preference for %s", association_id, exc_info=True)


def _clear_active_binding_pointer(project_root: Path, association_id: str) -> None:
    base_dir = _resolve_active_bindings_dir(project_root)
    try:
        (base_dir / _safe_binding_filename(association_id)).unlink(missing_ok=True)
    except Exception:
        pass

_ERROR_HTTP_STATUS: dict[str, int] = {
    "STALE_REVISION": 409,
    "STALE_BINDING": 409,
    "OPERATION_MISMATCH": 409,
    "SOURCE_CHANGED": 412,
    "NOT_ALLOWED": 403,
    "UNSUPPORTED": 422,
    "LIMIT_EXCEEDED": 413,
    "APPROVAL_EXPIRED": 410,
    "UPGRADE_REQUIRED": 426,
    "FILE_BUSY": 423,
    "EDITOR_GONE": 410,
    "EXPORT_FAILED": 500,
    "UNKNOWN_OUTCOME": 409,
    "INVALID_REQUEST": 400,
}


def _is_same_origin(handler: Any) -> bool:
    """Reject cross-site mutating requests while permitting local Vite dev proxy."""
    fetch_site = (handler.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if fetch_site and fetch_site not in {"same-origin", "same-site", "none"}:
        return False
    origin = (handler.headers.get("Origin") or "").strip()
    host = (handler.headers.get("Host") or "").strip().lower()
    if origin and host:
        parsed_origin = urlparse(origin)
        origin_host = (parsed_origin.netloc or "").strip().lower()
        if origin_host and origin_host != host:
            local_hosts = {"localhost", "127.0.0.1", "[::1]"}
            origin_hostname = (parsed_origin.hostname or "").lower()
            req_hostname = host.split(":", 1)[0].lower()
            if not (origin_hostname in local_hosts and req_hostname in local_hosts):
                return False
    return True


def _resolve_principal_id(handler: Any) -> str:
    """Resolve authenticated principal id from request context or local default."""
    for header_name in ("X-WorkPal-Principal", "X-Authenticated-User", "X-User-Id"):
        val = (handler.headers.get(header_name) or "").strip()
        if val:
            return val
    return "local_user"


def _resolve_default_workspace_root(handler: Any) -> tuple[Path, bool]:
    """Return (workspace_root, is_explicit_handler_root)."""
    explicit = getattr(handler, "project_root", None)
    if explicit is not None:
        return Path(explicit).expanduser().resolve(), True
    try:
        from jiuwenswarm.common.paths import get_user_workspace_dir

        return get_user_workspace_dir().expanduser().resolve(), False
    except Exception:
        return Path.cwd().resolve(), False


def _get_service_for_root(project_root: Path, *, is_explicit_root: bool = True) -> OfficeCollaborationService:
    """Return a cached OfficeCollaborationService scoped to a workspace root."""
    resolved_root = project_root.expanduser().resolve()
    with _SERVICE_LOCK:
        service = _SERVICES_BY_ROOT.get(resolved_root)
        if service is None:
            if is_explicit_root:
                snapshot_dir = resolved_root / ".workpal_office_snapshots"
            else:
                try:
                    from jiuwenswarm.common.paths import get_profile_data_dir

                    snapshot_dir = get_profile_data_dir().expanduser().resolve() / ".office_snapshots"
                except Exception:
                    snapshot_dir = resolved_root / ".workpal_office_snapshots"
            adapter = _MultiRootOfficeStorageAdapter(resolved_root, snapshot_dir)
            service = OfficeCollaborationService(storage=adapter)
            _SERVICES_BY_ROOT[resolved_root] = service
        return service


def reset_office_services_for_testing() -> None:
    """Clear cached service instances (test isolation helper)."""
    with _SERVICE_LOCK:
        _SERVICES_BY_ROOT.clear()


class _MultiRootOfficeStorageAdapter(LocalFilesystemStorageAdapter):
    """Maps workspace, library, and verified artifact domains with strict containment."""

    def __init__(self, workspace_root: Path, snapshot_dir: Path) -> None:
        self._workspace_root = workspace_root.resolve()
        self._verified_artifacts: dict[str, Path] = {}
        super().__init__(root_dir=workspace_root, snapshot_dir=snapshot_dir)

    def register_verified_artifact(self, locator: str, resolved_path: Path) -> None:
        """Record an already-validated artifact file path under the artifact domain."""
        self._verified_artifacts[locator] = resolved_path.resolve()

    def _library_root(self) -> Path:
        from jiuwenswarm.genesis_library.storage import get_library_root

        return get_library_root().expanduser().resolve()

    def _resolve_doc_path(self, storage_domain: str, locator: str) -> Path:
        if "\x00" in locator or not locator.strip():
            raise OfficeContractError(
                "Invalid document locator",
                OfficeProblem(
                    code="INVALID_REQUEST",
                    detail_key="office.error.invalidPath",
                    retryable=False,
                ),
            )

        if storage_domain == "workspace":
            base_root = self._workspace_root
            candidate = (base_root / locator).resolve()
            try:
                candidate.relative_to(base_root)
            except ValueError as exc:
                raise OfficeContractError(
                    "Document path escapes workspace root",
                    OfficeProblem(
                        code="NOT_ALLOWED",
                        detail_key="office.error.pathOutOfBounds",
                        retryable=False,
                    ),
                ) from exc
            return candidate

        if storage_domain == "library":
            base_root = self._library_root()
            candidate = (base_root / locator).resolve()
            try:
                candidate.relative_to(base_root)
            except ValueError as exc:
                raise OfficeContractError(
                    "Document path escapes library root",
                    OfficeProblem(
                        code="NOT_ALLOWED",
                        detail_key="office.error.pathOutOfBounds",
                        retryable=False,
                    ),
                ) from exc
            return candidate

        if storage_domain == "artifact":
            if locator in self._verified_artifacts:
                return self._verified_artifacts[locator]
            # Support sibling copy locators created under a verified artifact's parent directory.
            locator_path = Path(locator)
            parent_str = locator_path.parent.as_posix()
            for known_loc, known_abs in self._verified_artifacts.items():
                if Path(known_loc).parent.as_posix() == parent_str:
                    sibling = (known_abs.parent / locator_path.name).resolve()
                    try:
                        sibling.relative_to(known_abs.parent)
                    except ValueError:
                        break
                    self._verified_artifacts[locator] = sibling
                    return sibling
            raise OfficeContractError(
                "Unverified artifact locator",
                OfficeProblem(
                    code="NOT_ALLOWED",
                    detail_key="office.error.pathOutOfBounds",
                    retryable=False,
                ),
            )

        raise OfficeContractError(
            f"Unsupported storage domain: {storage_domain!r}",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidStorageDomain",
                retryable=False,
            ),
        )


def _resolve_document_target(
    *,
    handler: Any,
    project_root: Path,
    raw_path: str,
    source: str,
    adapter: _MultiRootOfficeStorageAdapter,
) -> tuple[str, str]:
    """Resolve (storage_domain, locator) across workspace, library, and verified artifacts."""
    if not raw_path or "\x00" in raw_path:
        raise OfficeContractError(
            "Missing or invalid document path",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidPath",
                retryable=False,
            ),
        )

    normalized_source = (source or "workspace").strip().lower()
    if normalized_source not in {"workspace", "library", "artifact"}:
        raise OfficeContractError(
            f"Unsupported document source: {normalized_source!r}",
            OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.invalidStorageDomain",
                retryable=False,
            ),
        )

    # 1. Explicit Library source (~/.jiuwenswarm/library/<rel_path>)
    if normalized_source == "library":
        try:
            from jiuwenswarm.genesis_library.storage import LibraryError, get_library_root, resolve_library_path

            lib_root = get_library_root().expanduser().resolve()
            target, rel_norm = resolve_library_path(raw_path, lib_root)
            if not rel_norm or not target.is_file():
                raise OfficeContractError(
                    "Library file not found",
                    OfficeProblem(
                        code="INVALID_REQUEST",
                        detail_key="office.error.documentNotFound",
                        retryable=False,
                    ),
                )
            return "library", rel_norm
        except OfficeContractError:
            raise
        except LibraryError as exc:
            code = "INVALID_REQUEST" if exc.status == 404 else "NOT_ALLOWED"
            detail_key = "office.error.documentNotFound" if exc.status == 404 else "office.error.pathOutOfBounds"
            raise OfficeContractError(str(exc), OfficeProblem(code=code, detail_key=detail_key, retryable=False)) from exc

    # 2. Check workspace root containment (including WorkPal `agent/...` -> `profile/agent/...` alias)
    root = project_root.expanduser().resolve()
    raw_posix = raw_path.replace("\\", "/")
    candidate_paths: list[Path] = []
    p_raw = Path(raw_path).expanduser()
    if p_raw.is_absolute():
        candidate_paths.append(p_raw.resolve())
    else:
        if raw_posix.startswith("agent/"):
            candidate_paths.append((root / "profile" / raw_posix).resolve())
        candidate_paths.append((root / p_raw).resolve())

    for resolved in candidate_paths:
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            continue
        if resolved.is_file():
            return "workspace", rel.as_posix()

    # If relative path is inside workspace root (even if missing), return workspace so caller sees documentNotFound
    if not p_raw.is_absolute():
        primary = (root / p_raw).resolve()
        try:
            rel = primary.relative_to(root)
            return "workspace", rel.as_posix()
        except ValueError as exc:
            raise OfficeContractError(
                "Document path is outside the active workspace",
                OfficeProblem(
                    code="NOT_ALLOWED",
                    detail_key="office.error.pathOutOfBounds",
                    retryable=False,
                ),
            ) from exc

    # 3. Absolute path outside workspace_root: check Library root or verified WorkPal artifact roots
    resolved_abs = p_raw.resolve()
    try:
        from jiuwenswarm.genesis_library.storage import (
            LibraryError,
            get_library_root,
            resolve_readable_file,
        )

        lib_root = get_library_root().expanduser().resolve()
        try:
            rel_lib = resolved_abs.relative_to(lib_root)
            if resolved_abs.is_file():
                return "library", rel_lib.as_posix()
        except ValueError:
            pass

        allow_pred = getattr(handler, "_is_path_allowed_for_preview", None)
        verified = resolve_readable_file("artifact", str(resolved_abs), allow_path_predicate=allow_pred)
        locator = verified.as_posix()
        adapter.register_verified_artifact(locator, verified)
        return "artifact", locator
    except LibraryError as exc:
        code = "INVALID_REQUEST" if exc.status == 404 else "NOT_ALLOWED"
        detail_key = "office.error.documentNotFound" if exc.status == 404 else "office.error.pathOutOfBounds"
        raise OfficeContractError(str(exc), OfficeProblem(code=code, detail_key=detail_key, retryable=False)) from exc
    except Exception as exc:
        raise OfficeContractError(
            "Document path is outside allowed WorkPal directories",
            OfficeProblem(
                code="NOT_ALLOWED",
                detail_key="office.error.pathOutOfBounds",
                retryable=False,
            ),
        ) from exc


def _write_json(
    handler: Any,
    status: int,
    payload: dict[str, Any],
    extra_headers: dict[str, str] | None = None,
) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    if extra_headers:
        for key, value in extra_headers.items():
            handler.send_header(key, value)
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if getattr(handler, "command", "GET") != "HEAD":
        handler.wfile.write(data)


def _write_bytes(
    handler: Any,
    status: int,
    content_type: str,
    data: bytes,
    extra_headers: dict[str, str] | None = None,
) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Cache-Control", "no-store")
    if extra_headers:
        for key, value in extra_headers.items():
            handler.send_header(key, value)
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if getattr(handler, "command", "GET") != "HEAD":
        handler.wfile.write(data)


def _read_json_body(handler: Any) -> dict[str, Any]:
    raw_len = handler.headers.get("Content-Length", "0")
    try:
        length = int(raw_len)
    except ValueError as exc:
        raise OfficeContractError(
            "Invalid Content-Length header",
            OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
        ) from exc
    if length < 0 or length > _MAX_JSON_BODY_BYTES:
        raise OfficeContractError(
            "Request body exceeds maximum allowed bytes",
            OfficeProblem(
                code="LIMIT_EXCEEDED",
                detail_key="office.error.payloadTooLarge",
                retryable=False,
                detail_params={"limit": _MAX_JSON_BODY_BYTES, "unit": "bytes"},
            ),
        )
    if length == 0:
        return {}
    raw = handler.rfile.read(length)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise OfficeContractError(
            "Request body is not valid JSON",
            OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidJson", retryable=False),
        ) from exc
    if not isinstance(parsed, dict):
        raise OfficeContractError(
            "Request body must be a JSON object",
            OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidJson", retryable=False),
        )
    return parsed


def _write_contract_error(handler: Any, exc: OfficeContractError) -> None:
    status = _ERROR_HTTP_STATUS.get(exc.problem.code, 400)
    outcome = "conflict" if exc.problem.code in {"SOURCE_CHANGED", "STALE_REVISION", "STALE_BINDING"} else "error"
    get_office_telemetry().record(
        event="conflict" if outcome == "conflict" else "error",
        outcome=outcome,
        error_code=exc.problem.code,
        reason_code=exc.problem.detail_key,
    )
    _write_json(handler, status, {"error": exc.problem.to_dict()})


def dispatch_genesis_office_request(handler: Any, parsed: ParseResult) -> bool:
    """Dispatch /api/genesis/office/* routes. Returns True if handled."""
    path = parsed.path
    if not path.startswith(GENESIS_OFFICE_PREFIX):
        return False

    method = str(getattr(handler, "command", "GET")).upper()
    if method in {"POST", "PUT", "PATCH", "DELETE"} and not _is_same_origin(handler):
        _write_json(
            handler,
            403,
            {
                "error": OfficeProblem(
                    code="NOT_ALLOWED",
                    detail_key="office.error.forbiddenOrigin",
                    retryable=False,
                ).to_dict(),
            },
        )
        return True

    subpath = path[len(GENESIS_OFFICE_PREFIX) :].rstrip("/")
    segments = [unquote(seg) for seg in subpath.split("/") if seg]
    project_root, is_explicit_root = _resolve_default_workspace_root(handler)
    principal_id = _resolve_principal_id(handler)
    service = _get_service_for_root(project_root, is_explicit_root=is_explicit_root)

    try:
        with _SERVICE_LOCK:
            return _route_office_request(handler, method, segments, parsed, project_root, principal_id, service)
    except OfficeContractError as exc:
        _write_contract_error(handler, exc)
        return True
    except Exception:
        logger.exception("Unhandled error in genesis_office router for %s %s", method, path)
        _write_json(
            handler,
            500,
            {
                "error": OfficeProblem(
                    code="EXPORT_FAILED",
                    detail_key="office.error.internalError",
                    retryable=True,
                ).to_dict(),
            },
        )
        return True


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_range_list(ranges: Any) -> list[dict[str, int | str]]:
    """Validate optional readRanges/writeRanges arrays before applying scope grants."""
    if ranges is None:
        return []
    if not isinstance(ranges, list):
        raise OfficeContractError(
            "Authorized ranges must be a list",
            OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRange", retryable=False),
        )
    validated: list[dict[str, int | str]] = []
    for item in ranges:
        if not isinstance(item, dict):
            raise OfficeContractError(
                "Range item must be an object",
                OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRange", retryable=False),
            )
        sheet_id = item.get("sheetId")
        rs, re_, cs, ce = item.get("rowStart"), item.get("rowEnd"), item.get("colStart"), item.get("colEnd")
        if (
            not isinstance(sheet_id, str)
            or not sheet_id
            or not all(_is_strict_int(v) for v in (rs, re_, cs, ce))
            or rs < 0
            or cs < 0
            or rs >= re_
            or cs >= ce
        ):
            raise OfficeContractError(
                "Invalid range coordinates",
                OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRange", retryable=False),
            )
        validated.append(
            {
                "sheetId": sheet_id,
                "rowStart": rs,
                "rowEnd": re_,
                "colStart": cs,
                "colEnd": ce,
            }
        )
    return validated


def _route_office_request(
    handler: Any,
    method: str,
    segments: list[str],
    parsed: ParseResult,
    project_root: Path,
    principal_id: str,
    service: OfficeCollaborationService,
) -> bool:
    # GET /api/genesis/office/flags -> rollout feature flags (§9)
    if segments == ["flags"] and method in {"GET", "HEAD"}:
        _write_json(handler, 200, {"flags": get_office_feature_flags()})
        return True

    # POST /api/genesis/office/telemetry & GET /api/genesis/office/metrics -> sanitized observability (§10)
    if segments == ["telemetry"] and method == "POST":
        body = _read_json_body(handler)
        recorded = get_office_telemetry().record_client_payload(body)
        _write_json(handler, 200, {"recorded": recorded})
        return True

    if segments == ["metrics"] and method in {"GET", "HEAD"}:
        qs = parse_qs(parsed.query)
        include_recent = (qs.get("includeRecent") or ["0"])[0].strip().lower() in {"1", "true", "yes"}
        payload: dict[str, Any] = {"metrics": get_office_telemetry().summary()}
        if include_recent:
            payload["recent"] = get_office_telemetry().recent_events(limit=50)
        _write_json(handler, 200, payload)
        return True

    # POST /api/genesis/office/create -> create blank clean .xlsx / .docx / .pptx document (§9)
    if segments == ["create"] and method == "POST":
        t_start = time.perf_counter()
        flags = get_office_feature_flags()
        body = _read_json_body(handler)
        doc_format = normalize_template_format(str(body.get("format") or ""))
        flag_map = {"xlsx": "office.sheet", "docx": "office.word", "pptx": "office.slides"}
        if not flags.get("office.editor", True) or not flags.get(flag_map[doc_format], True):
            raise OfficeContractError(
                f"Creating {doc_format} documents is disabled by feature flag",
                OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.featureDisabled", retryable=False),
            )
        source = str(body.get("source") or "library").strip().lower()
        if source not in {"library", "workspace"}:
            raise OfficeContractError(
                f"Unsupported target source for blank creation: {source!r}",
                OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidStorageDomain", retryable=False),
            )
        rel_folder = str(body.get("folder") or "").strip()
        raw_name = body.get("name")
        title = str(body.get("title") or "").strip()
        if source == "library":
            from jiuwenswarm.genesis_library.storage import get_library_root

            target_root = get_library_root().expanduser().resolve()
        else:
            target_root = project_root.expanduser().resolve()

        created = create_blank_office_file(
            base_root=target_root,
            rel_folder=rel_folder,
            raw_name=str(raw_name) if isinstance(raw_name, str) else None,
            doc_format=doc_format,
            title=title,
        )
        created["source"] = source
        get_office_telemetry().record(
            event="create_blank",
            doc_format=doc_format,
            duration_ms=(time.perf_counter() - t_start) * 1000.0,
            byte_size=int(created["size"]),
            outcome="ok",
        )
        _write_json(handler, 200, {"created": created})
        return True

    # GET / PUT /api/genesis/office/ai-collab -> user-controlled AI Office tool injection toggle
    if segments == ["ai-collab"]:
        if method in {"GET", "HEAD"}:
            qs = parse_qs(parsed.query)
            association_id = (qs.get("associationId") or ["__global__"])[0].strip() or "__global__"
            enabled = read_ai_collab_preference(project_root, association_id)
            active = (
                service.get_active_binding(association_id=association_id, principal_id=principal_id)
                if association_id != "__global__"
                else None
            )
            _write_json(
                handler,
                200,
                {
                    "enabled": enabled,
                    "associationId": association_id,
                    "active": {
                        "fileName": active.get("fileName"),
                        "format": active.get("format"),
                        "editSessionId": active.get("binding", {}).get("editSessionId"),
                    }
                    if isinstance(active, dict)
                    else None,
                },
            )
            return True
        if method == "PUT":
            body = _read_json_body(handler)
            association_id = str(body.get("associationId") or "__global__").strip() or "__global__"
            enabled = bool(body.get("enabled", True))
            write_ai_collab_preference(project_root, association_id, enabled)
            _write_json(handler, 200, {"enabled": enabled, "associationId": association_id})
            return True

    # GET /api/genesis/office/active-binding?associationId=... -> active bound document for Agent tools (§6.1)
    if segments == ["active-binding"] and method in {"GET", "HEAD"}:
        qs = parse_qs(parsed.query)
        association_id = (qs.get("associationId") or [""])[0].strip()
        if not association_id:
            _write_json(handler, 200, {"active": None})
            return True
        active = service.get_active_binding(association_id=association_id, principal_id=principal_id)
        _write_json(handler, 200, {"active": active})
        return True

    # GET /api/genesis/office/raw?path=...&source=... -> stream live on-disk .xlsx / .docx bytes
    if segments == ["raw"] and method in {"GET", "HEAD"}:
        qs = parse_qs(parsed.query)
        raw_path = (qs.get("path") or [""])[0].strip()
        raw_source = (qs.get("source") or ["workspace"])[0].strip()
        adapter = service._storage
        assert isinstance(adapter, _MultiRootOfficeStorageAdapter)
        storage_domain, locator = _resolve_document_target(
            handler=handler,
            project_root=project_root,
            raw_path=raw_path,
            source=raw_source,
            adapter=adapter,
        )
        lower_loc = locator.lower()
        if lower_loc.endswith(".xlsx"):
            fmt = "xlsx"
        elif lower_loc.endswith(".docx"):
            fmt = "docx"
        elif lower_loc.endswith(".pptx"):
            fmt = "pptx"
        elif lower_loc.endswith(".pdf"):
            fmt = "pdf"
        else:
            raise OfficeContractError(
                "Only .xlsx, .docx, .pptx, and .pdf documents are supported by live office raw preview",
                OfficeProblem(code="UNSUPPORTED", detail_key="office.error.unsupportedFormat", retryable=False),
            )
        raw_bytes = service._storage.read_bytes(storage_domain, locator)
        _write_bytes(handler, 200, _content_type_for_format(fmt), raw_bytes)
        return True

    # POST /api/genesis/office/sessions -> open & bind spreadsheet (.xlsx), Word (.docx), PPT (.pptx), or PDF (.pdf study) session
    if segments == ["sessions"] and method == "POST":
        t_open = time.perf_counter()
        flags = get_office_feature_flags()
        body = _read_json_body(handler)
        raw_path = str(body.get("path") or "").strip()
        raw_source = str(body.get("source") or "workspace").strip()
        adapter = service._storage
        assert isinstance(adapter, _MultiRootOfficeStorageAdapter)
        storage_domain, locator = _resolve_document_target(
            handler=handler,
            project_root=project_root,
            raw_path=raw_path,
            source=raw_source,
            adapter=adapter,
        )
        lower_loc = locator.lower()
        if lower_loc.endswith(".pdf"):
            doc_format = "pdf"
            if not flags.get("office.pdfStudy", True):
                raise OfficeContractError(
                    "PDF study mode is currently disabled by feature flag",
                    OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.featureDisabled", retryable=False),
                )
        elif lower_loc.endswith(".xlsx"):
            doc_format = "xlsx"
            if not flags.get("office.editor", True) or not flags.get("office.sheet", True):
                raise OfficeContractError(
                    "Online spreadsheet editing is currently disabled by feature flag",
                    OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.featureDisabled", retryable=False),
                )
        elif lower_loc.endswith(".docx"):
            doc_format = "docx"
            if not flags.get("office.editor", True) or not flags.get("office.word", True):
                raise OfficeContractError(
                    "Online Word editing is currently disabled by feature flag",
                    OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.featureDisabled", retryable=False),
                )
        elif lower_loc.endswith(".pptx"):
            doc_format = "pptx"
            if not flags.get("office.editor", True) or not flags.get("office.slides", True):
                raise OfficeContractError(
                    "Online PowerPoint editing is currently disabled by feature flag",
                    OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.featureDisabled", retryable=False),
                )
        else:
            raise OfficeContractError(
                "Only .xlsx, .docx, .pptx, and .pdf documents are supported",
                OfficeProblem(code="UNSUPPORTED", detail_key="office.error.unsupportedFormat", retryable=False),
            )

        raw_bytes = service._storage.read_bytes(storage_domain, locator)
        ai_edit_enabled = bool(flags.get("office.aiEdit", True))
        association_id = str(body.get("associationId") or "chat_default")

        if doc_format == "xlsx":
            report = inspect_xlsx_package(raw_bytes)
            hydrated = hydrate_xlsx_workbook(raw_bytes)
            allowed_scopes = (
                (["read", "propose", "apply", "save", "save_copy", "undo"] if ai_edit_enabled else ["read", "save", "save_copy", "undo"])
                if report.editable
                else ["read", "save_copy"]
            )
            allowed_actions = ["xlsx.set_values", "xlsx.set_formula"] if (report.editable and ai_edit_enabled) else []
            req_scopes = body.get("scopes")
            scopes = [s for s in req_scopes if s in allowed_scopes] if isinstance(req_scopes, list) else allowed_scopes
            req_actions = body.get("actions")
            actions = [a for a in req_actions if a in allowed_actions] if isinstance(req_actions, list) else allowed_actions

            read_ranges = _validate_range_list(body.get("authorizedReadRanges"))
            write_ranges = _validate_range_list(body.get("authorizedWriteRanges"))
            if not read_ranges and hydrated.get("sheets"):
                read_ranges = [
                    {
                        "sheetId": str(sheet["sheetId"]),
                        "rowStart": 0,
                        "rowEnd": max(1, int(sheet["rowCount"])),
                        "colStart": 0,
                        "colEnd": max(1, int(sheet["colCount"])),
                    }
                    for sheet in hydrated["sheets"]
                ]
            if not write_ranges and report.editable and ai_edit_enabled and hydrated.get("sheets"):
                write_ranges = [
                    {
                        "sheetId": str(sheet["sheetId"]),
                        "rowStart": 0,
                        "rowEnd": max(1, int(sheet["rowCount"])),
                        "colStart": 0,
                        "colEnd": max(1, int(sheet["colCount"])),
                    }
                    for sheet in hydrated["sheets"]
                ]
        elif doc_format == "pptx":
            report = inspect_pptx_package(raw_bytes)
            hydrated = hydrate_pptx_presentation(raw_bytes)
            allowed_scopes = (
                (["read", "propose", "apply", "save", "save_copy", "undo"] if ai_edit_enabled else ["read", "save", "save_copy", "undo"])
                if report.editable
                else ["read", "save_copy"]
            )
            allowed_actions = ["pptx.set_text"] if (report.editable and ai_edit_enabled) else []
            req_scopes = body.get("scopes")
            scopes = [s for s in req_scopes if s in allowed_scopes] if isinstance(req_scopes, list) else allowed_scopes
            req_actions = body.get("actions")
            actions = [a for a in req_actions if a in allowed_actions] if isinstance(req_actions, list) else allowed_actions
            read_ranges = []
            write_ranges = []
        elif doc_format == "pdf":
            report, pdf_meta = inspect_pdf_document(raw_bytes)
            hydrated = pdf_meta
            # Strict read-only scopes matching office_messages_v1.json (no write/propose/apply)
            scopes = ["read", "render"]
            actions = []
            read_ranges = []
            write_ranges = []
        else:
            report = inspect_docx_package(raw_bytes)
            hydrated = hydrate_docx_document(raw_bytes)
            allowed_scopes = (
                (["read", "propose", "apply", "save", "save_copy", "undo"] if ai_edit_enabled else ["read", "save", "save_copy", "undo"])
                if report.editable
                else ["read", "save_copy"]
            )
            allowed_actions = ["docx.replace_text"] if (report.editable and ai_edit_enabled) else []
            req_scopes = body.get("scopes")
            scopes = [s for s in req_scopes if s in allowed_scopes] if isinstance(req_scopes, list) else allowed_scopes
            req_actions = body.get("actions")
            actions = [a for a in req_actions if a in allowed_actions] if isinstance(req_actions, list) else allowed_actions
            read_ranges = []
            write_ranges = []

        session_msg = service.open_session(
            storage_domain=storage_domain,
            canonical_locator=locator,
            principal_id=principal_id,
            association_id=association_id,
            doc_format=doc_format,
            scopes=scopes,
            actions=actions,
            authorized_read_ranges=read_ranges,
            authorized_write_ranges=write_ranges,
            edit_session_id=body.get("editSessionId"),
        )
        doc_id = session_msg["binding"]["documentId"]
        edit_session_id = session_msg["binding"]["editSessionId"]
        doc = service.get_document_record(doc_id, principal_id)
        versions = service.list_versions(doc_id, principal_id=principal_id) if doc_format != "pdf" else []
        if doc_format in {"xlsx", "docx", "pptx"}:
            _write_active_binding_pointer(
                project_root,
                association_id=association_id,
                principal_id=principal_id,
                edit_session_id=edit_session_id,
                document_id=doc_id,
                api_base=_resolve_handler_api_base(handler),
                doc_format=doc_format,
            )
        resp_body: dict[str, Any] = {
            "session": session_msg,
            "etag": doc.etag,
            "locator": locator,
            "versions": versions,
            "flags": flags,
        }
        if doc_format == "xlsx":
            resp_body["workbook"] = hydrated
        elif doc_format == "pptx":
            resp_body["presentation"] = hydrated
            resp_body["report"] = report.to_dict()
        elif doc_format == "pdf":
            resp_body["pdf"] = hydrated
            resp_body["report"] = report.to_dict()
        else:
            resp_body["document"] = hydrated
            resp_body["report"] = report.to_dict()
        get_office_telemetry().record(
            event="session_open",
            doc_format=doc_format,
            duration_ms=(time.perf_counter() - t_open) * 1000.0,
            byte_size=len(raw_bytes),
            outcome="ok" if getattr(report, "editable", True) or doc_format == "pdf" else "degraded",
            session_id=edit_session_id,
        )
        _write_json(handler, 200, resp_body, extra_headers={"ETag": doc.etag})
        return True

    # PUT /api/genesis/office/sessions/{editSessionId}/lease -> renew session write lease (§6.2)
    if len(segments) == 3 and segments[0] == "sessions" and segments[2] == "lease" and method == "PUT":
        edit_session_id = segments[1]
        body = _read_json_body(handler)
        binding = body.get("binding")
        if not isinstance(binding, dict):
            raise OfficeContractError(
                "Missing binding in lease renewal",
                OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
            )
        lease = service.renew_lease(
            edit_session_id=edit_session_id,
            binding=binding,
            principal_id=principal_id,
        )
        flags = get_office_feature_flags()
        session_obj = service._sessions_by_id.get(edit_session_id)
        session_fmt = session_obj.format if session_obj is not None else "xlsx"
        fmt_flag_map = {
            "xlsx": "office.sheet",
            "docx": "office.word",
            "pptx": "office.slides",
            "pdf": "office.pdfStudy",
        }
        fmt_flag = fmt_flag_map.get(session_fmt, "office.sheet")
        is_enabled = flags.get(fmt_flag, True) if session_fmt == "pdf" else (flags.get("office.editor", True) and flags.get(fmt_flag, True))
        _write_json(
            handler,
            200,
            {
                "lease": lease,
                "flags": flags,
                "windingDown": not is_enabled,
            },
        )
        return True

    # DELETE /api/genesis/office/sessions/{editSessionId} -> explicit unbind & lease release
    if len(segments) == 2 and segments[0] == "sessions" and method == "DELETE":
        edit_session_id = segments[1]
        body = _read_json_body(handler)
        binding = body.get("binding")
        if not isinstance(binding, dict):
            raise OfficeContractError(
                "Missing binding on session close",
                OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
            )
        session_obj = service._sessions_by_id.get(edit_session_id)
        assoc_id = session_obj.association_id if session_obj is not None else ""
        result = service.close_session(
            edit_session_id=edit_session_id,
            binding=binding,
            principal_id=principal_id,
        )
        if assoc_id:
            _clear_active_binding_pointer(project_root, assoc_id)
        _write_json(handler, 200, result)
        return True

    # GET /api/genesis/office/sessions/{editSessionId}/proposals -> cursor-paginated proposal summaries (§6.2)
    if len(segments) == 3 and segments[0] == "sessions" and segments[2] == "proposals" and method in {"GET", "HEAD"}:
        edit_session_id = segments[1]
        qs = parse_qs(parsed.query)
        status_filter = (qs.get("status") or [""])[0].strip() or None
        cursor = (qs.get("cursor") or [""])[0].strip() or None
        raw_limit = (qs.get("limit") or ["20"])[0].strip()
        try:
            limit_val = int(raw_limit)
        except ValueError:
            limit_val = 20
        page = service.list_proposals(
            edit_session_id=edit_session_id,
            principal_id=principal_id,
            status=status_filter,
            cursor=cursor,
            limit=limit_val,
        )
        _write_json(handler, 200, page)
        return True

    # GET /api/genesis/office/proposals/{proposalId}
    if len(segments) == 2 and segments[0] == "proposals" and method in {"GET", "HEAD"}:
        proposal_id = segments[1]
        detail = service.get_proposal(proposal_id, principal_id=principal_id)
        _write_json(handler, 200, {"proposal": detail})
        return True

    # POST /api/genesis/office/proposals/{proposalId}/reject
    if len(segments) == 3 and segments[0] == "proposals" and segments[2] == "reject" and method == "POST":
        proposal_id = segments[1]
        rejected = service.reject_proposal(proposal_id, principal_id=principal_id)
        _write_json(handler, 200, {"rejected": rejected})
        return True

    # POST /api/genesis/office/proposals/{proposalId}/ack
    if len(segments) == 3 and segments[0] == "proposals" and segments[2] == "ack" and method == "POST":
        proposal_id = segments[1]
        body = _read_json_body(handler)
        ticket = str(body.get("ticket") or "")
        receipt = body.get("receipt")
        if not isinstance(receipt, dict):
            raise OfficeContractError(
                "Missing receipt object",
                OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidMessage", retryable=False),
            )
        recorded = service.ack_apply(
            proposal_id=proposal_id,
            ticket=ticket,
            receipt=receipt,
            principal_id=principal_id,
        )
        verification = verify_applied_proposal(service, proposal_id=proposal_id, principal_id=principal_id)
        prop_doc_id = str((receipt.get("binding") or {}).get("documentId") or "")
        prop_fmt = "unknown"
        if prop_doc_id:
            try:
                prop_fmt = service.get_document_record(prop_doc_id, principal_id).format
            except Exception:
                prop_fmt = "unknown"
        get_office_telemetry().record(
            event="proposal_apply",
            doc_format=prop_fmt,
            outcome="ok" if receipt.get("type") == "office.applied" else "error",
            session_id=str((receipt.get("binding") or {}).get("editSessionId") or ""),
        )
        _write_json(handler, 200, {"receipt": recorded, "verification": verification})
        return True

    # Document-scoped endpoints: /api/genesis/office/documents/{docId}/...
    if len(segments) >= 3 and segments[0] == "documents":
        doc_id = segments[1]
        action = segments[2]

        # GET /documents/{docId}/content
        if len(segments) == 3 and action == "content" and method in {"GET", "HEAD"}:
            doc = service.get_document_record(doc_id, principal_id)
            data, etag = service.read_document_bytes(doc_id, principal_id)
            _write_bytes(
                handler,
                200,
                _content_type_for_format(doc.format),
                data,
                extra_headers={"ETag": etag},
            )
            return True

        # POST /documents/{docId}/export -> build patched bytes in memory for OS "Save As..." dialog
        if len(segments) == 3 and action == "export" and method == "POST":
            doc = service.get_document_record(doc_id, principal_id)
            body = _read_json_body(handler)
            changes = body.get("changes") or []
            style_updates = body.get("styleUpdates") or []
            block_ops = body.get("blockOps") or []
            layout_ops = body.get("layoutOps") or []
            slide_ops = body.get("slideOps") or []
            if (
                not isinstance(changes, list)
                or not isinstance(style_updates, list)
                or not isinstance(block_ops, list)
                or not isinstance(layout_ops, list)
                or not isinstance(slide_ops, list)
            ):
                raise OfficeContractError(
                    "Invalid export payload",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            if changes:
                validate_change_batch_domain(changes)
            current_bytes, etag = service.read_document_bytes(doc_id, principal_id)
            if doc.format == "docx":
                exported_bytes = (
                    patch_docx_bytes(
                        current_bytes,
                        changes,
                        style_updates=style_updates or None,
                        block_ops=block_ops or None,
                    )
                    if (changes or style_updates or block_ops)
                    else current_bytes
                )
            elif doc.format == "pptx":
                exported_bytes = (
                    patch_pptx_bytes(
                        current_bytes,
                        changes,
                        style_updates=style_updates or None,
                        layout_ops=layout_ops or None,
                        slide_ops=slide_ops or None,
                    )
                    if (changes or style_updates or layout_ops or slide_ops)
                    else current_bytes
                )
            else:
                exported_bytes = (
                    patch_xlsx_bytes(current_bytes, changes, style_updates=style_updates or None)
                    if (changes or style_updates)
                    else current_bytes
                )
            _write_bytes(
                handler,
                200,
                _content_type_for_format(doc.format),
                exported_bytes,
                extra_headers={"ETag": etag},
            )
            return True

        # POST /documents/{docId}/revision
        if len(segments) == 3 and action == "revision" and method == "POST":
            body = _read_json_body(handler)
            binding = body.get("binding")
            new_rev = body.get("revision")
            if not isinstance(binding, dict) or not isinstance(new_rev, int) or isinstance(new_rev, bool):
                raise OfficeContractError(
                    "Invalid revision update payload",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            if binding.get("documentId") != doc_id:
                raise OfficeContractError(
                    "Binding documentId mismatch",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            rev = service.advance_manual_revision(binding, principal_id=principal_id, new_revision=new_rev)
            _write_json(handler, 200, {"revision": rev})
            return True

        # POST /documents/{docId}/scopes
        if len(segments) == 3 and action == "scopes" and method == "POST":
            body = _read_json_body(handler)
            binding = body.get("binding")
            if not isinstance(binding, dict) or binding.get("documentId") != doc_id:
                raise OfficeContractError(
                    "Invalid binding in scope update",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            service.update_authorized_ranges(
                binding,
                principal_id=principal_id,
                read_ranges=_validate_range_list(body.get("readRanges")) if "readRanges" in body else None,
                write_ranges=_validate_range_list(body.get("writeRanges")) if "writeRanges" in body else None,
            )
            _write_json(handler, 200, {"ok": True})
            return True

        # POST /documents/{docId}/read-range
        if len(segments) == 3 and action == "read-range" and method == "POST":
            body = _read_json_body(handler)
            binding = body.get("binding")
            target_range = body.get("range")
            if not isinstance(binding, dict) or not isinstance(target_range, dict) or binding.get("documentId") != doc_id:
                raise OfficeContractError(
                    "Invalid read-range payload",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            result = read_authorized_xlsx_range(
                service,
                binding=binding,
                principal_id=principal_id,
                target_range=target_range,
            )
            _write_json(handler, 200, result)
            return True

        # POST /documents/{docId}/read-paragraphs (DOCX controlled AI read bridge)
        if len(segments) == 3 and action == "read-paragraphs" and method == "POST":
            body = _read_json_body(handler)
            binding = body.get("binding")
            if not isinstance(binding, dict) or binding.get("documentId") != doc_id:
                raise OfficeContractError(
                    "Invalid read-paragraphs payload",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            start_idx = int(body.get("startIndex") or 0)
            max_paras = int(body.get("maxParagraphs") or 40)
            para_ids = body.get("paragraphIds") if isinstance(body.get("paragraphIds"), list) else None
            result = read_authorized_docx_paragraphs(
                service,
                binding=binding,
                principal_id=principal_id,
                start_index=start_idx,
                max_paragraphs=max_paras,
                paragraph_ids=[str(x) for x in para_ids] if para_ids else None,
            )
            _write_json(handler, 200, result)
            return True

        # POST /documents/{docId}/read-slides (PPTX controlled AI read bridge)
        if len(segments) == 3 and action == "read-slides" and method == "POST":
            body = _read_json_body(handler)
            binding = body.get("binding")
            if not isinstance(binding, dict) or binding.get("documentId") != doc_id:
                raise OfficeContractError(
                    "Invalid read-slides payload",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            raw_nums = body.get("slideNumbers")
            slide_nums = [int(x) for x in raw_nums if _is_strict_int(x)] if isinstance(raw_nums, list) else None
            max_slides = int(body.get("maxSlides") or 20)
            result = read_authorized_pptx_slides(
                service,
                binding=binding,
                principal_id=principal_id,
                slide_numbers=slide_nums,
                max_slides=max_slides,
            )
            _write_json(handler, 200, result)
            return True

        # POST /documents/{docId}/proposals
        if len(segments) == 3 and action == "proposals" and method == "POST":
            if not is_office_flag_enabled("office.aiEdit"):
                raise OfficeContractError(
                    "AI office editing is disabled by feature flag",
                    OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.aiEditDisabled", retryable=False),
                )
            body = _read_json_body(handler)
            if body.get("type") == "office.propose":
                if body.get("binding", {}).get("documentId") != doc_id:
                    raise OfficeContractError(
                        "Binding documentId mismatch",
                        OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                    )
                proposed = service.register_proposal(
                    body,
                    principal_id=principal_id,
                    summary=str(body.get("summary") or ""),
                )
                _write_json(handler, 200, {"proposed": proposed})
                return True
            binding = body.get("binding")
            changes = body.get("changes")
            expected_rev = body.get("expectedRevision")
            if not isinstance(binding, dict) or not isinstance(changes, list) or not _is_strict_int(expected_rev):
                raise OfficeContractError(
                    "Invalid proposal request",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            doc = service.get_document_record(doc_id, principal_id)
            if doc.format == "docx":
                result = propose_docx_changes(
                    service,
                    binding=binding,
                    principal_id=principal_id,
                    expected_revision=expected_rev,
                    changes=changes,
                    operation_id=body.get("operationId"),
                    summary=str(body.get("summary") or ""),
                )
            elif doc.format == "pptx":
                result = propose_pptx_changes(
                    service,
                    binding=binding,
                    principal_id=principal_id,
                    expected_revision=expected_rev,
                    changes=changes,
                    operation_id=body.get("operationId"),
                    summary=str(body.get("summary") or ""),
                )
            else:
                result = propose_xlsx_changes(
                    service,
                    binding=binding,
                    principal_id=principal_id,
                    expected_revision=expected_rev,
                    changes=changes,
                    operation_id=body.get("operationId"),
                    summary=str(body.get("summary") or ""),
                )
            _write_json(handler, 200, result)
            return True

        # POST /documents/{docId}/apply
        if len(segments) == 3 and action == "apply" and method == "POST":
            if not is_office_flag_enabled("office.aiEdit"):
                raise OfficeContractError(
                    "AI office editing is disabled by feature flag",
                    OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.aiEditDisabled", retryable=False),
                )
            body = _read_json_body(handler)
            if body.get("binding", {}).get("documentId") != doc_id:
                raise OfficeContractError(
                    "Binding documentId mismatch",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            granted = service.grant_apply(body, principal_id=principal_id)
            _write_json(handler, 200, {"granted": granted})
            return True

        # POST /documents/{docId}/save
        if len(segments) == 3 and action == "save" and method == "POST":
            t_save = time.perf_counter()
            doc_check = service.get_document_record(doc_id, principal_id)
            if doc_check.format == "pdf":
                raise OfficeContractError(
                    "PDF study sessions are strictly read-only and cannot be saved",
                    OfficeProblem(code="NOT_ALLOWED", detail_key="office.error.scopeNotAllowed", retryable=False),
                )
            body = _read_json_body(handler)
            if_match = handler.headers.get("If-Match")

            if "contentBase64" in body and "message" in body:
                save_msg = body["message"]
                if not isinstance(save_msg, dict) or save_msg.get("binding", {}).get("documentId") != doc_id:
                    raise OfficeContractError(
                        "Binding documentId mismatch",
                        OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                    )
                try:
                    content_bytes = base64.b64decode(str(body["contentBase64"]), validate=True)
                except Exception as exc:
                    raise OfficeContractError(
                        "Invalid base64 content payload",
                        OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                    ) from exc
                doc = service.get_document_record(doc_id, principal_id)
                saved, etag = service.save_document(
                    message=save_msg,
                    content_bytes=content_bytes,
                    principal_id=principal_id,
                    if_match=if_match,
                )
                versions = service.list_versions(doc_id, principal_id=principal_id)
                b64_body: dict[str, Any] = {"saved": saved, "etag": etag, "versions": versions}
                if doc.format == "docx":
                    b64_body["document"] = hydrate_docx_document(content_bytes)
                elif doc.format == "pptx":
                    b64_body["presentation"] = hydrate_pptx_presentation(content_bytes)
                else:
                    b64_body["workbook"] = hydrate_xlsx_workbook(content_bytes)
                get_office_telemetry().record(
                    event="save",
                    doc_format=doc.format,
                    duration_ms=(time.perf_counter() - t_save) * 1000.0,
                    byte_size=len(content_bytes),
                    outcome="ok",
                    session_id=str(save_msg.get("binding", {}).get("editSessionId") or ""),
                )
                _write_json(handler, 200, b64_body, extra_headers={"ETag": etag})
                return True

            if (
                "changes" in body
                or "styleUpdates" in body
                or "blockOps" in body
                or "layoutOps" in body
                or "slideOps" in body
            ) and "binding" in body:
                doc = service.get_document_record(doc_id, principal_id)
                binding = body["binding"]
                changes = body.get("changes") or []
                style_updates = body.get("styleUpdates") or []
                block_ops = body.get("blockOps") or []
                layout_ops = body.get("layoutOps") or []
                slide_ops = body.get("slideOps") or []
                operation_id = body.get("operationId")
                snapshot_revision = body.get("snapshotRevision")
                base_file_version = body.get("baseFileVersion")
                if (
                    not isinstance(binding, dict)
                    or binding.get("documentId") != doc_id
                    or not isinstance(changes, list)
                    or not isinstance(style_updates, list)
                    or not isinstance(block_ops, list)
                    or not isinstance(layout_ops, list)
                    or not isinstance(slide_ops, list)
                    or (not changes and not style_updates and not block_ops and not layout_ops and not slide_ops)
                    or not isinstance(operation_id, str)
                    or not operation_id
                    or not _is_strict_int(snapshot_revision)
                    or not isinstance(base_file_version, str)
                    or not base_file_version
                ):
                    raise OfficeContractError(
                        "Invalid differential save payload",
                        OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                    )
                if changes:
                    validate_change_batch_domain(changes)

                # A17: Check idempotency BEFORE re-patching disk bytes or comparing If-Match.
                diff_payload_obj: dict[str, Any] = {
                    "binding": binding,
                    "snapshotRevision": snapshot_revision,
                    "baseFileVersion": base_file_version,
                    "changes": changes,
                    "styleUpdates": style_updates,
                }
                if block_ops:
                    diff_payload_obj["blockOps"] = block_ops
                if layout_ops:
                    diff_payload_obj["layoutOps"] = layout_ops
                if slide_ops:
                    diff_payload_obj["slideOps"] = slide_ops
                diff_payload_digest = compute_content_digest(canonical_json_bytes(diff_payload_obj))
                cached = service.lookup_idempotent_operation(
                    document_id=doc_id,
                    operation_id=operation_id,
                    operation_kind="office.save.diff",
                    payload_digest=diff_payload_digest,
                    principal_id=principal_id,
                )
                if cached is not None:
                    cached_etag = str(cached.extra["etag"])
                    latest_bytes, _ = service.read_document_bytes(doc_id, principal_id)
                    cached_body: dict[str, Any] = {
                        "saved": cached.response,
                        "etag": cached_etag,
                        "versions": service.list_versions(doc_id, principal_id=principal_id),
                    }
                    if doc.format == "docx":
                        cached_body["document"] = hydrate_docx_document(latest_bytes)
                    elif doc.format == "pptx":
                        cached_body["presentation"] = hydrate_pptx_presentation(latest_bytes)
                    else:
                        cached_body["workbook"] = hydrate_xlsx_workbook(latest_bytes)
                    _write_json(handler, 200, cached_body, extra_headers={"ETag": cached_etag})
                    return True

                current_bytes, _ = service.read_document_bytes(doc_id, principal_id)
                if doc.format == "docx":
                    content_bytes = patch_docx_bytes(
                        current_bytes,
                        changes,
                        style_updates=style_updates or None,
                        block_ops=block_ops or None,
                    )
                elif doc.format == "pptx":
                    content_bytes = patch_pptx_bytes(
                        current_bytes,
                        changes,
                        style_updates=style_updates or None,
                        layout_ops=layout_ops or None,
                        slide_ops=slide_ops or None,
                    )
                else:
                    content_bytes = patch_xlsx_bytes(
                        current_bytes,
                        changes,
                        style_updates=style_updates or None,
                    )
                save_msg = {
                    "schemaVersion": 1,
                    "type": "office.save",
                    "binding": binding,
                    "operationId": f"inner_{operation_id}",
                    "snapshotRevision": snapshot_revision,
                    "baseFileVersion": base_file_version,
                    "contentDigest": compute_content_digest(content_bytes),
                }
                saved, etag = service.save_document(
                    message=save_msg,
                    content_bytes=content_bytes,
                    principal_id=principal_id,
                    if_match=if_match,
                )
                saved = {**saved, "operationId": operation_id}
                service.record_idempotent_operation(
                    document_id=doc_id,
                    operation_id=operation_id,
                    operation_kind="office.save.diff",
                    payload_digest=diff_payload_digest,
                    response=saved,
                    extra={"etag": etag},
                )
                versions = service.list_versions(doc_id, principal_id=principal_id)
                save_body: dict[str, Any] = {"saved": saved, "etag": etag, "versions": versions}
                if doc.format == "docx":
                    save_body["document"] = hydrate_docx_document(content_bytes)
                elif doc.format == "pptx":
                    save_body["presentation"] = hydrate_pptx_presentation(content_bytes)
                else:
                    save_body["workbook"] = hydrate_xlsx_workbook(content_bytes)
                get_office_telemetry().record(
                    event="save",
                    doc_format=doc.format,
                    duration_ms=(time.perf_counter() - t_save) * 1000.0,
                    byte_size=len(content_bytes),
                    outcome="ok",
                    session_id=str(binding.get("editSessionId") or ""),
                )
                _write_json(handler, 200, save_body, extra_headers={"ETag": etag})
                return True

            raise OfficeContractError(
                "Save requires either (message + contentBase64) or (binding + changes)",
                OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
            )

        # POST /documents/{docId}/copy
        if len(segments) == 3 and action == "copy" and method == "POST":
            body = _read_json_body(handler)
            binding = body.get("binding")
            operation_id = str(body.get("operationId") or "")
            suggested_name = str(body.get("suggestedName") or "")
            if (
                not isinstance(binding, dict)
                or binding.get("documentId") != doc_id
                or not operation_id
                or not suggested_name
            ):
                raise OfficeContractError(
                    "Missing binding, operationId, or suggestedName",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            doc = service.get_document_record(doc_id, principal_id)
            current_bytes, _ = service.read_document_bytes(doc_id, principal_id)
            changes = body.get("changes") or []
            style_updates = body.get("styleUpdates") or []
            block_ops = body.get("blockOps") or []
            layout_ops = body.get("layoutOps") or []
            slide_ops = body.get("slideOps") or []
            if isinstance(changes, list) and changes:
                validate_change_batch_domain(changes)
            if (
                (isinstance(changes, list) and changes)
                or (isinstance(style_updates, list) and style_updates)
                or (isinstance(block_ops, list) and block_ops)
                or (isinstance(layout_ops, list) and layout_ops)
                or (isinstance(slide_ops, list) and slide_ops)
            ):
                if doc.format == "docx":
                    content_bytes = patch_docx_bytes(
                        current_bytes,
                        changes if isinstance(changes, list) else [],
                        style_updates=style_updates if isinstance(style_updates, list) and style_updates else None,
                        block_ops=block_ops if isinstance(block_ops, list) and block_ops else None,
                    )
                elif doc.format == "pptx":
                    content_bytes = patch_pptx_bytes(
                        current_bytes,
                        changes if isinstance(changes, list) else [],
                        style_updates=style_updates if isinstance(style_updates, list) and style_updates else None,
                        layout_ops=layout_ops if isinstance(layout_ops, list) and layout_ops else None,
                        slide_ops=slide_ops if isinstance(slide_ops, list) and slide_ops else None,
                    )
                else:
                    content_bytes = patch_xlsx_bytes(
                        current_bytes,
                        changes if isinstance(changes, list) else [],
                        style_updates=style_updates if isinstance(style_updates, list) and style_updates else None,
                    )
            else:
                content_bytes = current_bytes
            copy_result = service.save_copy(
                binding=binding,
                operation_id=operation_id,
                suggested_name=suggested_name,
                content_bytes=content_bytes,
                principal_id=principal_id,
            )
            _write_json(handler, 200, {"copy": copy_result})
            return True

        # GET /documents/{docId}/versions
        if len(segments) == 3 and action == "versions" and method in {"GET", "HEAD"}:
            versions = service.list_versions(doc_id, principal_id=principal_id)
            _write_json(handler, 200, {"versions": versions})
            return True

        # GET /documents/{docId}/versions/{fileVersion}/compare?against=<otherVersion|current>
        if len(segments) == 5 and action == "versions" and segments[4] == "compare" and method in {"GET", "HEAD"}:
            left_version = segments[3]
            query = parse_qs(parsed.query, keep_blank_values=True)
            right_version = ((query.get("against") or ["current"])[0] or "current").strip()
            doc = service.get_document_record(doc_id, principal_id)
            left_bytes = service.read_version_bytes(doc_id, left_version, principal_id=principal_id)
            if right_version == "current":
                right_bytes, _ = service.read_document_bytes(doc_id, principal_id)
                right_label = doc.file_version
            else:
                right_bytes = service.read_version_bytes(doc_id, right_version, principal_id=principal_id)
                right_label = right_version
            if doc.format == "docx":
                cmp = compare_docx_versions(left_bytes, right_bytes)
                _write_json(
                    handler,
                    200,
                    {
                        "format": "docx",
                        "leftVersion": left_version,
                        "rightVersion": right_label,
                        "leftDocument": cmp["left"],
                        "rightDocument": cmp["right"],
                        "diffCount": cmp["diffCount"],
                        "diffs": cmp["diffs"],
                    },
                )
            elif doc.format == "pptx":
                cmp = compare_pptx_versions(left_bytes, right_bytes)
                _write_json(
                    handler,
                    200,
                    {
                        "format": "pptx",
                        "leftVersion": left_version,
                        "rightVersion": right_label,
                        "leftPresentation": cmp["leftPresentation"],
                        "rightPresentation": cmp["rightPresentation"],
                        "diffCount": cmp["diffCount"],
                        "diffs": cmp["diffs"],
                    },
                )
            else:
                left_wb = hydrate_xlsx_workbook(left_bytes)
                right_wb = hydrate_xlsx_workbook(right_bytes)
                diffs = compare_hydrated_workbooks(left_wb, right_wb)
                _write_json(
                    handler,
                    200,
                    {
                        "format": "xlsx",
                        "leftVersion": left_version,
                        "rightVersion": right_label,
                        "leftWorkbook": left_wb,
                        "rightWorkbook": right_wb,
                        "diffs": diffs,
                    },
                )
            return True

        # POST /documents/{docId}/versions/{fileVersion}/restore
        if len(segments) == 5 and action == "versions" and segments[4] == "restore" and method == "POST":
            target_version = segments[3]
            body = _read_json_body(handler)
            binding = body.get("binding")
            operation_id = str(body.get("operationId") or "")
            snapshot_rev = body.get("snapshotRevision")
            base_file_version = str(body.get("baseFileVersion") or "")
            if (
                not isinstance(binding, dict)
                or binding.get("documentId") != doc_id
                or not operation_id
                or not _is_strict_int(snapshot_rev)
                or not base_file_version
            ):
                raise OfficeContractError(
                    "Invalid restore payload",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            historical_bytes = service.read_version_bytes(doc_id, target_version, principal_id=principal_id)
            save_msg = {
                "schemaVersion": 1,
                "type": "office.save",
                "binding": binding,
                "operationId": operation_id,
                "snapshotRevision": snapshot_rev,
                "baseFileVersion": base_file_version,
                "contentDigest": compute_content_digest(historical_bytes),
            }
            doc = service.get_document_record(doc_id, principal_id)
            saved, etag = service.save_document(
                message=save_msg,
                content_bytes=historical_bytes,
                principal_id=principal_id,
                if_match=handler.headers.get("If-Match"),
                restored_from=target_version,
            )
            versions = service.list_versions(doc_id, principal_id=principal_id)
            restore_body: dict[str, Any] = {
                "saved": saved,
                "etag": etag,
                "restoredFrom": target_version,
                "versions": versions,
            }
            if doc.format == "docx":
                restore_body["document"] = hydrate_docx_document(historical_bytes)
            elif doc.format == "pptx":
                restore_body["presentation"] = hydrate_pptx_presentation(historical_bytes)
            else:
                restore_body["workbook"] = hydrate_xlsx_workbook(historical_bytes)
            get_office_telemetry().record(
                event="restore_version",
                doc_format=doc.format,
                byte_size=len(historical_bytes),
                outcome="ok",
                session_id=str(binding.get("editSessionId") or ""),
            )
            _write_json(handler, 200, restore_body, extra_headers={"ETag": etag})
            return True

        # Read-only PDF Study endpoints (§8.4, office.pdfStudy)
        if action == "pdf":
            doc = service.get_document_record(doc_id, principal_id)
            if doc.format != "pdf":
                raise OfficeContractError(
                    "PDF study endpoints only apply to PDF documents",
                    OfficeProblem(code="UNSUPPORTED", detail_key="office.error.unsupportedFormat", retryable=False),
                )

            # GET /documents/{docId}/pdf/pages/{page}/image?scale=1.6
            if (
                len(segments) == 6
                and segments[3] == "pages"
                and segments[5] == "image"
                and method in {"GET", "HEAD"}
            ):
                try:
                    page_num = int(segments[4])
                except ValueError as exc:
                    raise OfficeContractError(
                        "Invalid PDF page number",
                        OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidPage", retryable=False),
                    ) from exc
                qs = parse_qs(parsed.query)
                try:
                    scale = float((qs.get("scale") or [str(DEFAULT_RENDER_SCALE)])[0])
                except ValueError:
                    scale = DEFAULT_RENDER_SCALE
                pdf_bytes, doc_etag = service.read_document_bytes(doc_id, principal_id)
                png_bytes = render_pdf_page_png(pdf_bytes, page_num, scale=scale)
                handler.send_response(200)
                handler.send_header("Content-Type", "image/png")
                handler.send_header("Cache-Control", "private, max-age=300")
                handler.send_header("ETag", doc_etag)
                handler.send_header("Content-Length", str(len(png_bytes)))
                handler.end_headers()
                if method != "HEAD":
                    handler.wfile.write(png_bytes)
                return True

            # GET /documents/{docId}/pdf/pages/{page}/text
            if (
                len(segments) == 6
                and segments[3] == "pages"
                and segments[5] == "text"
                and method in {"GET", "HEAD"}
            ):
                try:
                    page_num = int(segments[4])
                except ValueError as exc:
                    raise OfficeContractError(
                        "Invalid PDF page number",
                        OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidPage", retryable=False),
                    ) from exc
                pdf_bytes, doc_etag = service.read_document_bytes(doc_id, principal_id)
                spans_payload = extract_pdf_page_text_spans(pdf_bytes, page_num)
                _write_json(handler, 200, spans_payload, extra_headers={"ETag": doc_etag})
                return True

            # POST /documents/{docId}/pdf/region -> strictly bounded region text + cropped PNG
            if len(segments) == 4 and segments[3] == "region" and method == "POST":
                body = _read_json_body(handler)
                page_num = body.get("page")
                box = body.get("box")
                include_image = bool(body.get("includeImage", True))
                raw_scale = body.get("scale", 2.0)
                try:
                    scale = float(raw_scale)
                except (TypeError, ValueError):
                    scale = 2.0
                if not _is_strict_int(page_num):
                    raise OfficeContractError(
                        "PDF region page must be an integer",
                        OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidPage", retryable=False),
                    )
                t_reg = time.perf_counter()
                pdf_bytes, _ = service.read_document_bytes(doc_id, principal_id)
                region_payload = extract_pdf_region(
                    pdf_bytes,
                    page_num,
                    box,
                    include_image=include_image,
                    render_scale=scale,
                )
                get_office_telemetry().record(
                    event="pdf_region",
                    doc_format="pdf",
                    duration_ms=(time.perf_counter() - t_reg) * 1000.0,
                    byte_size=len(pdf_bytes),
                    outcome="ok",
                )
                _write_json(handler, 200, {"region": region_payload})
                return True

            # GET /documents/{docId}/pdf/search?q=...
            if len(segments) == 4 and segments[3] == "search" and method in {"GET", "HEAD"}:
                qs = parse_qs(parsed.query)
                query = (qs.get("q") or [""])[0]
                pdf_bytes, _ = service.read_document_bytes(doc_id, principal_id)
                search_payload = search_pdf_document(pdf_bytes, query)
                _write_json(handler, 200, search_payload)
                return True

        # POST /documents/{docId}/drafts
        if len(segments) == 3 and action == "drafts" and method == "POST":
            body = _read_json_body(handler)
            binding = body.get("binding")
            revision = body.get("revision")
            base_ver = str(body.get("baseFileVersion") or "")
            payload_json = body.get("draftState")
            if (
                not isinstance(binding, dict)
                or binding.get("documentId") != doc_id
                or not _is_strict_int(revision)
                or not base_ver
                or payload_json is None
            ):
                raise OfficeContractError(
                    "Invalid recovery draft payload",
                    OfficeProblem(code="INVALID_REQUEST", detail_key="office.error.invalidRequest", retryable=False),
                )
            raw_draft = json.dumps(payload_json, ensure_ascii=False).encode("utf-8")
            draft = service.save_recovery_draft(
                binding=binding,
                revision=revision,
                base_file_version=base_ver,
                snapshot_bytes=raw_draft,
                principal_id=principal_id,
            )
            _write_json(
                handler,
                200,
                {
                    "draft": {
                        "documentId": draft.document_id,
                        "editSessionId": draft.edit_session_id,
                        "revision": draft.revision,
                        "baseFileVersion": draft.base_file_version,
                        "savedAt": draft.saved_at,
                    }
                },
            )
            return True

        # GET / DELETE /documents/{docId}/drafts/latest
        if len(segments) == 4 and action == "drafts" and segments[3] == "latest":
            if method == "DELETE":
                service.clear_recovery_drafts(doc_id, principal_id)
                _write_json(handler, 200, {"ok": True})
                return True
            if method in {"GET", "HEAD"}:
                loaded = service.load_latest_recovery_draft(doc_id, principal_id)
                if loaded is None:
                    _write_json(handler, 200, {"draft": None})
                    return True
                draft, data, source_drifted = loaded
                _write_json(
                    handler,
                    200,
                    {
                        "draft": {
                            "documentId": draft.document_id,
                            "editSessionId": draft.edit_session_id,
                            "revision": draft.revision,
                            "baseFileVersion": draft.base_file_version,
                            "savedAt": draft.saved_at,
                            "sourceDrifted": source_drifted,
                            "draftState": json.loads(data.decode("utf-8")),
                        }
                    },
                )
                return True

        # GET /documents/{docId}/drafts/{editSessionId}
        if len(segments) == 4 and action == "drafts" and method in {"GET", "HEAD"}:
            edit_session_id = segments[3]
            loaded = service.load_recovery_draft(doc_id, edit_session_id, principal_id=principal_id)
            if loaded is None:
                _write_json(handler, 200, {"draft": None})
                return True
            draft, data, source_drifted = loaded
            _write_json(
                handler,
                200,
                {
                    "draft": {
                        "documentId": draft.document_id,
                        "editSessionId": draft.edit_session_id,
                        "revision": draft.revision,
                        "baseFileVersion": draft.base_file_version,
                        "savedAt": draft.saved_at,
                        "sourceDrifted": source_drifted,
                        "draftState": json.loads(data.decode("utf-8")),
                    }
                },
            )
            return True

    _write_json(
        handler,
        404,
        {
            "error": OfficeProblem(
                code="INVALID_REQUEST",
                detail_key="office.error.routeNotFound",
                retryable=False,
            ).to_dict(),
        },
    )
    return True
