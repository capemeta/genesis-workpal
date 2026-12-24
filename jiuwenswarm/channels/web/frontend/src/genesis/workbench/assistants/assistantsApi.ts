/**
 * HTTP client for /api/genesis/workbench/assistants/* endpoints.
 */

import type {
  AssemblyBody,
  AssistantDetailPayload,
  AssistantOrigin,
  AssistantSummary,
  AssistantTestSuite,
  AssistantTestTarget,
  AuthReadinessStatus,
  DistributionOverviewPayload,
  EffectiveCapabilityPolicy,
  ExportBundlePayload,
  ExportPreviewPayload,
  InstallReport,
  InstalledPackageEntry,
  LocalSlotBinding,
  LocalTargetBinding,
  PartsCatalogPayload,
  RecipientCandidate,
  RevisionDiffPayload,
  ShareReceivedItem,
  ShareSentItem,
  SubmissionItem,
  SyncedRevisionEntry,
  VerifyBatchSummary,
} from './types';

const API_BASE = '/api/genesis/workbench/assistants';
const DEFAULT_ASSISTANT_TIMEOUT_MS = 12_000;
const LONG_ASSISTANT_TIMEOUT_MS = 65_000;

export class AssistantApiError extends Error {
  status: number;
  code: string;
  detailKey?: string;
  detail?: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    detail?: Record<string, unknown>,
  ) {
    super(message);
    this.name = 'AssistantApiError';
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.detailKey = typeof detail?.detail_key === 'string' ? detail.detail_key : undefined;
  }
}

async function requestJson<T>(
  path: string,
  init?: RequestInit & { timeoutMs?: number },
): Promise<T> {
  const { timeoutMs = DEFAULT_ASSISTANT_TIMEOUT_MS, signal: externalSignal, ...fetchInit } = init ?? {};
  const controller = new AbortController();
  let timedOut = false;
  let onExternalAbort: (() => void) | null = null;
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      onExternalAbort = () => controller.abort();
      externalSignal.addEventListener('abort', onExternalAbort, { once: true });
    }
  }
  const timeoutId =
    timeoutMs > 0
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : undefined;

  let response: Response;
  let payload: unknown = null;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...fetchInit,
      signal: controller.signal,
      headers: {
        'Content-Type': 'application/json',
        ...(fetchInit.headers ?? {}),
      },
    });
    try {
      payload = await response.json();
    } catch (parseError) {
      if (timedOut) throw parseError;
      payload = null;
    }
  } catch (error) {
    if (timedOut) {
      throw new AssistantApiError(
        504,
        'REQUEST_TIMEOUT',
        '启元平台服务暂不可用或连接超时，请稍后重试。',
        { detail_key: 'workbenchAssistants.errors.serviceUnavailable' },
      );
    }
    throw error;
  } finally {
    if (timeoutId !== undefined) clearTimeout(timeoutId);
    if (externalSignal && onExternalAbort) {
      externalSignal.removeEventListener('abort', onExternalAbort);
    }
  }
  if (!response.ok) {
    const errObj = (payload && typeof payload === 'object' ? (payload as Record<string, unknown>) : {}) as {
      error?: { code?: string; message?: string; detail?: Record<string, unknown> };
      code?: string;
      message?: string;
      detail?: Record<string, unknown>;
    };
    const inner = errObj.error ?? errObj;
    throw new AssistantApiError(
      response.status,
      inner.code || `HTTP_${response.status}`,
      inner.message || `Request failed (${response.status})`,
      inner.detail,
    );
  }
  return payload as T;
}

export function fetchAssistantsList(): Promise<{
  assistants: AssistantSummary[];
  policy: EffectiveCapabilityPolicy;
}> {
  return requestJson('');
}

export function fetchPartsCatalog(): Promise<PartsCatalogPayload> {
  return requestJson('/parts-catalog');
}

export function fetchAssistantDetail(
  packageKey: string,
  testTarget: AssistantTestTarget = 'local_fixture',
): Promise<AssistantDetailPayload> {
  const qs = new URLSearchParams({ test_target: testTarget });
  return requestJson(`/${encodeURIComponent(packageKey)}?${qs.toString()}`);
}

export function createAssistantApi(payload: {
  origin: AssistantOrigin;
  draft_body: AssemblyBody;
  local_target_bindings: LocalTargetBinding[];
  local_slot_bindings: LocalSlotBinding[];
  initial_freeze_note?: string;
}): Promise<AssistantDetailPayload> {
  return requestJson('', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function saveAssistantDraftApi(
  packageKey: string,
  payload: {
    expected_edit_version: number;
    draft_body: AssemblyBody;
    local_target_bindings: LocalTargetBinding[];
    local_slot_bindings: LocalSlotBinding[];
  },
): Promise<AssistantDetailPayload> {
  return requestJson(`/${encodeURIComponent(packageKey)}/draft`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
}

export function freezeAssistantRevisionApi(
  packageKey: string,
  payload: { expected_edit_version: number; note: string },
): Promise<AssistantDetailPayload> {
  return requestJson(`/${encodeURIComponent(packageKey)}/revisions`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function fetchRevisionDiffApi(
  packageKey: string,
  fromRev: number,
  toRev: number,
): Promise<RevisionDiffPayload> {
  const qs = new URLSearchParams({ from: String(fromRev), to: String(toRev) });
  return requestJson(`/${encodeURIComponent(packageKey)}/diff?${qs.toString()}`);
}

export function rollbackAssistantRevisionApi(
  packageKey: string,
  payload: { target_revision_no: number; expected_edit_version: number },
): Promise<AssistantDetailPayload> {
  return requestJson(`/${encodeURIComponent(packageKey)}/rollback`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function saveAssistantTestsApi(
  packageKey: string,
  suite: AssistantTestSuite,
): Promise<AssistantDetailPayload> {
  return requestJson(`/${encodeURIComponent(packageKey)}/tests`, {
    method: 'PUT',
    body: JSON.stringify({ suite }),
  });
}

export function runAssistantTestsApi(
  packageKey: string,
  payload: { revision_no?: number; test_target: AssistantTestTarget },
): Promise<AssistantDetailPayload> {
  return requestJson(`/${encodeURIComponent(packageKey)}/tests/run`, {
    method: 'POST',
    body: JSON.stringify(payload),
    timeoutMs: LONG_ASSISTANT_TIMEOUT_MS,
  });
}

export function deleteAssistantApi(
  packageKey: string,
  expectedEditVersion: number,
): Promise<{ deleted: boolean; package_key: string }> {
  const qs = new URLSearchParams({ expected_edit_version: String(expectedEditVersion) });
  return requestJson(`/${encodeURIComponent(packageKey)}?${qs.toString()}`, {
    method: 'DELETE',
  });
}

// ── P7.0 - P7.3 Package Codec, Installer & Platform Distribution APIs ────────

export function exportPreviewApi(
  packageKey: string,
  revisionNo?: number,
): Promise<ExportPreviewPayload> {
  return requestJson(`/${encodeURIComponent(packageKey)}/export-preview`, {
    method: 'POST',
    body: JSON.stringify(revisionNo ? { revision_no: revisionNo } : {}),
  });
}

export function exportBundleApi(
  packageKey: string,
  revisionNo?: number,
): Promise<ExportBundlePayload> {
  const qs = revisionNo ? `?revision_no=${encodeURIComponent(String(revisionNo))}` : '';
  return requestJson(`/${encodeURIComponent(packageKey)}/export-bundle${qs}`, {
    timeoutMs: LONG_ASSISTANT_TIMEOUT_MS,
  });
}

export function syncAssistantRevisionApi(
  packageKey: string,
  revisionNo?: number,
): Promise<{
  synced_revision: SyncedRevisionEntry;
  remote_summary: Record<string, unknown>;
  roundtrip_verified: boolean;
}> {
  return requestJson(`/${encodeURIComponent(packageKey)}/sync`, {
    method: 'POST',
    body: JSON.stringify(revisionNo ? { revision_no: revisionNo } : {}),
    timeoutMs: LONG_ASSISTANT_TIMEOUT_MS,
  });
}

export function fetchDistributionOverviewApi(
  packageKey?: string,
): Promise<DistributionOverviewPayload> {
  const qs = packageKey ? `?package_key=${encodeURIComponent(packageKey)}` : '';
  return requestJson(`/distribution/overview${qs}`);
}

export function refreshDistributionPolicyApi(): Promise<{
  policy: EffectiveCapabilityPolicy;
  auth: AuthReadinessStatus;
}> {
  return requestJson('/distribution/refresh-policy', { method: 'POST', body: '{}' });
}

export function searchRecipientCandidatesApi(
  query: string,
): Promise<{ data: RecipientCandidate[] }> {
  const qs = new URLSearchParams({ q: query });
  return requestJson(`/distribution/recipient-candidates?${qs.toString()}`);
}

export function createShareApi(payload: {
  package_id: string;
  revision_no: number;
  recipient_user_ids: string[];
  term_days?: number;
  note?: string;
  idempotency_key: string;
}): Promise<{ share: ShareSentItem }> {
  return requestJson('/distribution/shares', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function revokeShareApi(
  shareId: string,
  reason?: string,
): Promise<{ share: ShareSentItem }> {
  const qs = reason ? `?reason=${encodeURIComponent(reason)}` : '';
  return requestJson(`/distribution/shares/${encodeURIComponent(shareId)}${qs}`, {
    method: 'DELETE',
  });
}

export function acceptShareApi(shareId: string): Promise<{ share: ShareReceivedItem }> {
  return requestJson(`/distribution/shares/${encodeURIComponent(shareId)}/accept`, {
    method: 'POST',
    body: '{}',
  });
}

export function declineShareApi(shareId: string): Promise<{ share: ShareReceivedItem }> {
  return requestJson(`/distribution/shares/${encodeURIComponent(shareId)}/decline`, {
    method: 'POST',
    body: '{}',
  });
}

export function installShareApi(shareId: string): Promise<{
  installed: InstalledPackageEntry;
  install_report: InstallReport;
}> {
  return requestJson(`/distribution/shares/${encodeURIComponent(shareId)}/install`, {
    method: 'POST',
    body: '{}',
    timeoutMs: LONG_ASSISTANT_TIMEOUT_MS,
  });
}

export function createSubmissionApi(payload: {
  package_id: string;
  revision_no: number;
  package_key?: string;
  local_revision_no?: number;
  summary: string;
  title?: string;
  submit_reason?: string;
  suggested_audience_note?: string;
  previous_submission_id?: string;
  idempotency_key: string;
}): Promise<{ submission: SubmissionItem }> {
  return requestJson('/distribution/submissions', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function withdrawSubmissionApi(
  submissionId: string,
): Promise<{ submission: SubmissionItem }> {
  return requestJson(`/distribution/submissions/${encodeURIComponent(submissionId)}`, {
    method: 'DELETE',
  });
}

export function verifyInstalledPackagesApi(): Promise<VerifyBatchSummary> {
  return requestJson('/distribution/verify', { method: 'POST', body: '{}' });
}

export function inspectLocalPackageApi(zipBase64: string): Promise<{
  package: Record<string, unknown>;
  install_report: InstallReport;
}> {
  return requestJson('/packages/inspect-local', {
    method: 'POST',
    body: JSON.stringify({ zip_base64: zipBase64 }),
    timeoutMs: LONG_ASSISTANT_TIMEOUT_MS,
  });
}

export function installLocalPackageApi(
  zipBase64: string,
  sourceRef: string,
): Promise<{
  installed: InstalledPackageEntry;
  install_report: InstallReport;
}> {
  return requestJson('/packages/install-local', {
    method: 'POST',
    body: JSON.stringify({ zip_base64: zipBase64, source_ref: sourceRef }),
    timeoutMs: LONG_ASSISTANT_TIMEOUT_MS,
  });
}

export function uninstallPackageApi(installId: string): Promise<{
  removed: boolean;
  install_id: string;
  gc_removed_digests: string[];
}> {
  return requestJson(`/packages/installed/${encodeURIComponent(installId)}`, {
    method: 'DELETE',
  });
}
